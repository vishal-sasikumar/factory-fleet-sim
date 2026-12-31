"""A simulated robot: drives to a station and hands parts over."""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from fleet_sim import registers as reg
from fleet_sim.docks import Dock
from fleet_sim.handoff import Handoff, Stage, StationMemory, TimeLimits

POLL_TIME = 0.01  # seconds between reads while waiting
HEARTBEAT_TIME = 0.2  # seconds between signs of life

SaveDocking = Callable[[StationMemory], Awaitable[None]]


class HandoffError(Exception):
    """A stage failed. The message says why."""


class HandoffLost(Exception):
    """Nobody can tell how the handoff ended. Ask the station."""

    def __init__(self, problem: str, handoff: Handoff) -> None:
        super().__init__(problem)
        self.handoff = handoff


class RobotStopped(HandoffLost):
    """The robot lost its power in the middle of a delivery."""

    def __init__(self, handoff: Handoff) -> None:
        super().__init__("robot stopped", handoff)


class Robot:
    def __init__(
        self,
        name: str,
        drive_time: float = 0.5,
        limits: TimeLimits = TimeLimits(),
        robots_ahead: int = 0,
    ) -> None:
        self.name = name
        self.drive_time = drive_time
        self.limits = limits
        # The most robots that could be in front of this one at a station.
        self.robots_ahead = robots_ahead
        self.powered = True
        self._delivery: asyncio.Task | None = None
        self._beat = random.randrange(65536)
        self._last_beat_time = 0.0

    def stop(self) -> None:
        """Simulate a robot that loses its power, for good.

        It cannot undock or say goodbye. It just goes silent.
        """
        self.powered = False
        if self._delivery is not None:
            self._delivery.cancel()

    async def deliver(
        self,
        order_id: int,
        quantity: int,
        dock: Dock,
        save_docking: SaveDocking,
    ) -> Handoff:
        """Deliver one order and return the record of what happened.

        save_docking is called just before docking, to save delivered =
        "unknown" and the station's memory. If it fails, the robot
        does not dock. Raise RobotStopped if the robot stops.
        """
        handoff = Handoff(order_id, quantity)
        if not self.powered:
            raise RobotStopped(handoff)
        self._delivery = asyncio.create_task(
            self._deliver(handoff, dock, save_docking)
        )
        try:
            await self._delivery
        except asyncio.CancelledError:
            if self.powered:
                raise  # the whole program is stopping
            raise RobotStopped(handoff) from None
        finally:
            self._delivery = None
        return handoff

    async def _deliver(self, handoff, dock, save_docking) -> None:
        await asyncio.sleep(self.drive_time)  # simulated driving

        handoff.move_to(Stage.WAIT_TURN)
        try:
            async with asyncio.timeout(self.limits.wait_turn(self.robots_ahead)):
                await dock.key.acquire()
        except TimeoutError:
            handoff.record_failure("time limit reached, waiting for a turn")
            handoff.finish()
            return

        try:
            await self._visit(dock, handoff, save_docking)
        finally:
            # Always give the key back, but only after undocking has ended.
            dock.key.release()

    async def _visit(self, dock, handoff: Handoff, save_docking) -> None:
        client = AsyncModbusTcpClient(
            dock.host,
            port=dock.port,
            timeout=self.limits.request,
            retries=0,  # we decide ourselves what is safe to resend
            reconnect_delay=0,  # do not reconnect by itself
        )
        try:
            await self._run_stages(client, handoff, save_docking)
        finally:
            if self.powered and handoff.stage in (
                Stage.DOCKED, Stage.TRANSFER, Stage.UNDOCKING
            ):
                # The program was stopped halfway. Try once to undock.
                with suppress(ModbusException):
                    await self._write_docked(client, False)
            client.close()

    async def _run_stages(self, client, handoff, save_docking) -> None:
        handoff.move_to(Stage.WAIT_READY)
        try:
            await self._prepare(client, handoff)
            await self._save_before_docking(save_docking, handoff)
            handoff.move_to(Stage.DOCKED)
            await self._dock(client, handoff)
            handoff.move_to(Stage.TRANSFER)
            await self._transfer(client, handoff)
        except (HandoffError, ModbusException) as error:
            handoff.record_failure(str(error))

        if handoff.stage is not Stage.WAIT_READY:
            # Docking was attempted, so always undock, even after a failure.
            handoff.move_to(Stage.UNDOCKING)
            try:
                await self._undock(client, handoff)
            except (HandoffError, ModbusException) as error:
                handoff.record_failure(str(error))
        handoff.finish()

    async def _prepare(self, client, handoff: Handoff) -> None:
        if not await client.connect():
            raise HandoffError("could not connect to station")
        await self._wait_for(client, handoff, ready=True, done=False)
        handoff.memory_before = await self._read_memory(client)
        # Write the order first. "Docked" is only set in the next stage.
        _check(
            await client.write_registers(
                reg.HR_ORDER_ID,
                [handoff.order_id, handoff.quantity],
                device_id=reg.DEVICE_ID,
            )
        )

    async def _save_before_docking(
        self, save_docking, handoff: Handoff
    ) -> None:
        try:
            async with asyncio.timeout(self.limits.save):
                await save_docking(handoff.memory_before)
        except Exception as error:  # whatever went wrong, do not dock
            raise HandoffError(
                f"could not save before docking: {error!r}"
            ) from error

    async def _dock(self, client, handoff: Handoff) -> None:
        # Send this only once. Never resend the start signal.
        _check(await self._write_docked(client, True))
        await self._send_heartbeat(client)
        await self._wait_for(client, handoff, ready=False)

    async def _transfer(self, client, handoff: Handoff) -> None:
        await self._wait_for(client, handoff, done=True)
        answer = _check(
            await client.read_input_registers(
                reg.IR_PARTS_RECEIVED, count=2, device_id=reg.DEVICE_ID
            )
        )
        parts_received, completed_id = answer.registers
        handoff.record_results(completed_id, parts_received)

    async def _undock(self, client, handoff: Handoff) -> None:
        # Clearing "docked" twice is safe, so resend until it works.
        # If the connection dropped, open a new one first.
        while True:
            try:
                if not client.connected and not await client.connect():
                    raise HandoffError("could not reconnect")
                _check(await self._write_docked(client, False))
                break
            except (HandoffError, ModbusException) as error:
                if self._time_is_up(handoff):
                    raise HandoffError(
                        f"could not clear docked: {error}"
                    ) from error
            await asyncio.sleep(POLL_TIME)
        await self._wait_for(client, handoff, ready=True, done=False)
        if handoff.should_ask_station:
            handoff.record_memory(await self._read_memory(client))

    async def _wait_for(self, client, handoff, **wanted: bool) -> None:
        """Read "ready" and "done" until they match, or time runs out."""
        while True:
            answer = _check(
                await client.read_discrete_inputs(
                    reg.DI_READY, count=3, device_id=reg.DEVICE_ID
                )
            )
            state = {"ready": answer.bits[0], "done": answer.bits[1]}
            if all(state[name] == value for name, value in wanted.items()):
                return
            if answer.bits[2]:
                raise HandoffError(
                    "station is blocked and needs an operator"
                )
            if self._time_is_up(handoff):
                goal = " and ".join(
                    f"{name} {'on' if value else 'off'}"
                    for name, value in wanted.items()
                )
                raise HandoffError(f"time limit reached, waiting for {goal}")
            if handoff.stage in (Stage.DOCKED, Stage.TRANSFER):
                await self._send_heartbeat_if_due(client)
            await asyncio.sleep(POLL_TIME)

    def _time_is_up(self, handoff: Handoff) -> bool:
        stage, started = handoff.history[-1]
        return time.monotonic() - started >= self.limits.for_stage(stage)

    async def _send_heartbeat_if_due(self, client) -> None:
        if time.monotonic() - self._last_beat_time >= HEARTBEAT_TIME:
            await self._send_heartbeat(client)

    async def _send_heartbeat(self, client) -> None:
        self._beat = (self._beat + 1) % 65536
        self._last_beat_time = time.monotonic()
        _check(
            await client.write_register(
                reg.HR_HEARTBEAT, self._beat, device_id=reg.DEVICE_ID
            )
        )

    async def _read_memory(self, client) -> StationMemory:
        answer = _check(
            await client.read_input_registers(
                reg.IR_BOOT_ID, count=4, device_id=reg.DEVICE_ID
            )
        )
        return StationMemory(*answer.registers)

    async def _write_docked(self, client, value: bool):
        return await client.write_coil(
            reg.COIL_DOCKED, value, device_id=reg.DEVICE_ID
        )


def _check(answer):
    """Return the answer, or raise if the station refused the request."""
    if answer.isError():
        raise HandoffError(f"station refused the request: {answer}")
    return answer
