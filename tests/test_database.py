"""Tests for the mock MES database."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from fleet_sim.database import Database
from fleet_sim.handoff import Delivered, StationMemory
from fleet_sim.orders import OrderStatus


MEMORY = StationMemory(77, 3, 9, 5)


@pytest.fixture
def database(tmp_path):
    return Database(str(tmp_path / "test.db"))


def run_sql(database, query):
    """Skip the Python checks and talk to the database directly."""
    with closing(sqlite3.connect(database.path)) as connection:
        with connection:
            connection.execute(query)


def test_oldest_order_is_taken_first(database):
    # The order IDs are mixed up on purpose. Only the queue position counts.
    for order_id in (30, 10, 20):
        database.add_order(order_id, quantity=5, station="A")
    taken = [database.take_next_order("robot-1") for _ in range(3)]
    assert [order.order_id for order, _ in taken] == [30, 10, 20]
    assert all(order.status is OrderStatus.ASSIGNED for order, _ in taken)
    assert database.take_next_order("robot-1") is None


def test_many_robots_never_take_the_same_order(database):
    count = 200
    for order_id in range(1, count + 1):
        database.add_order(order_id, quantity=5, station="A")
    robots = 5
    start_together = threading.Barrier(robots)

    def take_all(number):
        taken = []
        start_together.wait()
        while (job := database.take_next_order(f"robot-{number}")):
            taken.append(job[0].order_id)
        return taken

    with ThreadPoolExecutor(robots) as pool:
        results = list(pool.map(take_all, range(robots)))
    all_taken = [order_id for taken in results for order_id in taken]
    assert sorted(all_taken) == list(range(1, count + 1))


def test_finding_and_assigning_share_one_transaction(database, monkeypatch):
    """The race above needs bad luck to go wrong. This check does not."""
    database.add_order(1, quantity=5, station="A")
    statements = []
    real_connect = Database._connect

    def connect(self):
        connection = real_connect(self)
        connection.set_trace_callback(
            lambda sql: statements.append(sql.split()[0])
        )
        return connection

    monkeypatch.setattr(Database, "_connect", connect)
    database.take_next_order("robot-1")
    assert statements == ["BEGIN", "SELECT", "UPDATE", "COMMIT"]


def test_docking_is_saved_as_unknown(database):
    database.add_order(1, quantity=5, station="A")
    database.take_next_order("robot-1")
    assert database.get_orders()[0]["delivered"] == "no"
    database.save_docking(1, MEMORY)
    assert database.get_orders()[0]["delivered"] == "unknown"


def test_docking_cannot_be_saved_for_an_unassigned_order(database):
    database.add_order(1, quantity=5, station="A")
    with pytest.raises(ValueError, match="not ASSIGNED"):
        database.save_docking(1, MEMORY)


def test_results_are_still_there_after_reopening(database):
    database.add_order(1, quantity=5, station="B")
    order, station = database.take_next_order("robot-2")
    database.save_docking(1, MEMORY)
    order.end_attempt(Delivered.YES, None)
    database.save_result(
        order, None, [("DRIVING", 0.5), ("WAIT_TURN", 0.0)]
    )

    reopened = Database(database.path)
    row = reopened.get_orders()[0]
    assert station == row["station"] == "B"
    assert row["robot"] == "robot-2"
    assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
    assert row["failure_reason"] is None
    assert reopened.get_stages(1) == [
        {"stage": "DRIVING", "seconds": 0.5},
        {"stage": "WAIT_TURN", "seconds": 0.0},
    ]
    for column in ("created_at", "assigned_at", "finished_at"):
        when = datetime.fromisoformat(row[column])
        assert when.utcoffset() == timedelta(0)


def test_result_is_saved_completely_or_not_at_all(database):
    database.add_order(1, quantity=5, station="A")
    order, _ = database.take_next_order("robot-1")
    order.end_attempt(Delivered.UNKNOWN, "test failure")
    with pytest.raises(sqlite3.IntegrityError):
        database.save_result(
            order, "test failure", [("DRIVING", 0.5), ("DANCING", 1.0)]
        )
    assert database.get_attempts(1) == []
    assert database.get_orders()[0]["status"] == "ASSIGNED"
    assert database.get_stages(1) == []


@pytest.mark.parametrize(
    "order_id, quantity, station",
    [(0, 5, "A"), (65536, 5, "A"), (1, 0, "A"), (1, 65536, "A"), (1, 5, "")],
)
def test_database_rejects_bad_orders(database, order_id, quantity, station):
    with pytest.raises(sqlite3.IntegrityError):
        database.add_order(order_id, quantity, station)
    assert database.get_orders() == []


def test_database_rejects_a_repeated_order_id(database):
    database.add_order(1, quantity=5, station="A")
    with pytest.raises(sqlite3.IntegrityError):
        database.add_order(1, quantity=9, station="B")


# Each change breaks exactly one rule, so each rule is tested on its own.
@pytest.mark.parametrize(
    "change",
    [
        "status = 'LOST', robot = 'r'",
        "status = 'ASSIGNED', robot = 'r', delivered = 'maybe'",
        "status = 'ASSIGNED'",  # no robot
        "delivered = 'unknown'",  # still NEW
        "status = 'COMPLETE', robot = 'r', finished_at = 't'",  # delivered no
        "status = 'FAILED', robot = 'r', finished_at = 't'",  # no reason
        "failure_reason = 'x'",  # has a reason, but did not fail
        "attempts_left = 0",  # still NEW
        "status = 'HELD', robot = 'r', failure_reason = 'x'",
        "status = 'HELD', robot = 'r', delivered = 'unknown'",
        "status = 'FAILED', robot = 'r', finished_at = 't',"
        " failure_reason = 'x', delivered = 'unknown'",
        "status = 'COMPLETE', robot = 'r', delivered = 'yes'",  # no time
        "finished_at = 't'",  # has a time, but did not finish
    ],
)
def test_database_rules_reject_impossible_states(database, change):
    database.add_order(1, quantity=5, station="A")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        run_sql(database, f"UPDATE orders SET {change}")


def test_stage_for_a_missing_order_is_refused(database):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        with database._transaction() as connection:
            connection.execute(
                "INSERT INTO stage_log"
                " (order_id, attempt_no, position, stage, seconds)"
                " VALUES (?, ?, ?, ?, ?)",
                (999, 1, 1, "DRIVING", 0.5),
            )


def test_every_connection_is_closed(database, monkeypatch):
    opened = []
    real_connect = Database._connect

    def connect(self):
        opened.append(real_connect(self))
        return opened[-1]

    monkeypatch.setattr(Database, "_connect", connect)
    database.add_order(1, quantity=5, station="A")
    database.get_orders()
    with pytest.raises(sqlite3.IntegrityError):
        database.add_order(1, quantity=5, station="A")
    assert len(opened) == 3
    for connection in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")


def test_text_is_stored_as_text_and_never_run_as_sql(database):
    nasty = "A'); DROP TABLE orders; --"
    database.add_order(1, quantity=5, station=nasty)
    assert database.get_orders()[0]["station"] == nasty


def test_busy_database_gives_up_after_the_timeout(database):
    impatient = Database(database.path, busy_timeout=0.1)
    with closing(sqlite3.connect(database.path)) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            impatient.add_order(1, quantity=5, station="A")
    impatient.add_order(1, quantity=5, station="A")


def fail_attempt(database, robot, delivered, problem):
    """Take the next order and end the attempt with a problem."""
    order, _ = database.take_next_order(robot)
    database.save_docking(order.order_id, MEMORY)
    order.end_attempt(delivered, problem)
    database.save_result(order, problem, [("DRIVING", 0.1)])
    return order.order_id


def test_retried_order_goes_to_the_back_of_the_queue(database):
    for order_id in (1, 2):
        database.add_order(order_id, quantity=5, station="A")
    taken = [
        fail_attempt(database, f"robot-{n}", Delivered.NO, f"problem {n}")
        for n in range(1, 7)
    ]
    assert taken == [1, 2, 1, 2, 1, 2]
    assert database.take_next_order("robot-1") is None
    first = {row["order_id"]: row for row in database.get_orders()}[1]
    assert (first["status"], first["delivered"]) == ("FAILED", "no")
    assert first["failure_reason"] == "problem 5"
    assert first["attempts_left"] == 0
    attempts = database.get_attempts(1)
    assert [
        (attempt["attempt_no"], attempt["robot"], attempt["problem"])
        for attempt in attempts
    ] == [
        (1, "robot-1", "problem 1"),
        (2, "robot-3", "problem 3"),
        (3, "robot-5", "problem 5"),
    ]


def test_order_waiting_for_a_retry_looks_new(database):
    database.add_order(1, quantity=5, station="A")
    fail_attempt(database, "robot-1", Delivered.NO, "a problem")
    row = database.get_orders()[0]
    assert (row["status"], row["delivered"]) == ("NEW", "no")
    assert row["attempts_left"] == 2
    assert row["robot"] is row["assigned_at"] is row["finished_at"] is None


def test_held_order_is_never_given_to_a_robot(database):
    database.add_order(1, quantity=5, station="A")
    fail_attempt(database, "robot-1", Delivered.UNKNOWN, "a problem")
    row = database.get_orders()[0]
    assert (row["status"], row["delivered"]) == ("HELD", "unknown")
    assert row["finished_at"] is None
    assert database.take_next_order("robot-1") is None


@pytest.mark.parametrize(
    "answer, status, delivered, action",
    [
        (True, "COMPLETE", "yes", "DELIVERED"),
        (False, "NEW", "no", "NOT_DELIVERED"),
    ],
)
def test_operator_answers_a_held_order(
    database, answer, status, delivered, action
):
    database.add_order(1, quantity=5, station="A")
    fail_attempt(database, "robot-1", Delivered.UNKNOWN, "a problem")
    database.answer_held(1, delivered=answer)
    row = database.get_orders()[0]
    assert (row["status"], row["delivered"]) == (status, delivered)
    assert row["failure_reason"] is None
    (saved,) = database.get_operator_actions()
    assert (saved["action"], saved["order_id"]) == (action, 1)
    assert saved["station"] == "A"
    if not answer:
        order, _ = database.take_next_order("robot-2")
        assert order.attempts_left == 3


def test_operator_can_only_answer_a_held_order(database):
    database.add_order(1, quantity=5, station="A")
    with pytest.raises(ValueError, match="not HELD"):
        database.answer_held(1, delivered=True)
    with pytest.raises(ValueError, match="not HELD"):
        database.answer_held(999, delivered=False)
    assert database.get_operator_actions() == []


def test_station_reset_is_saved(database):
    database.save_station_reset("B")
    (saved,) = database.get_operator_actions()
    assert (saved["action"], saved["station"]) == ("RESET_STATION", "B")
    assert saved["order_id"] is None
