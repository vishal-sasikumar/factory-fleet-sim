"""Orders: what to deliver, and how far along the delivery is."""

from dataclasses import dataclass
from enum import Enum

from fleet_sim.handoff import Delivered

# One Modbus register holds 0 to 65535. We keep 0 free to mean "nothing".
MIN_VALUE = 1
MAX_VALUE = 65535


class OrderStatus(Enum):
    NEW = "NEW"
    ASSIGNED = "ASSIGNED"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"


# For each status, the statuses an order may move to next.
ALLOWED_MOVES = {
    OrderStatus.NEW: {OrderStatus.ASSIGNED},
    OrderStatus.ASSIGNED: {OrderStatus.COMPLETE, OrderStatus.FAILED},
    OrderStatus.COMPLETE: set(),
    OrderStatus.FAILED: set(),
}


def check_range(name: str, value: int) -> None:
    """Raise an error unless value is a whole number from 1 to 65535."""
    if type(value) is not int:
        raise TypeError(f"{name} must be a whole number, got {value!r}")
    if not MIN_VALUE <= value <= MAX_VALUE:
        raise ValueError(
            f"{name} must be from {MIN_VALUE} to {MAX_VALUE}, got {value}"
        )


@dataclass
class Order:
    order_id: int
    quantity: int
    status: OrderStatus = OrderStatus.NEW
    failure_reason: str | None = None
    delivered: Delivered = Delivered.NO

    def __post_init__(self) -> None:
        check_range("order_id", self.order_id)
        check_range("quantity", self.quantity)

    def assign(self) -> None:
        self._move_to(OrderStatus.ASSIGNED)

    def complete(self) -> None:
        self._move_to(OrderStatus.COMPLETE)

    def fail(self, reason: str) -> None:
        self._move_to(OrderStatus.FAILED)
        self.failure_reason = reason

    def _move_to(self, new_status: OrderStatus) -> None:
        if new_status not in ALLOWED_MOVES[self.status]:
            raise ValueError(
                f"order {self.order_id} cannot go from "
                f"{self.status.value} to {new_status.value}"
            )
        self.status = new_status
