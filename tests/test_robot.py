"""Tests for the robot, against a real simulated station over TCP."""

import asyncio
import socket

import pytest
from pymodbus.client import AsyncModbusTcpClient

from fleet_sim import registers as reg
from fleet_sim.robot import HandoffError, Robot
from fleet_sim.station import Station


class WrongIdStation(Station):
    """Reports a different order ID from the one it was given."""

    async def _set_register(self, address, value):
        if address == reg.IR_COMPLETED_ORDER_ID and value:
            value += 1
        await super()._set_register(address, value)


class StuckDoneStation(Station):
    """Never turns "done" off again after a transfer."""

    async def _set_bit(self, address, value):
        if address == reg.DI_DONE and not value:
            return
        await super()._set_bit(address, value)


def make_robot(port, time_limit=2.0):
    return Robot("robot-1", port=port, drive_time=0, time_limit=time_limit)


async def wait_until_reset(station):
    """The station only gets ready again once "docked" is cleared."""
    async with asyncio.timeout(2):
        while not await station._get(2, reg.DI_READY):
            await asyncio.sleep(0.01)
    assert not await station._is_docked()


def test_robot_delivers_two_orders_in_a_row():
    async def scenario():
        async with Station(port=0, transfer_time=0.05) as station:
            robot = make_robot(station.port)
            await robot.deliver(order_id=1, quantity=5)
            await robot.deliver(order_id=2, quantity=65535)
            await wait_until_reset(station)

    asyncio.run(scenario())


def test_order_is_written_before_docked(monkeypatch):
    writes = []
    real_registers = AsyncModbusTcpClient.write_registers
    real_coil = AsyncModbusTcpClient.write_coil

    def record_registers(self, address, values, **kwargs):
        writes.append(("order", values))
        return real_registers(self, address, values, **kwargs)

    def record_coil(self, address, value, **kwargs):
        writes.append(("docked", value))
        return real_coil(self, address, value, **kwargs)

    monkeypatch.setattr(
        AsyncModbusTcpClient, "write_registers", record_registers
    )
    monkeypatch.setattr(AsyncModbusTcpClient, "write_coil", record_coil)

    async def scenario():
        async with Station(port=0, transfer_time=0.05) as station:
            await make_robot(station.port).deliver(order_id=1, quantity=5)

    asyncio.run(scenario())
    assert writes == [("order", [1, 5]), ("docked", True), ("docked", False)]


@pytest.mark.parametrize(
    "station_type, settings, reason",
    [
        (Station, {"count_error": -1}, "wrong count: sent 5"),
        (Station, {"never_done": True}, "waiting for done on"),
        (WrongIdStation, {}, "wrong order ID: sent 1"),
    ],
)
def test_robot_undocks_after_a_failed_handoff(station_type, settings, reason):
    async def scenario():
        async with station_type(
            port=0, transfer_time=0.05, **settings
        ) as station:
            robot = make_robot(station.port, time_limit=0.5)
            with pytest.raises(HandoffError, match=reason):
                await robot.deliver(order_id=1, quantity=5)
            await wait_until_reset(station)

    asyncio.run(scenario())


def test_done_stuck_on_after_undocking_is_a_failure():
    async def scenario():
        async with StuckDoneStation(port=0, transfer_time=0.05) as station:
            robot = make_robot(station.port, time_limit=0.5)
            with pytest.raises(HandoffError, match="waiting for done off"):
                await robot.deliver(order_id=1, quantity=5)
            assert not await station._is_docked()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "address, value", [(reg.DI_DONE, True), (reg.DI_READY, False)]
)
def test_robot_does_not_dock_at_an_unready_station(address, value):
    async def scenario():
        async with Station(port=0) as station:
            await station._set_bit(address, value)
            robot = make_robot(station.port, time_limit=0.2)
            with pytest.raises(
                HandoffError, match="waiting for ready on and done off"
            ):
                await robot.deliver(order_id=1, quantity=5)
            # The order was never written, so the robot never docked.
            assert await station._get(3, reg.HR_ORDER_ID) == 0

    asyncio.run(scenario())


def test_station_not_running():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]

    async def scenario():
        async with asyncio.timeout(2):
            with pytest.raises(HandoffError, match="could not connect"):
                await make_robot(port).deliver(order_id=1, quantity=5)

    asyncio.run(scenario())


def test_station_stops_during_transfer():
    async def scenario():
        async with Station(port=0, never_done=True) as station:
            robot = make_robot(station.port)
            delivery = asyncio.create_task(robot.deliver(1, 5))
            async with asyncio.timeout(2):
                while not await station._is_docked():
                    await asyncio.sleep(0.01)
            await station.stop()
            async with asyncio.timeout(4):
                with pytest.raises(HandoffError, match="connection problem"):
                    await delivery

    asyncio.run(scenario())
