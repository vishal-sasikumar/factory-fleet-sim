"""Tests for starting again after the program was killed.

The stations run here, in the test. The fleet runs as a separate program,
so it can really be killed in the middle of a delivery.
"""

import asyncio
import os
import random
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import pytest

from fleet_sim import registers as reg
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.handoff import StationMemory, TimeLimits
from fleet_sim.manager import FleetManager
from fleet_sim.station import Station

SOURCE = str(Path(__file__).parent.parent / "src")

FLEET_PROGRAM = """
import asyncio, sys
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.handoff import TimeLimits
from fleet_sim.manager import FleetManager

from pathlib import Path
path, driver, *ports = sys.argv[1:]
driver = None if driver == "python" else Path(driver)
docks = [Dock(name, int(port)) for name, port in zip("AB", ports)]
limits = TimeLimits(pause=0.1)
fleet = FleetManager(Database(path), docks, 3, 0.02, limits, driver)
asyncio.run(fleet.run_all())
"""


class ListStation(Station):
    """Keeps a list of parts that really arrived. Only the test sees it."""

    def __init__(self, transfer_time=0.05):
        super().__init__(
            port=0, transfer_time=transfer_time, heartbeat_timeout=0.5
        )
        self.really_delivered = []

    async def _report_done(self):
        self.really_delivered.append(await self._get(3, reg.HR_ORDER_ID))
        await super()._report_done()


@pytest.fixture
def database(tmp_path):
    return Database(str(tmp_path / "test.db"))


@pytest.fixture(autouse=True)
def use_driver(driver, monkeypatch):
    """Run every test here with the Python and the C++ driver."""
    monkeypatch.setenv("TEST_DRIVER", str(driver or "python"))


async def start_fleet(database, *stations):
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        FLEET_PROGRAM,
        database.path,
        os.environ["TEST_DRIVER"],
        *(str(station.port) for station in stations),
        env={**os.environ, "PYTHONPATH": SOURCE},
    )


async def wait_until(condition):
    async with asyncio.timeout(10):
        while not await condition():
            await asyncio.sleep(0.01)


async def kill(program):
    """Like pulling the power plug. The program cannot clean up."""
    with suppress(ProcessLookupError):  # it may have just finished
        program.kill()
    await program.wait()


async def wait_until_free(station):
    """The C++ driver outlives the fleet program and undocks by
    itself. With the Python driver, an operator must reset.
    """
    if os.environ["TEST_DRIVER"] == "python":
        await wait_until(lambda: station._get(2, reg.DI_FAULT))
        station.press_reset()
    await wait_until(lambda: station._get(2, reg.DI_READY))


def rows_by_id(database):
    return {row["order_id"]: row for row in database.get_orders()}


def test_killed_during_a_transfer(database):
    database.add_order(1, 5, "A")

    async def scenario():
        # The heartbeat (0.5 s) runs out before the transfer can finish.
        async with ListStation(transfer_time=1.0) as station:
            program = await start_fleet(database, station)
            await wait_until(station._is_docked)
            await kill(program)
            row = rows_by_id(database)[1]
            assert (row["status"], row["delivered"]) == (
                "ASSIGNED", "unknown"
            )
            await wait_until_free(station)
            assert not await station._get(2, reg.DI_FAULT)
            assert station.really_delivered == []

            program = await start_fleet(database, station)
            assert await program.wait() == 0
            return station.really_delivered

    assert asyncio.run(scenario()) == [1]
    row = rows_by_id(database)[1]
    assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
    first, second = database.get_attempts(1)
    assert first["problem"].startswith("RECOVERY: ")
    assert (first["delivered"], second["delivered"]) == ("no", "yes")


def test_killed_just_after_the_parts_arrived(database):
    """The program never heard about it, but it must not deliver again."""
    database.add_order(1, 5, "A")

    class KillsWhenDone(ListStation):
        program = None

        async def _report_done(self):
            await kill(self.program)
            await super()._report_done()

    async def scenario():
        async with KillsWhenDone() as station:
            station.program = await start_fleet(database, station)
            await wait_until(lambda: station._get(2, reg.DI_DONE))
            assert rows_by_id(database)[1]["status"] == "ASSIGNED"

            program = await start_fleet(database, station)
            assert await program.wait() == 0
            return station.really_delivered

    assert asyncio.run(scenario()) == [1]
    row = rows_by_id(database)[1]
    assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
    assert len(database.get_attempts(1)) == 1


def recover(database, *docks):
    limits = TimeLimits(recover=0.2)
    fleet = FleetManager(database, list(docks), robot_count=1, limits=limits)
    asyncio.run(fleet.run_all())
    return rows_by_id(database)[1]


def test_killed_before_docking_is_tried_again(database):
    database.add_order(1, 5, "Z")
    database.take_next_order("robot-1")
    recover(database)  # station Z does not exist, so the retry fails
    first, second = database.get_attempts(1)
    assert first["problem"] == (
        "RECOVERY: the program stopped before docking"
    )
    assert first["delivered"] == "no"
    assert second["problem"] == "unknown station: Z"


@pytest.mark.parametrize("case", ["unreachable", "restarted", "missing"])
def test_order_is_held_if_the_station_cannot_tell(database, case):
    database.add_order(1, 5, "A")
    database.take_next_order("robot-1")
    database.save_docking(1, StationMemory(0, 0, 0, 0))  # no real boot ID

    async def scenario():
        async with Station(port=0) as station:
            port = station.port
            if case != "restarted":
                await station.stop()
            docks = [] if case == "missing" else [Dock("A", port)]
            await FleetManager(database, docks, robot_count=1).run_all()

    asyncio.run(scenario())
    row = rows_by_id(database)[1]
    assert (row["status"], row["delivered"]) == ("HELD", "unknown")


def test_recovery_does_not_answer_while_a_transfer_is_running(database):
    """The count has not changed yet, but the parts may still arrive."""
    database.add_order(1, 5, "A")
    database.take_next_order("robot-1")

    async def scenario():
        async with Station(port=0) as station:
            memory = StationMemory(
                await station._get(4, reg.IR_BOOT_ID), 0, 0, 0
            )
            database.save_docking(1, memory)
            await station._set_bit(reg.DI_READY, False)  # busy
            limits = TimeLimits(recover=0.2)
            docks = [Dock("A", station.port)]
            fleet = FleetManager(database, docks, 1, limits=limits)
            await fleet.run_all()

    asyncio.run(scenario())
    row = rows_by_id(database)[1]
    assert (row["status"], row["delivered"]) == ("HELD", "unknown")


def test_two_programs_cannot_use_one_database(database):
    with database.only_program():
        with pytest.raises(RuntimeError, match="already using"):
            asyncio.run(FleetManager(database, []).run_all())
    asyncio.run(FleetManager(database, []).run_all())  # free again


@asynccontextmanager
async def operator_on_duty(*stations):
    """Presses reset whenever a station is blocked."""

    async def work():
        while True:
            for station in stations:
                if await station._get(2, reg.DI_FAULT):
                    station.press_reset()
            await asyncio.sleep(0.05)

    task = asyncio.create_task(work())
    try:
        yield
    finally:
        task.cancel()


@pytest.mark.parametrize("seed", [1, 2])
def test_killing_the_program_again_and_again(database, seed):
    """Whatever moment it is killed, no order is delivered twice."""
    count = 20
    for order_id in range(1, count + 1):
        database.add_order(order_id, 5, "AB"[order_id % 2])
    chance = random.Random(seed)

    async def scenario():
        async with ListStation() as a, ListStation() as b:
            async with operator_on_duty(a, b):
                for _ in range(5):
                    program = await start_fleet(database, a, b)
                    # Starting takes a while, so wait for the first change.
                    before = database.get_orders()
                    try:
                        async with asyncio.timeout(3):
                            while database.get_orders() == before:
                                await asyncio.sleep(0.01)
                    except TimeoutError:
                        pass
                    await asyncio.sleep(chance.uniform(0, 0.3))
                    await kill(program)
                program = await start_fleet(database, a, b)
                assert await program.wait() == 0
            return a.really_delivered + b.really_delivered

    arrived = asyncio.run(scenario())
    assert len(arrived) == len(set(arrived)), "delivered twice!"
    recovered = 0
    for order_id, row in rows_by_id(database).items():
        assert row["status"] != "ASSIGNED"
        if row["status"] == "COMPLETE":
            assert order_id in arrived
        if row["status"] in ("NEW", "FAILED"):
            assert order_id not in arrived
        recovered += any(
            attempt["problem"] and attempt["problem"].startswith("RECOVERY")
            for attempt in database.get_attempts(order_id)
        )
    assert recovered > 0  # it really was killed while working
