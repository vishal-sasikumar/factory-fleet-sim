"""A simulated PLC station: a Modbus TCP server that receives parts."""

import asyncio
from contextlib import suppress

from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from fleet_sim import registers as reg

# Modbus function codes, used here to pick which table to read or set.
COILS, DISCRETE_INPUTS, HOLDING_REGISTERS, INPUT_REGISTERS = 1, 2, 3, 4

SCAN_TIME = 0.01  # seconds between checks, like a PLC scan cycle


def _bits(count: int) -> list[SimData]:
    return [SimData(0, values=[False] * count, datatype=DataType.BITS)]


def _registers(count: int) -> list[SimData]:
    return [SimData(0, values=[0] * count, datatype=DataType.REGISTERS)]


class Station:
    """Receives parts from one robot at a time.

    count_error and never_done are for tests only. They make the station
    misbehave on purpose, so we can check that the robot notices.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5020,
        transfer_time: float = 0.5,
        count_error: int = 0,
        never_done: bool = False,
    ) -> None:
        self.host = host
        self.port = port  # 0 means "pick any free port"
        self.transfer_time = transfer_time
        self.count_error = count_error
        self.never_done = never_done
        self._server: ModbusTcpServer | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        # Table order: coils, discrete inputs, holding, input registers.
        # Bits are created in groups of 16. We only use the first ones.
        device = SimDevice(
            reg.DEVICE_ID,
            simdata=(_bits(16), _bits(16), _registers(2), _registers(2)),
        )
        self._server = ModbusTcpServer(device, address=(self.host, self.port))
        await self._server.serve_forever(background=True)
        self.port = self._server.transport.sockets[0].getsockname()[1]
        await self._reset()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._server is not None:
            await self._server.shutdown()
            self._server = None

    async def __aenter__(self) -> "Station":
        await self.start()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.stop()

    async def _run(self) -> None:
        """The PLC program: wait for a robot, take the parts, reset."""
        while True:
            await self._wait_for_docked(True)
            await self._set_bit(reg.DI_READY, False)
            if await self._transfer():
                await self._report_done()
            await self._wait_for_docked(False)
            await self._reset()

    async def _transfer(self) -> bool:
        """Simulate moving parts. Return False if the robot leaves early."""
        loop = asyncio.get_running_loop()
        end = loop.time() + self.transfer_time
        while self.never_done or loop.time() < end:
            if not await self._is_docked():
                return False
            await asyncio.sleep(SCAN_TIME)
        return await self._is_docked()

    async def _report_done(self) -> None:
        order_id = await self._get(HOLDING_REGISTERS, reg.HR_ORDER_ID)
        quantity = await self._get(HOLDING_REGISTERS, reg.HR_QUANTITY)
        await self._set_register(
            reg.IR_PARTS_RECEIVED, quantity + self.count_error
        )
        await self._set_register(reg.IR_COMPLETED_ORDER_ID, order_id)
        # Set "done" last, so the robot never sees it with old results.
        await self._set_bit(reg.DI_DONE, True)

    async def _reset(self) -> None:
        # Clear "done" first, and set "ready" only when all else is clear.
        await self._set_bit(reg.DI_DONE, False)
        await self._set_register(reg.IR_PARTS_RECEIVED, 0)
        await self._set_register(reg.IR_COMPLETED_ORDER_ID, 0)
        await self._set_bit(reg.DI_READY, True)

    async def _wait_for_docked(self, wanted: bool) -> None:
        while await self._is_docked() != wanted:
            await asyncio.sleep(SCAN_TIME)

    async def _is_docked(self) -> bool:
        return bool(await self._get(COILS, reg.COIL_DOCKED))

    async def _get(self, table: int, address: int) -> int:
        values = await self._server.async_getValues(
            reg.DEVICE_ID, table, address, 1
        )
        return values[0]

    async def _set_bit(self, address: int, value: bool) -> None:
        await self._server.async_setValues(
            reg.DEVICE_ID, DISCRETE_INPUTS, address, [value]
        )

    async def _set_register(self, address: int, value: int) -> None:
        await self._server.async_setValues(
            reg.DEVICE_ID, INPUT_REGISTERS, address, [value]
        )
