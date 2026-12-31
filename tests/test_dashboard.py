"""Tests for the read-only dashboard, over real HTTP."""

import http.client
import json
import sqlite3
import threading
from contextlib import closing, contextmanager

import pytest

from fleet_sim.dashboard import WEB, make_server, open_read_only
from fleet_sim.database import Database
from fleet_sim.handoff import Delivered


@pytest.fixture
def database(tmp_path):
    return Database(str(tmp_path / "test with space.db"))


@contextmanager
def dashboard(path):
    server = make_server(path, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def ask(port, path, method="GET"):
    with closing(http.client.HTTPConnection("127.0.0.1", port, 5)) as client:
        client.request(method, path)
        reply = client.getresponse()
        return reply, reply.read()


def end_order(database, order_id, station, delivered, problem):
    database.add_order(order_id, 5, station)
    order, _ = database.take_next_order("robot-1")
    order.end_attempt(delivered, problem)
    database.save_result(order, problem, [])


def test_status_shows_what_is_in_the_database(database):
    end_order(database, 1, "A", Delivered.YES, None)
    end_order(database, 2, "B", Delivered.UNKNOWN, "TRANSFER: a problem")
    end_order(database, 3, "B", Delivered.UNKNOWN, "TRANSFER: another")
    database.answer_held(3, delivered=True)
    database.add_order(4, 7, "A")
    with dashboard(database.path) as port:
        reply, body = ask(port, "/api/status")
    status = json.loads(body)
    assert reply.status == 200
    assert status["counts"] == {"NEW": 1, "COMPLETE": 2, "HELD": 1}
    assert status["stations"] == [
        {"station": "A", "waiting": 1, "running": 0, "held": 0,
         "complete": 1, "failed": 0},
        {"station": "B", "waiting": 0, "running": 0, "held": 1,
         "complete": 1, "failed": 0},
    ]
    assert [row["order_id"] for row in status["held"]] == [2]
    assert {row["order_id"] for row in status["orders"]} == {1, 2, 3, 4}
    assert {row["problem"] for row in status["problems"]} == {
        "TRANSFER: a problem", "TRANSFER: another"
    }
    assert status["operator_actions"] == 1


def test_database_is_opened_read_only(database):
    with closing(open_read_only(database.path)) as connection:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM orders")


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_only_reading_is_possible(database, method):
    with dashboard(database.path) as port:
        reply, _ = ask(port, "/api/status", method)
    assert reply.status == 501


@pytest.mark.parametrize(
    "path", ["/other", "/../dashboard.py", "/web/app.js", "//etc/passwd"]
)
def test_other_files_cannot_be_requested(database, path):
    with dashboard(database.path) as port:
        reply, _ = ask(port, path)
    assert reply.status == 404


@pytest.mark.parametrize(
    "path, kind",
    [("/", "text/html"), ("/app.js", "text/javascript"),
     ("/style.css", "text/css"), ("/api/status", "application/json")],
)
def test_every_reply_is_protected(database, path, kind):
    with dashboard(database.path) as port:
        reply, body = ask(port, path)
    assert reply.status == 200 and body
    assert reply.headers["Content-Type"].startswith(kind)
    assert "default-src 'none'" in reply.headers["Content-Security-Policy"]
    assert reply.headers["X-Content-Type-Options"] == "nosniff"


def test_page_never_builds_html_from_text():
    """textContent shows text. innerHTML and friends would run it."""
    script = (WEB / "app.js").read_text()
    for dangerous in ("innerHTML", "outerHTML", "insertAdjacentHTML",
                      "document.write", "eval("):
        assert dangerous not in script
    page = (WEB / "index.html").read_text()
    assert "Simulated" in page
    assert "onclick" not in page and "<form" not in page


def test_missing_database_is_an_error_and_is_not_created(tmp_path):
    missing = tmp_path / "missing.db"
    with dashboard(str(missing)) as port:
        reply, body = ask(port, "/api/status")
        assert ask(port, "/")[0].status == 200  # the page still loads
    assert reply.status == 503
    assert "error" in json.loads(body)
    assert not missing.exists()


def test_reading_does_not_block_the_fleet(database):
    """The fleet must be able to save while the dashboard is asked."""
    with dashboard(database.path) as port:
        stop = threading.Event()

        def keep_asking():
            while not stop.is_set():
                ask(port, "/api/status")

        readers = [threading.Thread(target=keep_asking) for _ in range(3)]
        for reader in readers:
            reader.start()
        try:
            for order_id in range(1, 51):
                database.add_order(order_id, 5, "A")
        finally:
            stop.set()
            for reader in readers:
                reader.join()
    assert len(database.get_orders()) == 50
