"""Tests for the mock MES database."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from fleet_sim.database import Database
from fleet_sim.handoff import Delivered
from fleet_sim.orders import OrderStatus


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
    database.save_docking(1)
    assert database.get_orders()[0]["delivered"] == "unknown"


def test_docking_cannot_be_saved_for_an_unassigned_order(database):
    database.add_order(1, quantity=5, station="A")
    with pytest.raises(ValueError, match="not ASSIGNED"):
        database.save_docking(1)


def test_results_are_still_there_after_reopening(database):
    database.add_order(1, quantity=5, station="B")
    order, station = database.take_next_order("robot-2")
    database.save_docking(1)
    order.delivered = Delivered.YES
    order.complete()
    database.save_result(order, [("DRIVING", 0.5), ("WAIT_TURN", 0.0)])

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
    order.fail("test failure")
    with pytest.raises(sqlite3.IntegrityError):
        database.save_result(order, [("DRIVING", 0.5), ("DANCING", 1.0)])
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
                "INSERT INTO stage_log (order_id, position, stage, seconds)"
                " VALUES (?, ?, ?, ?)",
                (999, 1, "DRIVING", 0.5),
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
