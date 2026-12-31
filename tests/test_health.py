"""Tests for pausing a station that keeps failing. No waiting needed."""

from fleet_sim.health import Health, StationHealth


def paused_station(now=100.0):
    health = StationHealth(pause=10.0)
    for _ in range(3):
        health.record_failure(now)
    return health


def test_station_is_paused_after_three_failures_in_a_row():
    health = StationHealth(pause=10.0)
    health.record_failure(1.0)
    health.record_failure(2.0)
    assert health.takes_orders
    health.record_failure(3.0)
    assert health.state is Health.PAUSED
    assert not health.takes_orders


def test_a_success_starts_the_count_again():
    health = StationHealth(pause=10.0)
    for _ in range(5):
        health.record_failure(1.0)
        health.record_failure(2.0)
        health.record_success()
    assert health.state is Health.OK


def test_station_is_checked_again_after_the_pause():
    health = paused_station(now=100.0)
    assert not health.check_is_due(109.9)
    assert health.check_is_due(110.0)


def test_only_one_order_is_risked_after_a_good_check():
    health = paused_station()
    health.record_check(ready=True, now=110.0)
    assert health.takes_orders
    health.order_taken()
    assert not health.takes_orders
    health.record_success()
    assert health.state is Health.OK
    assert health.takes_orders


def test_failed_test_order_pauses_the_station_again():
    health = paused_station()
    health.record_check(ready=True, now=110.0)
    health.order_taken()
    health.record_failure(115.0)
    assert health.state is Health.PAUSED
    assert not health.check_is_due(124.9)
    assert health.check_is_due(125.0)


def test_station_is_given_up_after_three_failed_checks():
    health = paused_station()
    health.record_check(ready=False, now=110.0)
    health.record_check(ready=False, now=120.0)
    assert health.state is Health.PAUSED
    health.record_check(ready=False, now=130.0)
    assert health.state is Health.GIVEN_UP
    assert not health.takes_orders
    assert not health.check_is_due(1000.0)
