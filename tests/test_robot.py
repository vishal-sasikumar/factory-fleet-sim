"""Tests for the robot, against a real simulated station over TCP."""

import asyncio
import functools
import socket
import sys
import time

import pytest
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusIOException

from fleet_sim import registers as reg
from fleet_sim.cpp_robot import CppRobot
from fleet_sim.docks import Dock
from fleet_sim.handoff import Delivered, Stage, TimeLimits
from fleet_sim.robot import Robot
from fleet_sim.station import Station

# Short limits keep the tests fast.
LIMITS = TimeLimits(
    wait_ready=0.3, docked=0.3, transfer=0.4, undocking=0.3, request=0.1
)


@pytest.fixture(autouse=True)
def use_driver(driver, monkeypatch):
    """Run every test here with the Python and the C++ driver."""
    if driver is not None:
        robot = functools.partial(CppRobot, driver=driver)
        monkeypatch.setattr(sys.modules[__name__], "Robot", robot)


class WrongIdStation(Station):
    """Reports a different order ID from the one it was given."""

    async def _set_register(self, address, value):
        if address == reg.IR_COMPLETED_ORDER_ID and value:
            value += 1
        await super()._set_register(address, value)


class StuckBitStation(Station):
    """Ignores one change: the chosen bit never gets the chosen value."""

    stuck = None

    async def _set_bit(self, address, value):
        if (address, value) != self.stuck:
            await super()._set_bit(address, value)


async def nothing_to_save(memory):
    pass


async def deliver_to(port, order_id=1, quantity=5):
    robot = Robot("robot-1", drive_time=0, limits=LIMITS)
    dock = Dock("A", port)
    return await robot.deliver(order_id, quantity, dock, nothing_to_save)


def deliver(station_type=Station, transfer_time=0.05, stuck=None, **settings):
    """Deliver order 1, 5 parts. Return the record and if still docked."""

    async def scenario():
        async with station_type(
            port=0, transfer_time=transfer_time, **settings
        ) as station:
            station.stuck = stuck
            async with asyncio.timeout(3):
                handoff = await deliver_to(station.port)
            return handoff, await station._is_docked()

    return asyncio.run(scenario())


def stages(handoff):
    return [stage for stage, _ in handoff.history]


@pytest.fixture
def docked_writes(monkeypatch):
    """Record every "docked" write, and fail the ones a test asks for."""

    class Writes:
        fail_value = None  # which value should fail: True or False
        fail_times = 0
        lose_reply_only = False  # True: the station still gets the write

    writes = Writes()
    writes.sent = []
    real_write = AsyncModbusTcpClient.write_coil

    async def write_coil(self, address, value, **kwargs):
        writes.sent.append(value)
        fail = value == writes.fail_value and writes.fail_times > 0
        if fail:
            writes.fail_times -= 1
            if writes.lose_reply_only:
                await real_write(self, address, value, **kwargs)
            raise ModbusIOException("simulated lost request")
        return await real_write(self, address, value, **kwargs)

    monkeypatch.setattr(AsyncModbusTcpClient, "write_coil", write_coil)
    return writes


def test_robot_delivers_two_orders_in_a_row():
    async def scenario():
        async with Station(port=0, transfer_time=0.05) as station:
            return [
                await deliver_to(station.port, 1, 5),
                await deliver_to(station.port, 2, 65535),
            ]

    for handoff in asyncio.run(scenario()):
        assert handoff.stage is Stage.FINISHED
        assert handoff.delivered is Delivered.YES
        assert handoff.failure_reason is None


def test_order_is_written_before_docked(monkeypatch, docked_writes):
    real_write = AsyncModbusTcpClient.write_registers

    async def write_registers(self, address, values, **kwargs):
        docked_writes.sent.append(values)
        return await real_write(self, address, values, **kwargs)

    monkeypatch.setattr(
        AsyncModbusTcpClient, "write_registers", write_registers
    )
    deliver()
    assert docked_writes.sent == [[1, 5], True, False]


@pytest.mark.parametrize(
    "station_type, settings, reason, delivered",
    [
        (
            StuckBitStation,
            {"stuck": (reg.DI_READY, False), "transfer_time": 60},
            "DOCKED: time limit reached, waiting for ready off",
            Delivered.NO,
        ),
        (
            Station,
            {"never_done": True},
            "TRANSFER: time limit reached, waiting for done on",
            Delivered.NO,
        ),
        (
            StuckBitStation,
            {"stuck": (reg.DI_DONE, False)},
            "UNDOCKING: time limit reached, "
            "waiting for ready on and done off",
            Delivered.YES,
        ),
        (
            StuckBitStation,
            {"stuck": (reg.DI_READY, True)},
            "UNDOCKING: time limit reached, "
            "waiting for ready on and done off",
            Delivered.YES,
        ),
    ],
)
def test_each_stage_after_docking_has_its_own_limit(
    station_type, settings, reason, delivered
):
    handoff, still_docked = deliver(station_type, **settings)
    assert handoff.failure_reason == reason
    assert handoff.delivered is delivered
    assert stages(handoff)[-2:] == [Stage.UNDOCKING, Stage.FAILED]
    assert not still_docked


@pytest.mark.parametrize(
    "address, value", [(reg.DI_DONE, True), (reg.DI_READY, False)]
)
def test_robot_does_not_dock_at_an_unready_station(
    address, value, docked_writes
):
    async def scenario():
        async with Station(port=0) as station:
            await station._set_bit(address, value)
            return await deliver_to(station.port)

    handoff = asyncio.run(scenario())
    assert handoff.failure_reason == (
        "WAIT_READY: time limit reached, waiting for ready on and done off"
    )
    assert handoff.delivered is Delivered.NO
    assert stages(handoff) == [
        Stage.DRIVING,
        Stage.WAIT_TURN,
        Stage.WAIT_READY,
        Stage.FAILED,
    ]
    assert docked_writes.sent == []


@pytest.mark.parametrize(
    "station_type, settings, reported, reason",
    [
        (Station, {"count_error": -1}, (1, 4), "TRANSFER: wrong count"),
        (WrongIdStation, {}, (2, 5), "TRANSFER: wrong order ID"),
    ],
)
def test_wrong_results_are_saved_and_robot_undocks(
    station_type, settings, reported, reason
):
    handoff, still_docked = deliver(station_type, **settings)
    assert handoff.failure_reason.startswith(reason)
    assert (handoff.order_id, handoff.quantity) == (1, 5)
    assert (handoff.reported_order_id, handoff.reported_quantity) == reported
    assert handoff.delivered is Delivered.UNKNOWN
    assert stages(handoff)[-2:] == [Stage.UNDOCKING, Stage.FAILED]
    assert not still_docked


def test_lost_reply_to_docked_is_never_resent(docked_writes):
    docked_writes.fail_value = True
    docked_writes.fail_times = 1
    docked_writes.lose_reply_only = True
    handoff, still_docked = deliver(transfer_time=60)
    assert handoff.failure_reason.startswith("DOCKED: ")
    assert handoff.delivered is Delivered.NO  # the station told us
    assert docked_writes.sent == [True, False]
    assert not still_docked


def test_clearing_docked_is_sent_again_if_it_fails(docked_writes):
    docked_writes.fail_value = False
    docked_writes.fail_times = 1
    handoff, still_docked = deliver()
    assert docked_writes.sent == [True, False, False]
    assert handoff.stage is Stage.FINISHED
    assert handoff.failure_reason is None
    assert not still_docked


def test_clearing_docked_stops_at_the_stage_limit(docked_writes):
    docked_writes.fail_value = False
    docked_writes.fail_times = 10**6
    handoff, still_docked = deliver()
    assert handoff.failure_reason.startswith(
        "UNDOCKING: could not clear docked"
    )
    assert handoff.delivered is Delivered.YES
    assert docked_writes.sent.count(False) > 1
    (_, undocking), (_, failed) = handoff.history[-2:]
    assert LIMITS.undocking <= failed - undocking < LIMITS.undocking + 0.3
    assert still_docked


def test_first_reason_is_kept_when_undocking_also_fails(docked_writes):
    docked_writes.fail_value = False
    docked_writes.fail_times = 10**6
    handoff, _ = deliver(never_done=True)
    assert handoff.failure_reason == (
        "TRANSFER: time limit reached, waiting for done on"
    )
    assert stages(handoff)[-2:] == [Stage.UNDOCKING, Stage.FAILED]


def test_station_not_running():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    started = time.monotonic()
    handoff = asyncio.run(deliver_to(port))
    assert time.monotonic() - started < 1
    assert handoff.failure_reason.startswith(
        "WAIT_READY: could not connect to station"
    )
    assert handoff.delivered is Delivered.NO


def test_station_stops_during_transfer():
    async def scenario():
        async with Station(port=0, never_done=True) as station:
            delivery = asyncio.create_task(deliver_to(station.port))
            async with asyncio.timeout(2):
                while await station._get(2, reg.DI_READY):
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.1)  # let the robot reach TRANSFER
                await station.stop()
                return await delivery

    handoff = asyncio.run(scenario())
    assert handoff.failure_reason.startswith("TRANSFER: ")
    assert handoff.delivered is Delivered.UNKNOWN
    assert stages(handoff)[-2:] == [Stage.UNDOCKING, Stage.FAILED]


def drop_connections(station):
    """Cut every open connection, like a pulled network cable."""
    for connection in list(station._server.active_connections.values()):
        connection.close()


async def wait_until_docked(station):
    async with asyncio.timeout(2):
        while await station._get(2, reg.DI_READY):
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)  # let the robot reach TRANSFER


def test_dropped_connection_during_transfer_is_recovered():
    """The robot reconnects and undocks, and the station works again."""

    async def scenario():
        async with Station(port=0, transfer_time=0.3) as station:
            delivery = asyncio.create_task(deliver_to(station.port))
            await wait_until_docked(station)
            drop_connections(station)
            return await delivery, await deliver_to(station.port, 2, 8)

    dropped, next_one = asyncio.run(scenario())
    assert dropped.failure_reason.startswith("TRANSFER: ")
    assert dropped.delivered is Delivered.NO
    assert next_one.stage is Stage.FINISHED


def test_connection_dropped_after_the_parts_arrived():
    """The robot never sees "done", but the station remembers."""

    class DropsWhenDone(Station):
        async def _report_done(self):
            await super()._report_done()
            drop_connections(self)

    handoff, still_docked = deliver(DropsWhenDone)
    assert handoff.stage is Stage.FAILED
    assert handoff.reported_order_id is None
    assert handoff.delivered is Delivered.YES
    assert not still_docked


def test_restarted_station_has_forgotten_so_it_stays_unknown():
    async def scenario():
        async with Station(port=0, transfer_time=0.3) as station:
            delivery = asyncio.create_task(deliver_to(station.port))
            await wait_until_docked(station)
            await station.stop()
            await station.start()  # same port, new boot ID
            return await delivery

    handoff = asyncio.run(scenario())
    assert handoff.stage is Stage.FAILED
    assert handoff.memory_before is not None
    assert handoff.delivered is Delivered.UNKNOWN


def test_robot_sends_heartbeats_during_a_long_transfer():
    async def scenario():
        limits = TimeLimits(transfer=2.0)
        robot = Robot("robot-1", drive_time=0, limits=limits)
        async with Station(
            port=0, transfer_time=1.0, heartbeat_timeout=0.5
        ) as station:
            dock = Dock("A", station.port)
            return await robot.deliver(1, 5, dock, nothing_to_save)

    assert asyncio.run(scenario()).stage is Stage.FINISHED


def test_robot_gives_up_at_once_if_the_station_needs_an_operator(
    docked_writes,
):
    async def scenario():
        async with Station(port=0) as station:
            await station._set_bit(reg.DI_READY, False)
            await station._set_bit(reg.DI_FAULT, True)
            return await deliver_to(station.port)

    handoff = asyncio.run(scenario())
    assert handoff.failure_reason == (
        "WAIT_READY: station is blocked and needs an operator"
    )
    assert handoff.delivered is Delivered.NO
    assert docked_writes.sent == []
