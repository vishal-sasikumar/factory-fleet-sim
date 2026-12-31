"""End-to-end tests: database -> fleet manager -> robots -> stations."""

import asyncio
import functools
import random
import socket
import sqlite3
import sys
from contextlib import AsyncExitStack, suppress

import pytest

from fleet_sim.database import Database
from fleet_sim import registers as reg
from fleet_sim.docks import Dock
from fleet_sim.handoff import TimeLimits
from fleet_sim.health import StationHealth
from fleet_sim.manager import FleetManager
from fleet_sim.station import Station

# Short limits keep the tests fast.
LIMITS = TimeLimits(
    wait_ready=0.3,
    docked=0.3,
    transfer=0.4,
    undocking=0.3,
    request=0.1,
    pause=0.1,
)
ALL_STAGES = [
    "DRIVING", "WAIT_TURN", "WAIT_READY", "DOCKED", "TRANSFER", "UNDOCKING"
]


@pytest.fixture(autouse=True)
def use_driver(driver, monkeypatch):
    """Run every test here with the Python and the C++ driver."""
    fleet = functools.partial(FleetManager, cpp_driver=driver)
    monkeypatch.setattr(sys.modules[__name__], "FleetManager", fleet)


@pytest.fixture
def database(tmp_path):
    return Database(str(tmp_path / "test.db"))


def run_fleet(
    database, stations, robot_count=3, prepare=None, trouble=None
):
    """Run every order in the database. Return the rows by order ID."""

    async def scenario():
        async with AsyncExitStack() as stack:
            docks = []
            for name, station in stations.items():
                await stack.enter_async_context(station)
                docks.append(Dock(name, station.port))
            manager = FleetManager(
                database,
                docks,
                robot_count=robot_count,
                drive_time=0.02,
                limits=LIMITS,
            )
            if prepare is not None:
                prepare(manager)
            if trouble is not None:
                troublemaker = asyncio.create_task(trouble())
            async with asyncio.timeout(20):
                await manager.run_all()
            if trouble is not None:
                troublemaker.cancel()
                with suppress(asyncio.CancelledError):
                    await troublemaker
        await asyncio.sleep(0.05)  # let closed connections finish

    asyncio.run(scenario())
    return {row["order_id"]: row for row in database.get_orders()}


def fast_station(**settings):
    return Station(port=0, transfer_time=0.03, **settings)


@pytest.mark.parametrize("robot_count", [1, 3, 5])
def test_every_order_is_delivered(database, robot_count):
    for order_id in range(1, 11):
        database.add_order(order_id, order_id * 10, "AB"[order_id % 2])
    rows = run_fleet(
        database, {"A": fast_station(), "B": fast_station()}, robot_count
    )
    assert len(rows) == 10
    for row in rows.values():
        assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
        stages = database.get_stages(row["order_id"])
        assert [stage["stage"] for stage in stages] == ALL_STAGES
    assert len({row["robot"] for row in rows.values()}) == robot_count


def test_one_bad_station_does_not_stop_the_others(database):
    for order_id in range(1, 7):
        database.add_order(order_id, 5, "AB"[order_id % 2])
    rows = run_fleet(
        database, {"A": fast_station(), "B": fast_station(count_error=-1)}
    )
    for row in rows.values():
        if row["station"] == "A":
            assert row["status"] == "COMPLETE"
        else:
            assert (row["status"], row["delivered"]) == ("HELD", "unknown")
            assert len(database.get_attempts(row["order_id"])) == 1
            assert row["failure_reason"] == (
                "TRANSFER: wrong count: expected 5, station reported 4"
            )


def test_station_that_never_finishes(database):
    database.add_order(1, 5, "A")
    row = run_fleet(database, {"A": fast_station(never_done=True)})[1]
    # "Unknown" is settled as "no", because the station remembers.
    assert (row["status"], row["delivered"]) == ("FAILED", "no")
    assert row["failure_reason"].startswith("TRANSFER: time limit reached")
    assert len(database.get_attempts(1)) == 3


def test_station_that_is_switched_off(database):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    database.add_order(1, 5, "OFF")

    def add_missing_station(manager):
        manager.docks["OFF"] = Dock("OFF", port)
        manager.health["OFF"] = StationHealth(LIMITS.pause)

    row = run_fleet(database, {}, prepare=add_missing_station)[1]
    assert (row["status"], row["delivered"]) == ("FAILED", "no")
    assert row["failure_reason"].startswith(
        "WAIT_READY: could not connect to station"
    )


def test_unknown_station_fails_the_order(database):
    database.add_order(1, 5, "Z")
    row = run_fleet(database, {"A": fast_station()})[1]
    assert (row["status"], row["delivered"]) == ("FAILED", "no")
    assert row["failure_reason"] == "unknown station: Z"
    assert len(database.get_attempts(1)) == 1  # a retry cannot help


def test_database_says_unknown_while_the_robot_is_docked(database):
    seen = []

    class WatchingStation(Station):
        async def _transfer(self):
            seen.append(database.get_orders()[0]["delivered"])
            return await super()._transfer()

    database.add_order(1, 5, "A")
    run_fleet(database, {"A": WatchingStation(port=0, transfer_time=0.03)})
    assert seen == ["unknown"]


def test_robot_does_not_dock_if_the_database_save_fails(
    database, monkeypatch
):
    def broken_save(order_id, memory):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(database, "save_docking", broken_save)
    database.add_order(1, 5, "A")
    row = run_fleet(database, {"A": fast_station()})[1]
    assert (row["status"], row["delivered"]) == ("FAILED", "no")
    assert "could not save before docking" in row["failure_reason"]
    stages = [stage["stage"] for stage in database.get_stages(1)]
    assert "DOCKED" not in stages


def test_a_bug_in_one_robot_is_reported_after_the_others_finish(database):
    for order_id in range(1, 7):
        database.add_order(order_id, 5, "A")

    async def broken_deliver(*args):
        raise RuntimeError("simulated bug")

    def break_one_robot(manager):
        manager.robots[0].deliver = broken_deliver

    with pytest.raises(ExceptionGroup) as caught:
        run_fleet(
            database, {"A": fast_station()}, prepare=break_one_robot
        )
    assert caught.group_contains(RuntimeError, match="simulated bug")
    statuses = [row["status"] for row in database.get_orders()]
    assert statuses.count("COMPLETE") == 5
    assert statuses.count("ASSIGNED") == 1


@pytest.mark.parametrize("robot_count", [0, 6, 2.5, True])
def test_robot_count_must_be_from_1_to_5(database, robot_count):
    with pytest.raises(ValueError, match="robot_count"):
        FleetManager(database, [], robot_count=robot_count)


def test_order_is_delivered_after_a_dropped_connection(database):
    """The first try loses its connection. The second try works."""

    class DropsOnce(Station):
        dropped = False

        async def _transfer(self):
            # The first transfer must not finish, or the parts arrive.
            self.never_done = not self.dropped
            if not self.dropped:
                self.dropped = True
                drop_connections(self)
            return await super()._transfer()

    database.add_order(1, 5, "A")
    row = run_fleet(database, {"A": DropsOnce(port=0, transfer_time=0.03)})[1]
    assert (row["status"], row["delivered"]) == ("COMPLETE", "yes")
    first, second = database.get_attempts(1)
    assert first["delivered"] == "no" and first["problem"] is not None
    assert second["delivered"] == "yes" and second["problem"] is None


def drop_connections(station):
    """Cut every open connection, like a pulled network cable."""
    for connection in list(station._server.active_connections.values()):
        connection.close()


def test_station_that_restarts_after_delivery_holds_the_order(database):
    """The parts arrived, but the station forgot. We must not guess."""
    really_delivered = []

    class ForgetfulStation(Station):
        async def _report_done(self):
            really_delivered.append(await self._get(3, 0))
            self.restarting = asyncio.create_task(self.restart())
            await asyncio.sleep(60)  # stopped by the restart

        async def restart(self):
            await self.stop()
            await self.start()  # same port, empty memory

    database.add_order(1, 5, "A")
    station = ForgetfulStation(port=0, transfer_time=0.03)
    row = run_fleet(database, {"A": station})[1]
    assert (row["status"], row["delivered"]) == ("HELD", "unknown")
    assert really_delivered == [1]


class ChaosStation(Station):
    """Keeps a list of parts that really arrived, even after a restart.

    The robots cannot see this list. Only the test uses it.
    """

    def __init__(self, seed):
        super().__init__(port=0, transfer_time=0.03)
        self.really_delivered = []
        self.random = random.Random(seed)

    async def _report_done(self):
        order_id = await self._get(3, 0)
        self.really_delivered.append(order_id)
        await super()._report_done()

    async def cause_trouble(self):
        while True:
            await asyncio.sleep(self.random.uniform(0.02, 0.2))
            if self.random.random() < 0.7:
                drop_connections(self)
            else:
                await self.stop()
                await self.start()  # same port, empty memory


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_chaos_never_delivers_an_order_twice(database, seed):
    """Cut connections and restart stations at random moments."""
    count = 20
    for order_id in range(1, count + 1):
        database.add_order(order_id, 5, "AB"[order_id % 2])
    stations = {"A": ChaosStation(seed), "B": ChaosStation(seed + 100)}

    async def trouble():
        await asyncio.gather(
            *(station.cause_trouble() for station in stations.values())
        )

    rows = run_fleet(database, stations, trouble=trouble)

    arrived = sum((s.really_delivered for s in stations.values()), [])
    assert len(arrived) == len(set(arrived)), "delivered twice!"
    for order_id, row in rows.items():
        assert row["status"] != "ASSIGNED"
        if row["status"] == "COMPLETE":
            assert order_id in arrived
        if row["status"] in ("NEW", "FAILED"):
            assert order_id not in arrived
    # Check that the trouble really happened.
    problems = [
        attempt["problem"]
        for order_id in rows
        for attempt in database.get_attempts(order_id)
        if attempt["problem"]
    ]
    assert problems


async def wait_until(condition):
    async with asyncio.timeout(5):
        while not await condition():
            await asyncio.sleep(0.005)


def test_order_of_a_stopped_robot_goes_to_another_robot(database):
    """The robot stops while driving. Nothing was docked."""
    for order_id in (1, 2, 3):
        database.add_order(order_id, 5, "A")

    def stop_one_robot(manager):
        robot = manager.robots[0]

        async def stop_while_driving(*args):
            asyncio.get_running_loop().call_later(0.005, robot.stop)
            return await type(robot).deliver(robot, *args)

        robot.deliver = stop_while_driving

    rows = run_fleet(database, {"A": fast_station()}, prepare=stop_one_robot)
    assert {row["status"] for row in rows.values()} == {"COMPLETE"}
    attempts = sum((database.get_attempts(n) for n in rows), [])
    (stopped,) = [a for a in attempts if a["problem"]]
    assert stopped["robot"] == "robot-1"
    assert stopped["problem"] == "DRIVING: robot stopped"
    assert stopped["delivered"] == "no"
    assert "robot-1" not in {row["robot"] for row in rows.values()}


def test_robot_that_stops_before_driving_does_not_deliver(database):
    database.add_order(1, 5, "A")

    def stop_after_taking(manager):
        robot = manager.robots[0]
        take = manager._take_order

        async def take_then_stop(some_robot):
            job = await take(some_robot)
            if some_robot is robot and job is not None:
                robot.stop()
            return job

        manager._take_order = take_then_stop

    row = run_fleet(
        database, {"A": fast_station()}, robot_count=1,
        prepare=stop_after_taking,
    )[1]
    assert (row["status"], row["delivered"]) == ("NEW", "no")


@pytest.mark.parametrize("moment", ["during transfer", "after done"])
def test_robot_that_stops_while_docked(database, moment):
    """The station blocks. An operator resets it, and work goes on."""
    database.add_order(1, 5, "A")
    database.add_order(2, 5, "A")
    really_delivered = []
    managers = []
    was_reset = asyncio.Event()

    class WatchedStation(Station):
        async def _report_done(self):
            really_delivered.append(await self._get(3, reg.HR_ORDER_ID))
            if moment == "after done" and really_delivered == [1]:
                managers[0].robots[0].stop()
            await super()._report_done()

    station = WatchedStation(
        port=0,
        transfer_time=0.6 if moment == "during transfer" else 0.03,
        heartbeat_timeout=0.4,
    )

    async def trouble():
        if moment == "during transfer":
            await wait_until(station._is_docked)
            await asyncio.sleep(0.05)
            managers[0].robots[0].stop()
        await wait_until(lambda: station._get(2, reg.DI_FAULT))
        station.transfer_time = 0.03
        station.press_reset()
        await wait_until(lambda: station._get(2, reg.DI_READY))
        was_reset.set()

    def only_robot_1_starts(manager):
        """Robot 2 gets no order until the operator has reset the station."""
        managers.append(manager)
        take = manager._take_order

        async def take_in_turn(robot):
            if robot is manager.robots[1] and not was_reset.is_set():
                return None
            return await take(robot)

        manager._take_order = take_in_turn

    rows = run_fleet(
        database,
        {"A": station},
        robot_count=2,
        prepare=only_robot_1_starts,
        trouble=trouble,
    )
    assert sorted(really_delivered) == [1, 2]
    assert {row["status"] for row in rows.values()} == {"COMPLETE"}
    first = database.get_attempts(1)[0]
    assert first["robot"] == "robot-1"
    assert first["problem"].endswith("robot stopped")
    expected = "no" if moment == "during transfer" else "yes"
    assert first["delivered"] == expected


def test_orders_wait_if_every_robot_has_stopped(database):
    for order_id in (1, 2, 3, 4):
        database.add_order(order_id, 5, "A")

    def stop_all(manager):
        for robot in manager.robots:
            robot.stop()

    rows = run_fleet(database, {"A": fast_station()}, prepare=stop_all)
    assert {row["status"] for row in rows.values()} == {"NEW"}


def test_broken_station_does_not_use_up_all_the_orders(database):
    """Its orders wait as NEW, and the other station keeps working."""
    for order_id in range(1, 21):
        database.add_order(order_id, 5, "AB"[order_id % 2])

    async def break_station_b():
        await stations["B"].stop()

    stations = {"A": fast_station(), "B": fast_station()}
    rows = run_fleet(database, stations, trouble=break_station_b)
    a_rows = [row for row in rows.values() if row["station"] == "A"]
    b_rows = [row for row in rows.values() if row["station"] == "B"]
    assert {row["status"] for row in a_rows} == {"COMPLETE"}
    assert {row["status"] for row in b_rows} == {"NEW"}
    # 3 failures cause the pause. 2 more robots may be on their way.
    wasted = sum(len(database.get_attempts(row["order_id"])) for row in b_rows)
    assert 3 <= wasted <= 5


def test_repaired_station_gets_its_orders_again(database):
    for order_id in range(1, 9):
        database.add_order(order_id, 5, "A")
    station = fast_station()

    async def break_and_repair():
        await station.stop()
        while sum(len(database.get_attempts(n)) for n in range(1, 9)) < 3:
            await asyncio.sleep(0.01)
        await station.start()
        await asyncio.sleep(60)

    rows = run_fleet(database, {"A": station}, trouble=break_and_repair)
    assert {row["status"] for row in rows.values()} == {"COMPLETE"}
