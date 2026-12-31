"""Tests for the Order class."""

import pytest

from fleet_sim.orders import Order, OrderStatus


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


def test_order_can_be_assigned_then_completed():
    order = Order(order_id=1, quantity=5)
    order.assign()
    assert order.status is OrderStatus.ASSIGNED
    order.complete()
    assert order.status is OrderStatus.COMPLETE


def test_failed_order_keeps_its_reason():
    order = Order(order_id=1, quantity=5)
    order.assign()
    order.fail("wrong count")
    assert order.status is OrderStatus.FAILED
    assert order.failure_reason == "wrong count"


def test_new_order_cannot_skip_to_complete():
    order = Order(order_id=1, quantity=5)
    with pytest.raises(ValueError, match="NEW to COMPLETE"):
        order.complete()
    assert order.status is OrderStatus.NEW


def test_completed_order_cannot_fail_later():
    order = Order(order_id=1, quantity=5)
    order.assign()
    order.complete()
    with pytest.raises(ValueError, match="COMPLETE to FAILED"):
        order.fail("too late")
    assert order.status is OrderStatus.COMPLETE
    assert order.failure_reason is None
