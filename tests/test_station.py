"""Tests for the simulated station, over a real local TCP connection."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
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


async def beat(client):
    """Send one heartbeat: change the number, like a living robot."""
    answer = await client.read_holding_registers(reg.HR_HEARTBEAT)
    await client.write_register(
        reg.HR_HEARTBEAT, (answer.registers[0] + 1) % 65536
    )


async def read_fault(client):
    return (await client.read_discrete_inputs(reg.DI_FAULT)).bits[0]


async def read_memory(client):
    """Return (boot ID, completed count, last order ID, last quantity)."""
    answer = await client.read_input_registers(reg.IR_BOOT_ID, count=4)
    return tuple(answer.registers)


async def wait_for_fault(client):
    async with asyncio.timeout(2):
        while not await read_fault(client):
            await asyncio.sleep(0.01)


async def wait_for_state(client, wanted):
    """Keep reading until the station shows the wanted state."""
    async with asyncio.timeout(2):
        while await read_state(client) != wanted:
            await beat(client)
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


@pytest.mark.parametrize("beats_first", [False, True])
def test_lost_robot_stops_the_transfer_and_blocks_the_station(beats_first):
    async def scenario():
        async with running_station(
            transfer_time=0.4, heartbeat_timeout=0.2
        ) as (station, client):
            await dock(client, order_id=1, quantity=5)
            if beats_first:
                await wait_for_state(client, BUSY)
                await beat(client)
            await wait_for_fault(client)  # no heartbeat from here on
            await asyncio.sleep(0.5)  # longer than the transfer
            assert await read_state(client) == BUSY
            assert not station.done_was_set
            assert (await read_memory(client))[1:] == (0, 0, 0)

    asyncio.run(scenario())


def test_robot_lost_after_done_also_blocks_the_station():
    async def scenario():
        async with running_station(
            transfer_time=0.05, heartbeat_timeout=0.2
        ) as (station, client):
            await dock(client, order_id=1, quantity=5)
            await wait_for_state(client, (False, True, 5, 1))
            await wait_for_fault(client)
            assert (await read_memory(client))[1:] == (1, 1, 5)

    asyncio.run(scenario())


def test_only_the_operator_can_unblock_the_station():
    async def scenario():
        async with running_station(
            transfer_time=0.05, heartbeat_timeout=0.1
        ) as (station, client):
            station.press_reset()  # an early press must not count later
            await dock(client, order_id=1, quantity=5)
            await wait_for_fault(client)
            await undock(client)
            await asyncio.sleep(0.2)
            assert await read_fault(client)
            assert await read_state(client) == BUSY
            await dock(client, order_id=1, quantity=5)  # left at the dock
            station.press_reset()
            await wait_for_state(client, IDLE)
            assert not await read_fault(client)
            await asyncio.sleep(0.1)
            assert await read_state(client) == IDLE

    asyncio.run(scenario())


def test_heartbeat_keeps_a_long_transfer_going():
    async def scenario():
        async with running_station(
            transfer_time=0.6, heartbeat_timeout=0.2
        ) as (station, client):
            await dock(client, order_id=1, quantity=5)
            await wait_for_state(client, (False, True, 5, 1))

    asyncio.run(scenario())


def test_memory_survives_a_reset_but_not_a_restart():
    async def scenario():
        async with running_station(transfer_time=0.02) as (station, client):
            boot_id, *rest = await read_memory(client)
            assert boot_id != 0 and rest == [0, 0, 0]
            for count, order_id in enumerate((7, 8), 1):
                await dock(client, order_id, quantity=5)
                await wait_for_state(client, (False, True, 5, order_id))
                await undock(client)
                await wait_for_state(client, IDLE)
                assert await read_memory(client) == (
                    boot_id, count, order_id, 5
                )

        async with running_station() as (station, client):
            new_boot_id, *rest = await read_memory(client)
            assert new_boot_id != boot_id and rest == [0, 0, 0]

    asyncio.run(scenario())


def test_station_writes_down_every_completed_transfer(tmp_path):
    log = tmp_path / "station.log"

    async def scenario():
        async with running_station(
            transfer_time=0.2, transfer_log=log
        ) as (station, client):
            # A robot that leaves early delivers nothing.
            await dock(client, order_id=6, quantity=10)
            await wait_for_state(client, BUSY)
            await undock(client)
            await wait_for_state(client, IDLE)
            assert not log.exists()
            # The same order twice must show up as two deliveries.
            for _ in range(2):
                await dock(client, order_id=7, quantity=10)
                await wait_for_state(client, (False, True, 10, 7))
                await undock(client)
                await wait_for_state(client, IDLE)

    asyncio.run(scenario())
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(e["order_id"], e["quantity"]) for e in entries] == [
        (7, 10), (7, 10)
    ]
    # The measured time of a 0.2 s transfer.
    assert all(0.2 <= entry["seconds"] < 0.4 for entry in entries)
