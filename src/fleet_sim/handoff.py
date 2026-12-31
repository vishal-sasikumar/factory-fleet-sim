"""The handoff record: stages, time limits, and what happened."""

import time
from dataclasses import dataclass
from enum import Enum


class Stage(Enum):
    DRIVING = "DRIVING"
    WAIT_TURN = "WAIT_TURN"
    WAIT_READY = "WAIT_READY"
    DOCKED = "DOCKED"
    TRANSFER = "TRANSFER"
    UNDOCKING = "UNDOCKING"
    FINISHED = "FINISHED"
    FAILED = "FAILED"


# For each stage, the stages that may come next. After docking has been
# attempted, the only way to FAILED is through UNDOCKING.
ALLOWED_STAGES = {
    Stage.DRIVING: {Stage.WAIT_TURN},
    Stage.WAIT_TURN: {Stage.WAIT_READY, Stage.FAILED},
    Stage.WAIT_READY: {Stage.DOCKED, Stage.FAILED},
    Stage.DOCKED: {Stage.TRANSFER, Stage.UNDOCKING},
    Stage.TRANSFER: {Stage.UNDOCKING},
    Stage.UNDOCKING: {Stage.FINISHED, Stage.FAILED},
    Stage.FINISHED: set(),
    Stage.FAILED: set(),
}


class Delivered(Enum):
    NO = "no"
    UNKNOWN = "unknown"
    YES = "yes"


@dataclass(frozen=True)
class StationMemory:
    """What the station remembers, in register order."""

    boot_id: int
    completed_count: int
    last_order_id: int
    last_quantity: int


def settle(
    order_id: int,
    quantity: int,
    before: StationMemory | None,
    after: StationMemory | None,
) -> Delivered:
    """Compare the station's memory from before and after.

    Only use this once no transfer can still be running.
    """
    if before is None or after is None:
        return Delivered.UNKNOWN
    if after.boot_id != before.boot_id:
        return Delivered.UNKNOWN  # it restarted and forgot
    if after.completed_count == before.completed_count:
        return Delivered.NO
    ours = StationMemory(
        before.boot_id,
        (before.completed_count + 1) % 65536,
        order_id,
        quantity,
    )
    return Delivered.YES if after == ours else Delivered.UNKNOWN


@dataclass(frozen=True)
class TimeLimits:
    """Seconds allowed for each stage, and for one Modbus request."""

    wait_ready: float = 5.0
    docked: float = 1.0
    transfer: float = 5.0
    undocking: float = 1.0
    request: float = 0.3
    save: float = 3.0  # saving to the database before docking
    spare: float = 1.0  # extra time added to WAIT_TURN
    pause: float = 10.0  # before checking a failing station again
    recover: float = 5.0  # must be longer than the heartbeat timeout

    def __post_init__(self) -> None:
        shortest = min(
            self.wait_ready, self.docked, self.transfer, self.undocking
        )
        if not 0 < self.request < shortest:
            raise ValueError(
                "request limit must be above 0 and below the shortest "
                f"stage limit ({shortest} s), got {self.request} s"
            )

    @property
    def longest_visit(self) -> float:
        """The longest one robot can keep a station to itself.

        Each of the 4 stages can run over by up to 4 requests.
        """
        stages = (
            self.wait_ready + self.docked + self.transfer + self.undocking
        )
        return stages + 16 * self.request + self.save

    def wait_turn(self, robots_ahead: int) -> float:
        """Long enough even if every robot ahead is very slow."""
        return robots_ahead * self.longest_visit + self.spare

    def for_stage(self, stage: Stage) -> float:
        return {
            Stage.WAIT_READY: self.wait_ready,
            Stage.DOCKED: self.docked,
            Stage.TRANSFER: self.transfer,
            Stage.UNDOCKING: self.undocking,
        }[stage]


class Handoff:
    """Tracks one delivery from DRIVING to FINISHED or FAILED."""

    def __init__(self, order_id: int, quantity: int) -> None:
        self.order_id = order_id  # expected values
        self.quantity = quantity
        self.reported_order_id: int | None = None  # from the station
        self.reported_quantity: int | None = None
        self.memory_before: StationMemory | None = None
        self.delivered = Delivered.NO
        self.failure_reason: str | None = None
        self.stage = Stage.DRIVING
        # Monotonic time never jumps, even if the computer's clock changes.
        self.history = [(Stage.DRIVING, time.monotonic())]

    def move_to(self, new_stage: Stage) -> None:
        if new_stage not in ALLOWED_STAGES[self.stage]:
            raise ValueError(
                f"cannot go from {self.stage.value} to {new_stage.value}"
            )
        if new_stage is Stage.DOCKED:
            # The robot enters DOCKED just before it sends "docked". If the
            # reply gets lost, the station may still have received it.
            self.delivered = Delivered.UNKNOWN
        self.stage = new_stage
        self.history.append((new_stage, time.monotonic()))

    def record_failure(self, reason: str) -> None:
        """Remember the first failure only. Later ones do not replace it."""
        if self.failure_reason is None:
            self.failure_reason = f"{self.stage.value}: {reason}"

    def record_results(self, order_id: int, quantity: int) -> None:
        """Save what the station reported and compare it with the order."""
        if self.stage is not Stage.TRANSFER:
            raise ValueError(f"no results expected in {self.stage.value}")
        self.reported_order_id = order_id
        self.reported_quantity = quantity
        if order_id != self.order_id:
            self.record_failure(
                f"wrong order ID: expected {self.order_id}, "
                f"station reported {order_id}"
            )
        elif quantity != self.quantity:
            self.record_failure(
                f"wrong count: expected {self.quantity}, "
                f"station reported {quantity}"
            )
        else:
            self.delivered = Delivered.YES

    @property
    def should_ask_station(self) -> bool:
        """True if the results were never read, so we cannot be sure.

        Wrong results stay unknown. Asking again would not help.
        """
        return (
            self.delivered is Delivered.UNKNOWN
            and self.reported_order_id is None
        )

    def record_memory(self, after: StationMemory) -> None:
        """Use the station's memory to settle an unknown delivery.

        Only call this once the station has reset, so no transfer
        can still be running.
        """
        if self.should_ask_station:
            self.delivered = settle(
                self.order_id, self.quantity, self.memory_before, after
            )

    def finish(self) -> None:
        """End as FAILED if anything went wrong, otherwise FINISHED."""
        failed = self.failure_reason is not None
        self.move_to(Stage.FAILED if failed else Stage.FINISHED)
