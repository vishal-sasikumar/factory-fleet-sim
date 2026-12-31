"""The fleet manager: shares the orders in the database between robots."""

import asyncio
import logging
import time
from pathlib import Path

from fleet_sim.cpp_robot import CppRobot
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.handoff import (
    Delivered,
    Handoff,
    Stage,
    StationMemory,
    TimeLimits,
    settle,
)
from fleet_sim.health import Health, StationHealth
from fleet_sim.orders import Order
from fleet_sim.recovery import ask_station, recover_orders, station_is_ready
from fleet_sim.robot import HandoffLost, Robot

MAX_ROBOTS = 5
IDLE_TIME = 0.05  # seconds a free robot waits before it looks again

log = logging.getLogger(__name__)


class FleetManager:
    def __init__(
        self,
        database: Database,
        docks: list[Dock],
        robot_count: int = 3,
        drive_time: float = 0.5,
        limits: TimeLimits = TimeLimits(),
        cpp_driver: Path | None = None,  # None: use Python
    ) -> None:
        if type(robot_count) is not int or not 1 <= robot_count <= MAX_ROBOTS:
            raise ValueError(
                f"robot_count must be from 1 to {MAX_ROBOTS}, "
                f"got {robot_count!r}"
            )
        self.database = database
        self.limits = limits
        self.docks = {dock.name: dock for dock in docks}
        self.health = {
            dock.name: StationHealth(limits.pause) for dock in docks
        }
        settings = {
            "drive_time": drive_time,
            "limits": limits,
            "robots_ahead": robot_count - 1,
        }
        self.robots: list[Robot] = [
            Robot(f"robot-{number}", **settings)
            if cpp_driver is None
            else CppRobot(f"robot-{number}", driver=cpp_driver, **settings)
            for number in range(1, robot_count + 1)
        ]
        self._stopping = False
        self._keep_running = False
        self._busy_robots = 0
        self._taking = asyncio.Lock()  # one robot chooses at a time

    def stop(self) -> None:
        """Take no new orders. Robots finish the order they have."""
        self._stopping = True

    async def run_all(self, keep_running: bool = False) -> None:
        """Settle old orders, then run until there is nothing left to do.

        With keep_running, wait for new orders until stop() is called.

        Only one program at a time can do this with one database.

        If our own code breaks for one robot, the others still finish their
        work first. Then the error is raised, so it is never hidden.
        """
        self._keep_running = keep_running
        for health in self.health.values():
            health.gives_up = not keep_running
        with self.database.only_program():
            await recover_orders(self.database, self.docks, self.limits)
            checker = asyncio.create_task(self._check_paused_stations())
            try:
                results = await asyncio.gather(
                    *(self._work(robot) for robot in self.robots),
                    return_exceptions=True,
                )
            finally:
                checker.cancel()
        errors = [result for result in results if result is not None]
        if errors:
            raise BaseExceptionGroup("some robots stopped working", errors)

    async def _work(self, robot: Robot) -> None:
        """One robot takes orders until there are none left."""
        try:
            await self._take_and_deliver(robot)
        except Exception:
            if self._keep_running:
                # Do not go on with a broken fleet for days. Stop safely,
                # so it can be started again.
                self.stop()
            raise

    async def _take_and_deliver(self, robot: Robot) -> None:
        while robot.powered and not self._stopping:
            job = await self._take_order(robot)
            if job is not None:
                try:
                    await self._run_order(robot, *job)
                finally:
                    self._busy_robots -= 1
            elif not self._keep_running and await self._nothing_left():
                return
            else:
                # Another robot may still bring its order back.
                await asyncio.sleep(IDLE_TIME)

    async def _take_order(self, robot: Robot) -> tuple[Order, str] | None:
        # Database calls run in their own thread, so a slow save never
        # freezes the other robots.
        async with self._taking:
            if self._stopping:
                return None
            skip = [
                name
                for name, health in self.health.items()
                if not health.takes_orders
            ]
            job = await asyncio.to_thread(
                self.database.take_next_order, robot.name, skip
            )
            if job is not None:
                self._busy_robots += 1
                if job[1] in self.health:
                    self.health[job[1]].order_taken()
            return job

    async def _nothing_left(self) -> bool:
        """True if no order is running and none can still be started."""
        given_up = [
            name
            for name, health in self.health.items()
            if health.state is Health.GIVEN_UP
        ]
        async with self._taking:
            if self._busy_robots > 0:
                return False
            waiting = await asyncio.to_thread(
                self.database.count_waiting, given_up
            )
            return waiting == 0

    async def _check_paused_stations(self) -> None:
        """Look at paused stations, without risking an order."""
        while True:
            for name, health in self.health.items():
                if health.check_is_due(time.monotonic()):
                    ready = await station_is_ready(
                        self.docks[name], self.limits
                    )
                    if health.state is Health.PAUSED:
                        health.record_check(ready, time.monotonic())
            await asyncio.sleep(IDLE_TIME)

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

        try:
            handoff = await robot.deliver(
                order.order_id, order.quantity, dock, save_docking
            )
        except HandoffLost as lost:
            handoff = lost.handoff
            handoff.record_failure(str(lost))
            await self._settle_lost_handoff(handoff, dock)
        else:
            self._update_health(station, handoff)
        order.end_attempt(handoff.delivered, handoff.failure_reason)
        await asyncio.to_thread(
            self.database.save_result,
            order,
            handoff.failure_reason,
            stage_durations(handoff),
        )
        log.info(
            "[simulated] order %d, %s: %s%s",
            order.order_id,
            robot.name,
            order.status.value,
            f" ({handoff.failure_reason})" if handoff.failure_reason else "",
        )

    async def _settle_lost_handoff(self, handoff: Handoff, dock: Dock):
        """The robot cannot tell us what happened, so ask the station."""
        if handoff.should_ask_station:
            handoff.delivered = settle(
                handoff.order_id,
                handoff.quantity,
                handoff.memory_before,
                await ask_station(dock, self.limits),
            )

    def _update_health(self, station: str, handoff: Handoff) -> None:
        if handoff.stage is Stage.FINISHED:
            self.health[station].record_success()
        elif Stage.WAIT_READY in dict(handoff.history):
            # Waiting too long for a turn is not the station's fault.
            self.health[station].record_failure(time.monotonic())


def stage_durations(handoff: Handoff) -> list[tuple[str, float]]:
    """How long each stage took, in seconds, from the monotonic clock."""
    history = handoff.history
    return [
        (stage.value, end - start)
        for (stage, start), (_, end) in zip(history, history[1:])
    ]
