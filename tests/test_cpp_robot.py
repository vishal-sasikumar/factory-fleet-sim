"""Tests for a C++ driver that crashes, hangs or says something wrong."""

import asyncio
import os
import signal

import pytest

from fleet_sim import registers as reg
from fleet_sim.cpp_robot import DRIVER
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.handoff import TimeLimits
from fleet_sim.manager import FleetManager
from fleet_sim.station import Station

pytestmark = pytest.mark.skipif(
    not DRIVER.exists(), reason="build the C++ driver first"
)

LIMITS = TimeLimits(
    wait_ready=1.0,
    docked=0.3,
    transfer=0.4,
    undocking=0.3,
    request=0.1,
    save=0.5,
    pause=0.1,
)


class KillingStation(Station):
    """Calls a function at a chosen moment, once. Keeps a list of parts."""

    def __init__(self, moment, action):
        # In "transfer" the heartbeat must run out before the parts arrive.
        transfer_time = 0.35 if moment == "transfer" else 0.05
        super().__init__(
            port=0, transfer_time=transfer_time, heartbeat_timeout=0.3
        )
        self.moment = moment
        self.action = action
        self.really_delivered = []

    def reached(self, moment):
        if moment == self.moment:
            self.moment = None
            self.action()

    async def _transfer(self):
        self.reached("transfer")
        return await super()._transfer()

    async def _report_done(self):
        self.really_delivered.append(await self._get(3, reg.HR_ORDER_ID))
        self.reached("done")
        await super()._report_done()

    async def _reset(self):
        if self.really_delivered:
            self.reached("undocking")  # "docked" was just cleared
        await super()._reset()


@pytest.fixture
def database(tmp_path):
    return Database(str(tmp_path / "test.db"))


def run_one_order(database, moment, action, driver=DRIVER):
    """Deliver order 1 while something happens to the driver."""
    database.add_order(1, 5, "A")
    robots = []
    station = KillingStation(moment, lambda: action(robots[0].process))

    async def operator():
        while True:
            if await station._get(2, reg.DI_FAULT):
                station.press_reset()
            await asyncio.sleep(0.02)

    async def scenario():
        async with station:
            fleet = FleetManager(
                database,
                [Dock("A", station.port)],
                robot_count=1,
                drive_time=0,
                limits=LIMITS,
                cpp_driver=driver,
            )
            robots.extend(fleet.robots)
            if moment == "before DOCK":
                save = database.save_docking

                def save_then_act(*args):
                    save(*args)
                    database.save_docking = save
                    action(robots[0].process)

                database.save_docking = save_then_act
            on_duty = asyncio.create_task(operator())
            async with asyncio.timeout(20):
                await fleet.run_all()
            on_duty.cancel()

    asyncio.run(scenario())
    (row,) = database.get_orders()
    return row, station.really_delivered


@pytest.mark.parametrize(
    "moment, first_try",
    [
        ("before DOCK", "no"),
        ("transfer", "no"),
        ("done", "yes"),
        ("undocking", "yes"),
    ],
)
def test_killed_driver_never_delivers_twice(database, moment, first_try):
    row, really_delivered = run_one_order(
        database, moment, lambda process: process.kill()
    )
    assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
    assert really_delivered == [1]
    attempts = database.get_attempts(1)
    assert attempts[0]["delivered"] == first_try
    assert "driver stopped" in attempts[0]["problem"]
    # A fast retry may find the station still blocked. That is safe: it
    # does not dock, and tries again. Only count the other retries.
    real_retries = [
        attempt["problem"]
        for attempt in attempts[1:]
        if "station is blocked" not in (attempt["problem"] or "")
    ]
    assert real_retries == ([] if first_try == "yes" else [None])


def test_stuck_driver_is_killed(database):
    """A frozen program does not end by itself."""

    def freeze(process):
        os.kill(process.pid, signal.SIGSTOP)

    row, really_delivered = run_one_order(database, "transfer", freeze)
    assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
    assert really_delivered == [1]
    assert "driver got stuck" in database.get_attempts(1)[0]["problem"]


def fake_driver(tmp_path, script):
    path = tmp_path / "fake_driver"
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize(
    "script, problem",
    [
        ("echo HELLO", "unknown line 'HELLO'"),
        ("echo STAGE TRANSFER", "cannot go from WAIT_TURN to TRANSFER"),
        ("echo STAGE NOWHERE", "NOWHERE"),
        ("echo STAGE WAIT_READY; echo READY 1 2", "not enough values"),
        ("echo out of memory >&2; exit 1", "driver stopped (out of memory)"),
    ],
)
def test_wrong_words_are_a_crash(database, tmp_path, script, problem):
    driver = fake_driver(tmp_path, script)
    row, really_delivered = run_one_order(database, None, None, driver)
    assert (row["status"], row["delivered"]) == ("FAILED", "no")
    assert really_delivered == []
    assert problem in row["failure_reason"]


def test_many_log_lines_do_not_block_the_driver(database, tmp_path):
    """A pipe holds about 64 KB. Somebody must keep reading it."""
    script = (
        "i=0; while [ $i -lt 5000 ]; do"
        " echo 'a log line that is long enough to fill the pipe' >&2;"
        f" i=$((i+1)); done; exec {DRIVER} \"$@\""
    )
    driver = fake_driver(tmp_path, script)
    row, really_delivered = run_one_order(database, None, None, driver)
    assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
    assert len(database.get_attempts(1)) == 1
    assert really_delivered == [1]
