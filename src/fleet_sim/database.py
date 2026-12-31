"""The mock MES: a SQLite database of orders and their results."""

import fcntl
import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing, contextmanager
from dataclasses import astuple
from datetime import UTC, datetime

from fleet_sim.handoff import Delivered, StationMemory
from fleet_sim.orders import MAX_ATTEMPTS, Order, OrderStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    queue_no       INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id       INTEGER NOT NULL UNIQUE
                   CHECK (order_id BETWEEN 1 AND 65535),
    quantity       INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 65535),
    station        TEXT NOT NULL CHECK (station <> ''),
    status         TEXT NOT NULL DEFAULT 'NEW'
                   CHECK (status IN ('NEW', 'ASSIGNED', 'HELD',
                                     'COMPLETE', 'FAILED')),
    delivered      TEXT NOT NULL DEFAULT 'no'
                   CHECK (delivered IN ('no', 'unknown', 'yes')),
    attempts_left  INTEGER NOT NULL DEFAULT 3
                   CHECK (attempts_left BETWEEN 0 AND 3),
    robot          TEXT,
    failure_reason TEXT,
    created_at     TEXT NOT NULL,
    assigned_at    TEXT,
    finished_at    TEXT,
    -- The station's memory, read just before docking.
    memory_boot_id       INTEGER,
    memory_count         INTEGER,
    memory_last_order_id INTEGER,
    memory_last_quantity INTEGER,
    CHECK (status = 'NEW' OR robot IS NOT NULL),
    CHECK (status <> 'NEW' OR (delivered = 'no' AND attempts_left > 0)),
    CHECK (status <> 'HELD' OR delivered = 'unknown'),
    CHECK (status <> 'COMPLETE' OR delivered = 'yes'),
    CHECK (status <> 'FAILED' OR delivered = 'no'),
    CHECK ((status IN ('HELD', 'FAILED')) = (failure_reason IS NOT NULL)),
    CHECK ((status IN ('COMPLETE', 'FAILED')) = (finished_at IS NOT NULL))
) STRICT;

CREATE TABLE IF NOT EXISTS attempts (
    order_id   INTEGER NOT NULL REFERENCES orders (order_id),
    attempt_no INTEGER NOT NULL CHECK (attempt_no >= 1),
    robot      TEXT NOT NULL,
    delivered  TEXT NOT NULL CHECK (delivered IN ('no', 'unknown', 'yes')),
    problem    TEXT,
    started_at TEXT NOT NULL,
    ended_at   TEXT NOT NULL,
    PRIMARY KEY (order_id, attempt_no)
) STRICT;

CREATE TABLE IF NOT EXISTS stage_log (
    order_id   INTEGER NOT NULL,
    attempt_no INTEGER NOT NULL,
    position   INTEGER NOT NULL CHECK (position >= 1),
    stage      TEXT NOT NULL
               CHECK (stage IN ('DRIVING', 'WAIT_TURN', 'WAIT_READY',
                                'DOCKED', 'TRANSFER', 'UNDOCKING')),
    seconds    REAL NOT NULL CHECK (seconds >= 0),
    PRIMARY KEY (order_id, attempt_no, position),
    FOREIGN KEY (order_id, attempt_no)
        REFERENCES attempts (order_id, attempt_no)
) STRICT;

CREATE TABLE IF NOT EXISTS operator_actions (
    action_no INTEGER PRIMARY KEY AUTOINCREMENT,
    action    TEXT NOT NULL
              CHECK (action IN ('DELIVERED', 'NOT_DELIVERED',
                                'RESET_STATION')),
    station   TEXT NOT NULL,
    order_id  INTEGER REFERENCES orders (order_id),
    done_at   TEXT NOT NULL,
    CHECK ((action = 'RESET_STATION') = (order_id IS NULL))
) STRICT;
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Database:
    """Every method opens its own connection and closes it again.

    So threads never share a connection, and no transaction can stay open
    while a robot is driving or waiting.
    """

    def __init__(self, path: str, busy_timeout: float = 2.0) -> None:
        self.path = path
        self.busy_timeout = busy_timeout  # seconds to wait if it is locked
        with closing(self._connect()) as connection:
            connection.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path,
            timeout=self.busy_timeout,
            isolation_level=None,  # we write BEGIN and COMMIT ourselves
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _transaction(self):
        """Save all the changes inside the block, or none of them."""
        with closing(self._connect()) as connection:
            # IMMEDIATE takes the write lock now, before we read anything.
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            connection.execute("COMMIT")

    @contextmanager
    def only_program(self):
        """Refuse to run if another program is using this database.

        Linux frees the lock by itself if the program is killed.
        """
        with open(f"{self.path}-lock", "w") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(
                    "another fleet program is already using "
                    f"{self.path}"
                ) from None
            yield

    def add_order(self, order_id: int, quantity: int, station: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO orders"
                " (order_id, quantity, station, attempts_left, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (order_id, quantity, station, MAX_ATTEMPTS, utc_now()),
            )

    def take_next_order(
        self, robot: str, skip_stations: Sequence[str] = ()
    ) -> tuple[Order, str] | None:
        """Assign the oldest NEW order to a robot.

        Return the order and its station, or None if nothing is waiting.
        Finding and assigning happen in one transaction, so two robots can
        never take the same order.
        """
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT order_id, quantity, station, attempts_left"
                " FROM orders"
                " WHERE status = 'NEW' AND station NOT IN"
                " (SELECT value FROM json_each(?))"
                " ORDER BY queue_no LIMIT 1",
                (json.dumps(list(skip_stations)),),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE orders"
                " SET status = 'ASSIGNED', robot = ?, assigned_at = ?"
                " WHERE order_id = ?",
                (robot, utc_now(), row["order_id"]),
            )
        order = Order(
            row["order_id"],
            row["quantity"],
            attempts_left=row["attempts_left"],
        )
        order.assign()
        return order, row["station"]

    def count_waiting(self, skip_stations: Sequence[str] = ()) -> int:
        """Count the NEW orders for all but the skipped stations."""
        rows = self._read(
            "SELECT COUNT(*) AS waiting FROM orders"
            " WHERE status = 'NEW' AND station NOT IN"
            " (SELECT value FROM json_each(?))",
            (json.dumps(list(skip_stations)),),
        )
        return rows[0]["waiting"]

    def save_docking(self, order_id: int, memory: StationMemory) -> None:
        """Save delivered = 'unknown' and the station's memory.

        Call this just before docking.
        """
        with self._transaction() as connection:
            cursor = connection.execute(
                "UPDATE orders SET delivered = 'unknown',"
                " memory_boot_id = ?, memory_count = ?,"
                " memory_last_order_id = ?, memory_last_quantity = ?"
                " WHERE order_id = ? AND status = 'ASSIGNED'",
                (*astuple(memory), order_id),
            )
            _expect_one_row(cursor.rowcount, order_id, "ASSIGNED")

    def save_result(
        self,
        order: Order,
        problem: str | None,
        durations: list[tuple[str, float]],
    ) -> None:
        """Save one attempt, its stage times, and the order's new status.

        An order that will be tried again goes to the back of the queue.
        """
        now = utc_now()
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT robot, assigned_at,"
                " (SELECT COUNT(*) FROM attempts"
                "  WHERE attempts.order_id = orders.order_id) AS attempts,"
                " (SELECT MAX(queue_no) FROM orders) AS last_queue_no"
                " FROM orders WHERE order_id = ? AND status = 'ASSIGNED'",
                (order.order_id,),
            ).fetchone()
            _expect_one_row(int(row is not None), order.order_id, "ASSIGNED")
            attempt_no = row["attempts"] + 1
            connection.execute(
                "INSERT INTO attempts (order_id, attempt_no, robot,"
                " delivered, problem, started_at, ended_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    order.order_id,
                    attempt_no,
                    row["robot"],
                    order.delivered.value,
                    problem,
                    row["assigned_at"],
                    now,
                ),
            )
            connection.executemany(
                "INSERT INTO stage_log"
                " (order_id, attempt_no, position, stage, seconds)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (order.order_id, attempt_no, position, stage, seconds)
                    for position, (stage, seconds) in enumerate(durations, 1)
                ],
            )
            finished = order.status in (
                OrderStatus.COMPLETE, OrderStatus.FAILED
            )
            connection.execute(
                "UPDATE orders SET status = ?, delivered = ?,"
                " failure_reason = ?, attempts_left = ?, finished_at = ?"
                " WHERE order_id = ?",
                (
                    order.status.value,
                    order.delivered.value,
                    order.failure_reason,
                    order.attempts_left,
                    now if finished else None,
                    order.order_id,
                ),
            )
            if order.status is OrderStatus.NEW:
                connection.execute(
                    "UPDATE orders SET queue_no = ?, robot = NULL,"
                    " assigned_at = NULL WHERE order_id = ?",
                    (row["last_queue_no"] + 1, order.order_id),
                )

    def answer_held(self, order_id: int, delivered: bool) -> None:
        """The operator looked, and says if the parts are there or not.

        Not delivered: the order goes back in the queue with new attempts.
        """
        now = utc_now()
        with self._transaction() as connection:
            if delivered:
                cursor = connection.execute(
                    "UPDATE orders SET status = 'COMPLETE',"
                    " delivered = 'yes', failure_reason = NULL,"
                    " finished_at = ?"
                    " WHERE order_id = ? AND status = 'HELD'",
                    (now, order_id),
                )
            else:
                cursor = connection.execute(
                    "UPDATE orders SET status = 'NEW', delivered = 'no',"
                    " failure_reason = NULL, robot = NULL,"
                    " assigned_at = NULL, attempts_left = ?,"
                    " queue_no = (SELECT MAX(queue_no) + 1 FROM orders)"
                    " WHERE order_id = ? AND status = 'HELD'",
                    (MAX_ATTEMPTS, order_id),
                )
            _expect_one_row(cursor.rowcount, order_id, "HELD")
            connection.execute(
                "INSERT INTO operator_actions"
                " (action, station, order_id, done_at)"
                " SELECT ?, station, order_id, ? FROM orders"
                " WHERE order_id = ?",
                ("DELIVERED" if delivered else "NOT_DELIVERED", now, order_id),
            )

    def save_station_reset(self, station: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO operator_actions (action, station, done_at)"
                " VALUES ('RESET_STATION', ?, ?)",
                (station, utc_now()),
            )

    def get_unfinished(
        self,
    ) -> list[tuple[Order, str, StationMemory | None]]:
        """Return each ASSIGNED order, its station, and the station's
        memory from before docking (None if it never docked).
        """
        unfinished = []
        for row in self.get_orders():
            if row["status"] != OrderStatus.ASSIGNED.value:
                continue
            order = Order(
                row["order_id"],
                row["quantity"],
                status=OrderStatus.ASSIGNED,
                delivered=Delivered(row["delivered"]),
                attempts_left=row["attempts_left"],
            )
            memory = None
            if order.delivered is Delivered.UNKNOWN:
                memory = StationMemory(
                    row["memory_boot_id"],
                    row["memory_count"],
                    row["memory_last_order_id"],
                    row["memory_last_quantity"],
                )
            unfinished.append((order, row["station"], memory))
        return unfinished

    def get_orders(self) -> list[dict]:
        """Return every order, in queue order."""
        return self._read("SELECT * FROM orders ORDER BY queue_no")

    def get_attempts(self, order_id: int) -> list[dict]:
        return self._read(
            "SELECT * FROM attempts WHERE order_id = ? ORDER BY attempt_no",
            (order_id,),
        )

    def get_stages(self, order_id: int) -> list[dict]:
        """Return the stages of an order's last attempt, in order."""
        return self._read(
            "SELECT stage, seconds FROM stage_log"
            " WHERE order_id = ? AND attempt_no ="
            " (SELECT MAX(attempt_no) FROM attempts WHERE order_id = ?)"
            " ORDER BY position",
            (order_id, order_id),
        )

    def get_operator_actions(self) -> list[dict]:
        return self._read("SELECT * FROM operator_actions ORDER BY action_no")

    def _read(self, query: str, values: tuple = ()) -> list[dict]:
        with closing(self._connect()) as connection:
            return [dict(row) for row in connection.execute(query, values)]


def _expect_one_row(count: int, order_id: int, status: str) -> None:
    if count != 1:
        raise ValueError(f"order {order_id} is not {status}")
