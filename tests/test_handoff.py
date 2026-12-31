"""Tests for the handoff record. No network is needed here."""

import pytest

from fleet_sim.handoff import (
    Delivered,
    Handoff,
    Stage,
    StationMemory,
    TimeLimits,
)


def handoff_at(*stages):
    """Make a handoff for order 1, 5 parts, and move it through stages."""
    handoff = Handoff(order_id=1, quantity=5)
    for stage in stages:
        handoff.move_to(stage)
    return handoff


TO_READY = (Stage.WAIT_TURN, Stage.WAIT_READY)
TO_DOCKED = (*TO_READY, Stage.DOCKED)
TO_TRANSFER = (*TO_DOCKED, Stage.TRANSFER)


def test_good_handoff_visits_every_stage_in_order():
    handoff = handoff_at(*TO_TRANSFER)
    handoff.record_results(order_id=1, quantity=5)
    handoff.move_to(Stage.UNDOCKING)
    handoff.finish()
    assert [stage for stage, _ in handoff.history] == [
        Stage.DRIVING,
        Stage.WAIT_TURN,
        Stage.WAIT_READY,
        Stage.DOCKED,
        Stage.TRANSFER,
        Stage.UNDOCKING,
        Stage.FINISHED,
    ]
    times = [when for _, when in handoff.history]
    assert times == sorted(times)
    assert handoff.delivered is Delivered.YES
    assert handoff.failure_reason is None


@pytest.mark.parametrize(
    "stages, not_allowed",
    [
        ((), Stage.WAIT_READY),
        ((Stage.WAIT_TURN,), Stage.DOCKED),
        (TO_READY, Stage.TRANSFER),
        (TO_DOCKED, Stage.FAILED),
        (TO_TRANSFER, Stage.FAILED),
        (TO_TRANSFER, Stage.FINISHED),
    ],
)
def test_stages_cannot_be_skipped(stages, not_allowed):
    handoff = handoff_at(*stages)
    before = handoff.stage
    with pytest.raises(ValueError, match="cannot go from"):
        handoff.move_to(not_allowed)
    assert handoff.stage is before


def test_delivered_is_no_until_docking_is_attempted():
    handoff = handoff_at(*TO_READY)
    assert handoff.delivered is Delivered.NO
    handoff.move_to(Stage.DOCKED)
    assert handoff.delivered is Delivered.UNKNOWN


@pytest.mark.parametrize(
    "order_id, quantity, reason",
    [
        (1, 4, "TRANSFER: wrong count: expected 5, station reported 4"),
        (2, 5, "TRANSFER: wrong order ID: expected 1, station reported 2"),
    ],
)
def test_wrong_results_are_saved_and_unknown(order_id, quantity, reason):
    handoff = handoff_at(*TO_TRANSFER)
    handoff.record_results(order_id, quantity)
    assert handoff.delivered is Delivered.UNKNOWN
    assert (handoff.order_id, handoff.quantity) == (1, 5)
    assert handoff.reported_order_id == order_id
    assert handoff.reported_quantity == quantity
    assert handoff.failure_reason == reason


def test_first_failure_reason_is_kept():
    handoff = handoff_at(*TO_TRANSFER)
    handoff.record_failure("first problem")
    handoff.move_to(Stage.UNDOCKING)
    handoff.record_failure("second problem")
    handoff.finish()
    assert handoff.stage is Stage.FAILED
    assert handoff.failure_reason == "TRANSFER: first problem"


def test_undocking_failure_does_not_undo_a_delivery():
    handoff = handoff_at(*TO_TRANSFER)
    handoff.record_results(order_id=1, quantity=5)
    handoff.move_to(Stage.UNDOCKING)
    handoff.record_failure("station did not reset")
    handoff.finish()
    assert handoff.stage is Stage.FAILED
    assert handoff.delivered is Delivered.YES


def test_default_limits_match_the_design():
    limits = TimeLimits()
    assert limits.for_stage(Stage.WAIT_READY) == 5
    assert limits.for_stage(Stage.DOCKED) == 1
    assert limits.for_stage(Stage.TRANSFER) == 5
    assert limits.for_stage(Stage.UNDOCKING) == 1


@pytest.mark.parametrize("request_limit", [0, 1.0, 2.0])
def test_request_limit_must_be_below_every_stage_limit(request_limit):
    with pytest.raises(ValueError, match="request limit"):
        TimeLimits(request=request_limit)


BEFORE = StationMemory(
    boot_id=77, completed_count=65535, last_order_id=1, last_quantity=5
)


@pytest.mark.parametrize(
    "after, delivered",
    [
        # Nothing new was completed. The last order only looks like ours.
        (BEFORE, Delivered.NO),
        # Exactly one more, and it is ours. The count wraps round to 0.
        (StationMemory(77, 0, 1, 5), Delivered.YES),
        (StationMemory(77, 0, 1, 4), Delivered.UNKNOWN),  # wrong count
        (StationMemory(77, 0, 2, 5), Delivered.UNKNOWN),  # wrong order
        (StationMemory(77, 1, 1, 5), Delivered.UNKNOWN),  # two more
        (StationMemory(78, 0, 0, 0), Delivered.UNKNOWN),  # restarted
    ],
)
def test_station_memory_settles_an_unknown_delivery(after, delivered):
    handoff = handoff_at(*TO_READY)
    handoff.memory_before = BEFORE
    handoff.move_to(Stage.DOCKED)
    handoff.record_failure("connection lost")
    handoff.move_to(Stage.UNDOCKING)
    handoff.record_memory(after)
    assert handoff.delivered is delivered


def test_station_memory_never_overrules_wrong_results():
    handoff = handoff_at(*TO_READY)
    handoff.memory_before = BEFORE
    handoff.move_to(Stage.DOCKED)
    handoff.move_to(Stage.TRANSFER)
    handoff.record_results(order_id=1, quantity=4)
    handoff.move_to(Stage.UNDOCKING)
    handoff.record_memory(StationMemory(77, 0, 1, 5))
    assert handoff.delivered is Delivered.UNKNOWN
