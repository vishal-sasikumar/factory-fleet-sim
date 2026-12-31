"""Tests for the Order class."""

import pytest

from fleet_sim.handoff import Delivered
from fleet_sim.orders import MAX_ATTEMPTS, Order, OrderStatus


@pytest.mark.parametrize("value", [1, 65535])
def test_lowest_and_highest_values_are_accepted(value):
    order = Order(order_id=value, quantity=value)
    assert order.status is OrderStatus.NEW


@pytest.mark.parametrize("value", [-1, 0, 65536])
def test_order_id_outside_limits_is_rejected(value):
    with pytest.raises(ValueError, match="order_id"):
        Order(order_id=value, quantity=5)


@pytest.mark.parametrize("value", [-1, 0, 65536])
def test_quantity_outside_limits_is_rejected(value):
    with pytest.raises(ValueError, match="quantity"):
        Order(order_id=1, quantity=value)


@pytest.mark.parametrize("value", [1.5, "5", True, None])
def test_quantity_must_be_a_whole_number(value):
    with pytest.raises(TypeError, match="quantity"):
        Order(order_id=1, quantity=value)


def assigned_order():
    order = Order(order_id=1, quantity=5)
    order.assign()
    return order


@pytest.mark.parametrize("reason", [None, "UNDOCKING: a problem"])
def test_delivered_order_is_complete_even_if_undocking_failed(reason):
    order = assigned_order()
    order.end_attempt(Delivered.YES, reason)
    assert order.status is OrderStatus.COMPLETE
    assert order.failure_reason is None


def test_unknown_order_is_held_and_never_retried():
    order = assigned_order()
    order.end_attempt(Delivered.UNKNOWN, "TRANSFER: a problem")
    assert order.attempts_left > 0
    assert order.status is OrderStatus.HELD
    assert order.failure_reason == "TRANSFER: a problem"


def test_undelivered_order_is_retried_until_no_attempts_are_left():
    order = Order(order_id=1, quantity=5)
    statuses = []
    for _ in range(MAX_ATTEMPTS):
        order.assign()
        order.end_attempt(Delivered.NO, "WAIT_READY: a problem")
        statuses.append(order.status)
    assert statuses == [
        OrderStatus.NEW, OrderStatus.NEW, OrderStatus.FAILED
    ]
    assert order.failure_reason == "WAIT_READY: a problem"


def test_order_that_cannot_be_retried_fails_at_once():
    order = assigned_order()
    order.end_attempt(Delivered.NO, "unknown station", can_retry=False)
    assert order.status is OrderStatus.FAILED


@pytest.mark.parametrize("delivered", list(Delivered))
def test_attempt_cannot_end_before_it_starts(delivered):
    order = Order(order_id=1, quantity=5)
    with pytest.raises(ValueError, match="cannot go from NEW"):
        order.end_attempt(delivered, "a problem")
    assert order.status is OrderStatus.NEW


def test_finished_order_cannot_start_again():
    order = assigned_order()
    order.end_attempt(Delivered.YES, None)
    with pytest.raises(ValueError, match="COMPLETE to ASSIGNED"):
        order.assign()
