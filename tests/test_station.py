"""Tests for the simulated station, over a real local TCP connection."""

import asyncio
from contextlib import asynccontextmanager

from pymodbus.client import AsyncModbusTcpClient

from fleet_sim import registers as reg
from fleet_sim.station import Station

# What a robot sees: (ready, done, parts received, completed order ID)
IDLE = (True, False, 0, 0)
BUSY = (False, False, 0, 0)


class RecordingStation(Station):
    """A station that remembers if "done" was ever set, however briefly."""

    done_was_set = False

    async def _set_bit(self, address, value):
        if address == reg.DI_DONE and value:
            self.done_was_set = True
        await super()._set_bit(address, value)


@asynccontextmanager
async def running_station(**settings):
    """Start a station on a free port and connect a client to it."""
    async with RecordingStation(port=0, **settings) as station:
        client = AsyncModbusTcpClient(station.host, port=station.port)
        assert await client.connect()
        try:
            yield station, client
        finally:
            client.close()


async def read_state(client):
    bits = await client.read_discrete_inputs(reg.DI_READY, count=2)
    regs = await client.read_input_registers(reg.IR_PARTS_RECEIVED, count=2)
    assert not bits.isError() and not regs.isError()
    return (*bits.bits[:2], *regs.registers)


async def wait_for_state(client, wanted):
    """Keep reading until the station shows the wanted state."""
    async with asyncio.timeout(2):
        while await read_state(client) != wanted:
            await asyncio.sleep(0.01)


async def dock(client, order_id, quantity):
    await client.write_registers(reg.HR_ORDER_ID, [order_id, quantity])
    await client.write_coil(reg.COIL_DOCKED, True)


async def undock(client):
    await client.write_coil(reg.COIL_DOCKED, False)


def test_station_starts_ready_and_empty():
    async def scenario():
        async with running_station() as (station, client):
            assert await read_state(client) == IDLE

    asyncio.run(scenario())


def test_full_handoff_then_reset():
    async def scenario():
        async with running_station(transfer_time=0.2) as (station, client):
            await dock(client, order_id=65535, quantity=5)
            await wait_for_state(client, BUSY)
            await wait_for_state(client, (False, True, 5, 65535))
            assert station.done_was_set
            await undock(client)
            await wait_for_state(client, IDLE)

    asyncio.run(scenario())


def test_early_undock_never_sets_done():
    async def scenario():
        async with running_station(transfer_time=0.2) as (station, client):
            await dock(client, order_id=1, quantity=5)
            await wait_for_state(client, BUSY)
            await undock(client)
            await wait_for_state(client, IDLE)
            # Wait for longer than the transfer would have taken.
            await asyncio.sleep(0.4)
            assert await read_state(client) == IDLE
            assert not station.done_was_set

    asyncio.run(scenario())


def test_station_works_again_after_a_cancelled_transfer():
    async def scenario():
        async with running_station(transfer_time=60) as (station, client):
            await dock(client, order_id=1, quantity=5)
            await wait_for_state(client, BUSY)
            await undock(client)
            # The reset must come right away, not after 60 seconds.
            await wait_for_state(client, IDLE)
            station.transfer_time = 0.05
            await dock(client, order_id=2, quantity=7)
            await wait_for_state(client, (False, True, 7, 2))

    asyncio.run(scenario())


def test_count_error_setting_gives_a_wrong_count():
    async def scenario():
        async with running_station(
            transfer_time=0.05, count_error=-1
        ) as (station, client):
            await dock(client, order_id=1, quantity=5)
            await wait_for_state(client, (False, True, 4, 1))

    asyncio.run(scenario())


def test_never_done_setting_stays_busy():
    async def scenario():
        async with running_station(
            transfer_time=0.05, never_done=True
        ) as (station, client):
            await dock(client, order_id=1, quantity=5)
            await wait_for_state(client, BUSY)
            await asyncio.sleep(0.3)
            assert await read_state(client) == BUSY

    asyncio.run(scenario())
