"""Tests for the benchmark. Wrong numbers are worse than no numbers."""

import pytest

from benchmark.predict import limit_seconds, predict, with_waiting
from benchmark.settings import (
    ORDER_COUNT,
    ORDER_SEEDS,
    ROBOT_COUNTS,
    make_orders,
)


@pytest.mark.parametrize("seed", ORDER_SEEDS)
def test_orders_are_the_same_every_time_and_balanced(seed):
    orders = make_orders(seed)
    assert orders == make_orders(seed)
    stations = [station for _, _, station in orders]
    assert stations.count("A") == stations.count("B") == ORDER_COUNT / 2
    assert len({order_id for order_id, _, _ in orders}) == ORDER_COUNT >= 100


def test_every_seed_gives_different_orders():
    lists = [str(make_orders(seed)) for seed in ORDER_SEEDS]
    assert len(set(lists)) == len(ORDER_SEEDS)


def test_limits_calculated_by_hand():
    # 1 robot: 120 orders of 0.5 s + 0.5 s each.
    assert limit_seconds(1)[0] == 120
    assert limit_seconds(4)[0] == 30
    # Each station: 0.5 s until the first robot arrives, then 60 x 0.5 s.
    assert limit_seconds(1)[1] == limit_seconds(5)[1] == 30.5


@pytest.mark.parametrize("seed", ORDER_SEEDS)
@pytest.mark.parametrize("robots", ROBOT_COUNTS)
def test_waiting_is_never_faster_than_the_limit(robots, seed):
    seconds, _ = with_waiting(robots, seed)
    assert seconds >= max(limit_seconds(robots)) - 1e-9


def test_one_robot_never_waits():
    assert with_waiting(1, ORDER_SEEDS[0]) == (120, 0)


def test_best_possible_stops_improving_at_four_robots():
    limits = [row["limit"] for row in predict()]
    assert limits[0] < limits[1] < limits[2] < limits[3] == limits[4]
