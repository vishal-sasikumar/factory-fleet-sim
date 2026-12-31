"""The fleet manager: shares the orders in the database between robots."""

import asyncio

from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.handoff import Delivered, Handoff, StationMemory, TimeLimits
from fleet_sim.orders import Order
from fleet_sim.recovery import recover_orders
from fleet_sim.robot import Robot

MAX_ROBOTS = 5


class FleetManager:
    def __init__(
        self,
        database: Database,
        docks: list[Dock],
        robot_count: int = 3,
        drive_time: float = 0.5,
        limits: TimeLimits = TimeLimits(),
    ) -> None:
        if type(robot_count) is not int or not 1 <= robot_count <= MAX_ROBOTS:
            raise ValueError(
                f"robot_count must be from 1 to {MAX_ROBOTS}, "
                f"got {robot_count!r}"
            )
        self.database = database
        self.limits = limits
        self.docks = {dock.name: dock for dock in docks}
        self.robots = [
            Robot(
                f"robot-{number}",
                drive_time=drive_time,
                limits=limits,
                robots_ahead=robot_count - 1,
            )
            for number in range(1, robot_count + 1)
        ]

    async def run_all(self) -> None:
        """Settle old orders, then run until no NEW ones are left.

        Only one program at a time can do this with one database.

        If our own code breaks for one robot, the others still finish their
        work first. Then the error is raised, so it is never hidden.
        """
        with self.database.only_program():
            await recover_orders(self.database, self.docks, self.limits)
            results = await asyncio.gather(
                *(self._work(robot) for robot in self.robots),
                return_exceptions=True,
            )
        errors = [result for result in results if result is not None]
        if errors:
            raise BaseExceptionGroup("some robots stopped working", errors)

    async def _work(self, robot: Robot) -> None:
        """One robot takes orders until there are none left."""
        while True:
            # Database calls run in their own thread, so a slow save never
            # freezes the other robots.
            job = await asyncio.to_thread(
                self.database.take_next_order, robot.name
            )
            if job is None:
                return
            await self._run_order(robot, *job)

    async def _run_order(self, robot: Robot, order: Order, station: str):
        dock = self.docks.get(station)
        if dock is None:
            problem = f"unknown station: {station}"
            order.end_attempt(Delivered.NO, problem, can_retry=False)
            await asyncio.to_thread(
                self.database.save_result, order, problem, []
            )
            return

        async def save_docking(memory: StationMemory) -> None:
            await asyncio.to_thread(
                self.database.save_docking, order.order_id, memory
            )

        handoff = await robot.deliver(
            order.order_id, order.quantity, dock, save_docking
        )
        order.end_attempt(handoff.delivered, handoff.failure_reason)
        await asyncio.to_thread(
            self.database.save_result,
            order,
            handoff.failure_reason,
            stage_durations(handoff),
        )


def stage_durations(handoff: Handoff) -> list[tuple[str, float]]:
    """How long each stage took, in seconds, from the monotonic clock."""
    history = handoff.history
    return [
        (stage.value, end - start)
        for (stage, start), (_, end) in zip(history, history[1:])
    ]
