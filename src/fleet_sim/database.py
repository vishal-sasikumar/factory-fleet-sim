"""The mock MES: a SQLite database of orders and their results."""

import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime

from fleet_sim.orders import Order

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    queue_no       INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id       INTEGER NOT NULL UNIQUE
                   CHECK (order_id BETWEEN 1 AND 65535),
    quantity       INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 65535),
    station        TEXT NOT NULL CHECK (station <> ''),
    status         TEXT NOT NULL DEFAULT 'NEW'
                   CHECK (status IN ('NEW', 'ASSIGNED', 'COMPLETE', 'FAILED')),
    delivered      TEXT NOT NULL DEFAULT 'no'
                   CHECK (delivered IN ('no', 'unknown', 'yes')),
    robot          TEXT,
    failure_reason TEXT,
    created_at     TEXT NOT NULL,
    assigned_at    TEXT,
    finished_at    TEXT,
    CHECK (status = 'NEW' OR robot IS NOT NULL),
    CHECK (status <> 'NEW' OR delivered = 'no'),
    CHECK (status <> 'COMPLETE' OR delivered = 'yes'),
    CHECK ((status = 'FAILED') = (failure_reason IS NOT NULL)),
    CHECK ((status IN ('COMPLETE', 'FAILED')) = (finished_at IS NOT NULL))
) STRICT;

CREATE TABLE IF NOT EXISTS stage_log (
    order_id INTEGER NOT NULL REFERENCES orders (order_id),
    position INTEGER NOT NULL CHECK (position >= 1),
    stage    TEXT NOT NULL
             CHECK (stage IN ('DRIVING', 'WAIT_TURN', 'WAIT_READY',
                              'DOCKED', 'TRANSFER', 'UNDOCKING')),
    seconds  REAL NOT NULL CHECK (seconds >= 0),
    PRIMARY KEY (order_id, position)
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

    def add_order(self, order_id: int, quantity: int, station: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO orders (order_id, quantity, station, created_at)"
                " VALUES (?, ?, ?, ?)",
                (order_id, quantity, station, utc_now()),
            )

    def take_next_order(self, robot: str) -> tuple[Order, str] | None:
        """Assign the oldest NEW order to a robot.

        Return the order and its station, or None if nothing is waiting.
        Finding and assigning happen in one transaction, so two robots can
        never take the same order.
        """
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT order_id, quantity, station FROM orders"
                " WHERE status = 'NEW' ORDER BY queue_no LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE orders"
                " SET status = 'ASSIGNED', robot = ?, assigned_at = ?"
                " WHERE order_id = ?",
                (robot, utc_now(), row["order_id"]),
            )
        order = Order(row["order_id"], row["quantity"])
        order.assign()
        return order, row["station"]

    def save_docking(self, order_id: int) -> None:
        """Save delivered = 'unknown'. Call this just before docking."""
        with self._transaction() as connection:
            cursor = connection.execute(
                "UPDATE orders SET delivered = 'unknown'"
                " WHERE order_id = ? AND status = 'ASSIGNED'",
                (order_id,),
            )
            _expect_one_row(cursor, order_id)

    def save_result(
        self, order: Order, durations: list[tuple[str, float]]
    ) -> None:
        """Save how an order ended, and how long each stage took."""
        with self._transaction() as connection:
            cursor = connection.execute(
                "UPDATE orders SET status = ?, delivered = ?,"
                " failure_reason = ?, finished_at = ?"
                " WHERE order_id = ? AND status = 'ASSIGNED'",
                (
                    order.status.value,
                    order.delivered.value,
                    order.failure_reason,
                    utc_now(),
                    order.order_id,
                ),
            )
            _expect_one_row(cursor, order.order_id)
            connection.executemany(
                "INSERT INTO stage_log (order_id, position, stage, seconds)"
                " VALUES (?, ?, ?, ?)",
                [
                    (order.order_id, position, stage, seconds)
                    for position, (stage, seconds) in enumerate(durations, 1)
                ],
            )

    def get_orders(self) -> list[dict]:
        """Return every order, oldest first."""
        return self._read("SELECT * FROM orders ORDER BY queue_no")

    def get_stages(self, order_id: int) -> list[dict]:
        """Return the stages of one order, in the order they happened."""
        return self._read(
            "SELECT stage, seconds FROM stage_log"
            " WHERE order_id = ? ORDER BY position",
            (order_id,),
        )

    def _read(self, query: str, values: tuple = ()) -> list[dict]:
        with closing(self._connect()) as connection:
            return [dict(row) for row in connection.execute(query, values)]


def _expect_one_row(cursor: sqlite3.Cursor, order_id: int) -> None:
    if cursor.rowcount != 1:
        raise ValueError(f"order {order_id} is not ASSIGNED")
