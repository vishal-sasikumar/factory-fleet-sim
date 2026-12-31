"""The fleet for the benchmark. It writes down when orders start and end.

The times come from the monotonic clock, which is the same for all programs
on one Linux computer.
"""

import asyncio
import json
import signal
import sys
import threading
import time
from pathlib import Path

from benchmark.settings import DRIVE_TIME
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.manager import FleetManager


class TimedDatabase(Database):
    def __init__(self, path: str, events: str) -> None:
        super().__init__(path)
        self._events = open(events, "a")
        self._lock = threading.Lock()

    def _write(self, **event) -> None:
        with self._lock:
            self._events.write(json.dumps(event) + "\n")
            self._events.flush()

    def take_next_order(self, robot, skip_stations=()):
        started = time.monotonic()
        job = super().take_next_order(robot, skip_stations)
        if job is not None:
            self._write(event="taken", order=job[0].order_id, time=started)
        return job

    def save_result(self, order, problem, durations) -> None:
        super().save_result(order, problem, durations)
        self._write(
            event="saved",
            order=order.order_id,
            status=order.status.value,
            time=time.monotonic(),
        )


async def main(db, events, driver, robots, *ports) -> None:
    docks = [Dock(name, int(port)) for name, port in zip("AB", ports)]
    fleet = FleetManager(
        TimedDatabase(db, events),
        docks,
        int(robots),
        DRIVE_TIME,
        cpp_driver=None if driver == "python" else Path(driver),
    )
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, fleet.stop)
    await fleet.run_all(keep_running=True)


asyncio.run(main(*sys.argv[1:]))
