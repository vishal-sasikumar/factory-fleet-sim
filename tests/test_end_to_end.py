"""End-to-end tests: order -> fleet manager -> robot -> station."""

import asyncio
import socket

import pytest

from fleet_sim.handoff import Delivered, TimeLimits
from fleet_sim.manager import FleetManager
from fleet_sim.orders import Order, OrderStatus
from fleet_sim.robot import Robot
from fleet_sim.station import Station

# Short limits keep the tests fast.
LIMITS = TimeLimits(
    wait_ready=0.3, docked=0.3, transfer=0.4, undocking=0.3, request=0.1
)


async def run_order(port, order):
    robot = Robot("robot-1", port=port, drive_time=0.05, limits=LIMITS)
    async with asyncio.timeout(3):
        return await FleetManager(robot).run_order(order)


def run_with_station(order, **settings):
    async def scenario():
        async with Station(port=0, transfer_time=0.05, **settings) as station:
            return await run_order(station.port, order)

    return asyncio.run(scenario())


def test_good_order_ends_complete():
    order = Order(order_id=1, quantity=5)
    run_with_station(order)
    assert order.status is OrderStatus.COMPLETE
    assert order.delivered is Delivered.YES
    assert order.failure_reason is None


def test_wrong_count_ends_failed_and_returns_the_details():
    order = Order(order_id=1, quantity=5)
    handoff = run_with_station(order, count_error=-1)
    assert order.status is OrderStatus.FAILED
    assert order.delivered is Delivered.UNKNOWN
    assert order.failure_reason == (
        "TRANSFER: wrong count: expected 5, station reported 4"
    )
    assert handoff.reported_quantity == 4


def test_station_that_never_finishes_ends_failed():
    order = Order(order_id=1, quantity=5)
    run_with_station(order, never_done=True)
    assert order.status is OrderStatus.FAILED
    assert order.delivered is Delivered.UNKNOWN
    assert order.failure_reason == (
        "TRANSFER: time limit reached, waiting for done on"
    )


def test_station_not_running_ends_failed():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    order = Order(order_id=1, quantity=5)
    asyncio.run(run_order(port, order))
    assert order.status is OrderStatus.FAILED
    assert order.delivered is Delivered.NO
    assert order.failure_reason == "WAIT_READY: could not connect to station"


def test_finished_order_cannot_run_again():
    order = Order(order_id=1, quantity=5)
    run_with_station(order)
    with pytest.raises(ValueError, match="COMPLETE to ASSIGNED"):
        run_with_station(order)
    assert order.status is OrderStatus.COMPLETE
