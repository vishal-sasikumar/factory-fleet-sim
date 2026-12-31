"""End-to-end tests: order -> fleet manager -> robot -> station."""

import asyncio
import socket

import pytest

from fleet_sim.manager import FleetManager
from fleet_sim.orders import Order, OrderStatus
from fleet_sim.robot import Robot
from fleet_sim.station import Station


async def run_order(port, order):
    """Run one order with a 0.5 second limit, and never hang."""
    robot = Robot("robot-1", port=port, drive_time=0.05, time_limit=0.5)
    async with asyncio.timeout(2):
        await FleetManager(robot).run_order(order)


def run_with_station(order, **settings):
    async def scenario():
        async with Station(port=0, transfer_time=0.05, **settings) as station:
            await run_order(station.port, order)

    asyncio.run(scenario())


def test_good_order_ends_complete():
    order = Order(order_id=1, quantity=5)
    run_with_station(order)
    assert order.status is OrderStatus.COMPLETE
    assert order.failure_reason is None


def test_wrong_count_ends_failed():
    order = Order(order_id=1, quantity=5)
    run_with_station(order, count_error=-1)
    assert order.status is OrderStatus.FAILED
    assert order.failure_reason == "wrong count: sent 5, station received 4"


def test_station_that_never_finishes_ends_failed():
    order = Order(order_id=1, quantity=5)
    run_with_station(order, never_done=True)
    assert order.status is OrderStatus.FAILED
    assert order.failure_reason == "time limit reached, waiting for done on"


def test_station_not_running_ends_failed():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    order = Order(order_id=1, quantity=5)
    asyncio.run(run_order(port, order))
    assert order.status is OrderStatus.FAILED
    assert order.failure_reason == "could not connect to station"


def test_finished_order_cannot_run_again():
    order = Order(order_id=1, quantity=5)
    run_with_station(order)
    with pytest.raises(ValueError, match="COMPLETE to ASSIGNED"):
        run_with_station(order)
    assert order.status is OrderStatus.COMPLETE
