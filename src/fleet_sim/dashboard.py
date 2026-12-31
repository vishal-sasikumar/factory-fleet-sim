"""A read-only web page that shows the orders. It cannot change anything."""

import argparse
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from fleet_sim.database import utc_now

WEB = Path(__file__).parent / "web"
# Only these files can be requested.
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
HEADERS = {
    # The page may only load its own files, and never runs other scripts.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self';"
        " connect-src 'self'; base-uri 'none'; form-action 'none';"
        " frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


def open_read_only(path: str) -> sqlite3.Connection:
    """SQLite itself refuses every change on this connection."""
    connection = sqlite3.connect(
        f"file:{quote(path)}?mode=ro", uri=True, timeout=0.5
    )
    connection.row_factory = sqlite3.Row
    return connection


def read_status(path: str) -> dict:
    """Read everything the page shows."""
    with closing(open_read_only(path)) as connection:

        def rows(query: str) -> list[dict]:
            return [dict(row) for row in connection.execute(query)]

        connection.execute("BEGIN")  # every query sees the same moment
        return {
            "read_at": utc_now(),
            "counts": {
                row["status"]: row["count"]
                for row in rows(
                    "SELECT status, COUNT(*) AS count FROM orders"
                    " GROUP BY status"
                )
            },
            "stations": rows(
                "SELECT station,"
                " SUM(status = 'NEW') AS waiting,"
                " SUM(status = 'ASSIGNED') AS running,"
                " SUM(status = 'HELD') AS held,"
                " SUM(status = 'COMPLETE') AS complete,"
                " SUM(status = 'FAILED') AS failed"
                " FROM orders GROUP BY station ORDER BY station"
            ),
            "held": rows(
                "SELECT order_id, quantity, station, robot, failure_reason"
                " FROM orders WHERE status = 'HELD' ORDER BY queue_no"
            ),
            "problems": rows(
                "SELECT order_id, attempt_no, robot, delivered, problem,"
                " ended_at FROM attempts WHERE problem IS NOT NULL"
                " ORDER BY ended_at DESC LIMIT 10"
            ),
            "orders": rows(
                "SELECT order_id, quantity, station, robot, status, delivered"
                " FROM orders ORDER BY"
                " COALESCE(finished_at, assigned_at, created_at) DESC,"
                " queue_no DESC LIMIT 25"
            ),
            "operator_actions": rows(
                "SELECT COUNT(*) AS count FROM operator_actions"
            )[0]["count"],
        }


class Handler(BaseHTTPRequestHandler):
    """Only GET exists here. Every other method is refused."""

    database_path = ""

    def do_GET(self) -> None:
        if self.path == "/api/status":
            try:
                status = read_status(self.database_path)
            except sqlite3.Error as error:
                self._send(503, "application/json", {"error": str(error)})
            else:
                self._send(200, "application/json", status)
        elif self.path in FILES:
            name, kind = FILES[self.path]
            self._send(200, kind, (WEB / name).read_bytes())
        else:
            self._send(404, "application/json", {"error": "not found"})

    def _send(self, code: int, kind: str, content: bytes | dict) -> None:
        if isinstance(content, dict):
            content = json.dumps(content).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args) -> None:
        pass  # one line every 2 seconds would hide real messages


def make_server(database_path: str, host: str, port: int):
    handler = type("Handler", (Handler,), {"database_path": database_path})
    return ThreadingHTTPServer((host, port), handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="demo.db", help="database file")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    options = parser.parse_args()
    server = make_server(options.db, options.host, options.port)
    print(f"[simulated] dashboard: http://localhost:{options.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
