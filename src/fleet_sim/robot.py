"""A simulated robot: drives to a station and hands parts over."""

import asyncio
import time
from contextlib import suppress

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from fleet_sim import registers as reg
from fleet_sim.handoff import Handoff, Stage, TimeLimits

POLL_TIME = 0.01  # seconds between reads while waiting


class HandoffError(Exception):
    """A stage failed. The message says why."""


class Robot:
    def __init__(
        self,
        name: str,
        host: str = "127.0.0.1",
        port: int = 5020,
        drive_time: float = 0.5,
        limits: TimeLimits = TimeLimits(),
    ) -> None:
        self.name = name
        self.host = host
        self.port = port
        self.drive_time = drive_time
        self.limits = limits

    async def deliver(self, order_id: int, quantity: int) -> Handoff:
        """Deliver one order and return the record of what happened."""
        handoff = Handoff(order_id, quantity)
        await asyncio.sleep(self.drive_time)  # simulated driving
        client = AsyncModbusTcpClient(
            self.host,
            port=self.port,
            timeout=self.limits.request,
            retries=0,  # we decide ourselves what is safe to resend
            reconnect_delay=0,  # do not reconnect by itself
        )
        try:
            await self._run_stages(client, handoff)
        finally:
            if handoff.stage not in (Stage.FINISHED, Stage.FAILED):
                # The program was stopped halfway. Try once to undock.
                with suppress(ModbusException):
                    await self._write_docked(client, False)
            client.close()
        return handoff

    async def _run_stages(self, client, handoff: Handoff) -> None:
        handoff.move_to(Stage.WAIT_READY)
        try:
            await self._prepare(client, handoff)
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
        # Write the order first. "Docked" is only set in the next stage.
        _check(
            await client.write_registers(
                reg.HR_ORDER_ID,
                [handoff.order_id, handoff.quantity],
                device_id=reg.DEVICE_ID,
            )
        )

    async def _dock(self, client, handoff: Handoff) -> None:
        # Send this only once. Never resend the start signal.
        _check(await self._write_docked(client, True))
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
        while True:
            try:
                _check(await self._write_docked(client, False))
                break
            except (HandoffError, ModbusException) as error:
                if self._time_is_up(handoff):
                    raise HandoffError(
                        f"could not clear docked: {error}"
                    ) from error
            await asyncio.sleep(POLL_TIME)
        await self._wait_for(client, handoff, done=False, ready=True)

    async def _wait_for(self, client, handoff, **wanted: bool) -> None:
        """Read "ready" and "done" until they match, or time runs out."""
        while True:
            answer = _check(
                await client.read_discrete_inputs(
                    reg.DI_READY, count=2, device_id=reg.DEVICE_ID
                )
            )
            state = {"ready": answer.bits[0], "done": answer.bits[1]}
            if all(state[name] == value for name, value in wanted.items()):
                return
            if self._time_is_up(handoff):
                goal = " and ".join(
                    f"{name} {'on' if value else 'off'}"
                    for name, value in wanted.items()
                )
                raise HandoffError(f"time limit reached, waiting for {goal}")
            await asyncio.sleep(POLL_TIME)

    def _time_is_up(self, handoff: Handoff) -> bool:
        stage, started = handoff.history[-1]
        return time.monotonic() - started >= self.limits.for_stage(stage)

    async def _write_docked(self, client, value: bool):
        return await client.write_coil(
            reg.COIL_DOCKED, value, device_id=reg.DEVICE_ID
        )


def _check(answer):
    """Return the answer, or raise if the station refused the request."""
    if answer.isError():
        raise HandoffError(f"station refused the request: {answer}")
    return answer
