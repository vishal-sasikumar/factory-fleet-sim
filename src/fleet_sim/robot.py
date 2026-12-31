"""A simulated robot: drives to a station and hands parts over."""

import asyncio
from contextlib import suppress

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from fleet_sim import registers as reg

POLL_TIME = 0.01  # seconds between reads while waiting
REQUEST_TIMEOUT = 1  # seconds to wait for one Modbus answer


class HandoffError(Exception):
    """The delivery failed. The message says why."""


class Robot:
    def __init__(
        self,
        name: str,
        host: str = "127.0.0.1",
        port: int = 5020,
        drive_time: float = 0.5,
        time_limit: float = 10.0,
    ) -> None:
        self.name = name
        self.host = host
        self.port = port
        self.drive_time = drive_time
        self.time_limit = time_limit  # seconds for the whole delivery

    async def deliver(self, order_id: int, quantity: int) -> None:
        """Deliver one order. Raise HandoffError if anything goes wrong."""
        deadline = asyncio.get_running_loop().time() + self.time_limit
        await asyncio.sleep(self.drive_time)  # simulated driving
        client = AsyncModbusTcpClient(
            self.host,
            port=self.port,
            timeout=REQUEST_TIMEOUT,
            retries=0,
            reconnect_delay=0,  # do not reconnect by itself
        )
        try:
            if not await client.connect():
                raise HandoffError("could not connect to station")
            await self._hand_over(client, order_id, quantity, deadline)
        except ModbusException as error:
            raise HandoffError(f"connection problem: {error}") from error
        finally:
            client.close()

    async def _hand_over(self, client, order_id, quantity, deadline) -> None:
        await self._wait_for(client, deadline, ready=True, done=False)

        # Write the order first, then set "docked".
        _check(
            await client.write_registers(
                reg.HR_ORDER_ID, [order_id, quantity], device_id=reg.DEVICE_ID
            )
        )
        try:
            _check(await self._set_docked(client, True))
            await self._wait_for(client, deadline, done=True)
            await self._check_result(client, order_id, quantity)
        finally:
            # Always undock, even after an error. If the connection is
            # gone this cannot work, so do not hide the first error.
            with suppress(ModbusException):
                await self._set_docked(client, False)

        await self._wait_for(client, deadline, done=False)

    async def _check_result(self, client, order_id, quantity) -> None:
        answer = _check(
            await client.read_input_registers(
                reg.IR_PARTS_RECEIVED, count=2, device_id=reg.DEVICE_ID
            )
        )
        parts_received, completed_id = answer.registers
        if completed_id != order_id:
            raise HandoffError(
                f"wrong order ID: sent {order_id}, "
                f"station reported {completed_id}"
            )
        if parts_received != quantity:
            raise HandoffError(
                f"wrong count: sent {quantity}, "
                f"station received {parts_received}"
            )

    async def _wait_for(self, client, deadline, **wanted: bool) -> None:
        """Read "ready" and "done" until they match, or time runs out."""
        loop = asyncio.get_running_loop()
        while True:
            answer = _check(
                await client.read_discrete_inputs(
                    reg.DI_READY, count=2, device_id=reg.DEVICE_ID
                )
            )
            state = {"ready": answer.bits[0], "done": answer.bits[1]}
            if all(state[name] == value for name, value in wanted.items()):
                return
            if loop.time() >= deadline:
                goal = " and ".join(
                    f"{name} {'on' if value else 'off'}"
                    for name, value in wanted.items()
                )
                raise HandoffError(f"time limit reached, waiting for {goal}")
            await asyncio.sleep(POLL_TIME)

    async def _set_docked(self, client, value: bool):
        return await client.write_coil(
            reg.COIL_DOCKED, value, device_id=reg.DEVICE_ID
        )


def _check(answer):
    """Return the answer, or raise if the station refused the request."""
    if answer.isError():
        raise HandoffError(f"station refused the request: {answer}")
    return answer
