"""A simulated PLC station: a Modbus TCP server that receives parts."""

import asyncio
import json
import random
import time
from contextlib import suppress
from pathlib import Path

from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from fleet_sim import registers as reg

# Modbus function codes, used here to pick which table to read or set.
COILS, DISCRETE_INPUTS, HOLDING_REGISTERS, INPUT_REGISTERS = 1, 2, 3, 4

SCAN_TIME = 0.01  # seconds between checks, like a PLC scan cycle


class RobotLost(Exception):
    """The docked robot's heartbeat stopped."""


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
        heartbeat_timeout: float = 2.0,
        count_error: int = 0,
        never_done: bool = False,
        transfer_log: Path | None = None,
    ) -> None:
        self.host = host
        self.port = port  # 0 means "pick any free port"
        self.transfer_time = transfer_time
        self.heartbeat_timeout = heartbeat_timeout
        self.count_error = count_error
        self.never_done = never_done
        # The station's own list of the parts it received. The robots never
        # see it. It is only used to check them.
        self.transfer_log = transfer_log
        self._transfer_started = 0.0
        self._completed_count = 0
        self._last_beat = 0
        self._last_beat_time = 0.0
        self._reset_button = asyncio.Event()
        self._server: ModbusTcpServer | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        # Table order: coils, discrete inputs, holding, input registers.
        # Bits are created in groups of 16. We only use the first ones.
        device = SimDevice(
            reg.DEVICE_ID,
            simdata=(_bits(16), _bits(16), _registers(3), _registers(6)),
        )
        self._server = ModbusTcpServer(device, address=(self.host, self.port))
        await self._server.serve_forever(background=True)
        self.port = self._server.transport.sockets[0].getsockname()[1]
        self._completed_count = 0
        await self._set_register(reg.IR_BOOT_ID, random.randint(1, 65535))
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

    def press_reset(self) -> None:
        """The operator checked that the dock is clear and pressed reset."""
        self._reset_button.set()

    async def wait_until_undocked(self, limit: float) -> bool:
        """Return False if a robot is still docked after the limit."""
        deadline = time.monotonic() + limit
        while await self._is_docked():
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(SCAN_TIME)
        return True

    async def _run(self) -> None:
        """The PLC program: wait for a robot, take the parts, reset."""
        while True:
            await self._wait_for_docked()
            await self._set_bit(reg.DI_READY, False)
            try:
                if await self._transfer():
                    await self._report_done()
                await self._wait_for_undocked()
            except RobotLost:
                await self._wait_for_operator()
            await self._reset()

    async def _transfer(self) -> bool:
        """Simulate moving parts. Return False if the robot leaves early."""
        self._last_beat_time = time.monotonic()
        # Do not move any parts before the first sign of life.
        while not await self._heartbeat_changed():
            if not await self._is_docked():
                return False
            await asyncio.sleep(SCAN_TIME)

        self._transfer_started = time.monotonic()
        end = self._transfer_started + self.transfer_time
        while self.never_done or time.monotonic() < end:
            if not await self._is_docked():
                return False
            await self._heartbeat_changed()
            await asyncio.sleep(SCAN_TIME)
        return await self._is_docked()

    async def _report_done(self) -> None:
        order_id = await self._get(HOLDING_REGISTERS, reg.HR_ORDER_ID)
        quantity = await self._get(HOLDING_REGISTERS, reg.HR_QUANTITY)
        received = quantity + self.count_error
        self._write_log(order_id, received)
        # Update the memory in one write, so it is never half finished.
        self._completed_count = (self._completed_count + 1) % 65536
        await self._set_registers(
            reg.IR_COMPLETED_COUNT, [self._completed_count, order_id, received]
        )
        await self._set_register(reg.IR_PARTS_RECEIVED, received)
        await self._set_register(reg.IR_COMPLETED_ORDER_ID, order_id)
        # Set "done" last, so the robot never sees it with old results.
        await self._set_bit(reg.DI_DONE, True)

    def _write_log(self, order_id: int, quantity: int) -> None:
        if self.transfer_log is None:
            return
        entry = {
            "order_id": order_id,
            "quantity": quantity,
            "seconds": time.monotonic() - self._transfer_started,
        }
        with self.transfer_log.open("a") as file:
            file.write(json.dumps(entry) + "\n")

    async def _reset(self) -> None:
        # Clear "done" first, and set "ready" only when all else is clear.
        await self._set_bit(reg.DI_DONE, False)
        await self._set_register(reg.IR_PARTS_RECEIVED, 0)
        await self._set_register(reg.IR_COMPLETED_ORDER_ID, 0)
        await self._set_bit(reg.DI_FAULT, False)
        # The next robot must send a number that differs from this one.
        self._last_beat = await self._get(HOLDING_REGISTERS, reg.HR_HEARTBEAT)
        await self._set_bit(reg.DI_READY, True)

    async def _wait_for_operator(self) -> None:
        """Stay blocked, even if "docked" goes off by itself.

        A real robot could still be standing at the dock, so the station
        must not decide alone that it is safe to continue.
        """
        # Forget any reset from before the fault.
        self._reset_button.clear()
        await self._clear_coil(reg.COIL_RESET)
        await self._set_bit(reg.DI_FAULT, True)
        while not (
            self._reset_button.is_set()
            or await self._get(COILS, reg.COIL_RESET)
        ):
            await asyncio.sleep(SCAN_TIME)
        await self._clear_coil(reg.COIL_DOCKED)
        await self._clear_coil(reg.COIL_RESET)

    async def _wait_for_docked(self) -> None:
        while not await self._is_docked():
            await asyncio.sleep(SCAN_TIME)

    async def _wait_for_undocked(self) -> None:
        while await self._is_docked():
            await self._heartbeat_changed()
            await asyncio.sleep(SCAN_TIME)

    async def _heartbeat_changed(self) -> bool:
        """Check the heartbeat. Raise RobotLost if it stopped too long ago."""
        beat = await self._get(HOLDING_REGISTERS, reg.HR_HEARTBEAT)
        now = time.monotonic()
        if beat != self._last_beat:
            self._last_beat = beat
            self._last_beat_time = now
            return True
        if now - self._last_beat_time >= self.heartbeat_timeout:
            raise RobotLost
        return False

    async def _is_docked(self) -> bool:
        return bool(await self._get(COILS, reg.COIL_DOCKED))

    async def _get(self, table: int, address: int) -> int:
        values = await self._server.async_getValues(
            reg.DEVICE_ID, table, address, 1
        )
        return values[0]

    async def _clear_coil(self, address: int) -> None:
        await self._server.async_setValues(
            reg.DEVICE_ID, COILS, address, [False]
        )

    async def _set_bit(self, address: int, value: bool) -> None:
        await self._server.async_setValues(
            reg.DEVICE_ID, DISCRETE_INPUTS, address, [value]
        )

    async def _set_register(self, address: int, value: int) -> None:
        await self._set_registers(address, [value])

    async def _set_registers(self, address: int, values: list[int]) -> None:
        await self._server.async_setValues(
            reg.DEVICE_ID, INPUT_REGISTERS, address, values
        )
