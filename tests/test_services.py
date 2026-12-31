"""Tests for the station and fleet programs that keep running.

They run as real programs here, and get the same stop signal as from Docker.
"""

import asyncio
import os
import signal
import sqlite3
import sys
from pathlib import Path

import pytest
from pymodbus.client import AsyncModbusTcpClient

from fleet_sim import registers as reg
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.fleet_server import parse_dock
from fleet_sim.handoff import TimeLimits
from fleet_sim.manager import FleetManager
from fleet_sim.operator_cli import main as operator
from fleet_sim.station import Station

SOURCE = str(Path(__file__).parent.parent / "src")


@pytest.fixture
def database(tmp_path):
    return Database(str(tmp_path / "test.db"))


async def start(module, *arguments):
    return await asyncio.create_subprocess_exec(
        sys.executable, "-m", f"fleet_sim.{module}", *arguments,
        stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": SOURCE},
    )


async def start_fleet(database, port, driver, robots=2):
    return await start(
        "fleet_server",
        "--db", database.path,
        "--station", f"A=127.0.0.1:{port}",
        "--robots", str(robots),
        "--driver", "python" if driver is None else "cpp",
    )


async def wait_until(condition):
    async with asyncio.timeout(10):
        while not await condition():
            await asyncio.sleep(0.01)


async def stop(program):
    program.send_signal(signal.SIGTERM)
    async with asyncio.timeout(10):
        output, _ = await program.communicate()
    return program.returncode, output.decode()


def statuses(database):
    return {row["order_id"]: row["status"] for row in database.get_orders()}


def test_fleet_finishes_undocking_before_it_stops(database, driver):
    """Stopped at the worst moment: while a robot is docked."""
    for order_id in range(1, 11):
        database.add_order(order_id, 5, "A")

    async def scenario():
        async with Station(port=0, transfer_time=0.5) as station:
            fleet = await start_fleet(database, station.port, driver)
            await wait_until(station._is_docked)
            code, output = await stop(fleet)
            assert code == 0
            assert "every robot has undocked" in output
            assert not await station._is_docked()
            assert await station._get(2, reg.DI_READY)
            return station._completed_count

    delivered = asyncio.run(scenario())
    found = list(statuses(database).values())
    assert "ASSIGNED" not in found
    # Each robot finished the order it had, and took no other.
    assert found.count("COMPLETE") == delivered <= 2
    assert found.count("NEW") == 10 - delivered


def test_fleet_waits_for_new_orders(database, driver):
    async def scenario():
        async with Station(port=0, transfer_time=0.05) as station:
            fleet = await start_fleet(database, station.port, driver)
            for order_id in (1, 2):
                await asyncio.sleep(0.5)  # nothing to do
                arguments = ["add-order", str(order_id), "5", "A"]
                assert operator(["--db", database.path, *arguments]) == 0

                async def complete():
                    return statuses(database)[order_id] == "COMPLETE"

                await wait_until(complete)
            code, output = await stop(fleet)
            assert code == 0
            assert "[simulated] order 2, robot-" in output

    asyncio.run(scenario())


def test_station_waits_for_a_docked_robot_before_it_stops():
    async def scenario():
        program = await start("station_server", "--name", "A", "--port", "0")
        line = (await program.stdout.readline()).decode()
        client = AsyncModbusTcpClient("127.0.0.1", port=int(line.split()[-1]))
        await client.connect()
        await client.write_coil(reg.COIL_DOCKED, True)
        program.send_signal(signal.SIGTERM)
        await asyncio.sleep(0.5)
        assert program.returncode is None  # it is still waiting
        await client.write_coil(reg.COIL_DOCKED, False)
        client.close()
        async with asyncio.timeout(5):
            output, _ = await program.communicate()
        assert program.returncode == 0
        assert output.decode().endswith("station A: stopped\n")

    asyncio.run(scenario())


def test_running_fleet_never_gives_up_a_station(database):
    """A normal run gives up after 3 failed checks. This one goes on."""
    for order_id in range(1, 5):
        database.add_order(order_id, 5, "A")
    limits = TimeLimits(request=0.1, pause=0.05)

    async def scenario():
        async with Station(port=0, transfer_time=0.02) as station:
            await station.stop()
            docks = [Dock("A", station.port)]
            fleet = FleetManager(database, docks, 3, 0.01, limits)
            running = asyncio.create_task(fleet.run_all(keep_running=True))
            await asyncio.sleep(1)  # time for many failed checks
            assert not running.done()
            await station.start()

            async def all_complete():
                return set(statuses(database).values()) == {"COMPLETE"}

            await wait_until(all_complete)
            fleet.stop()
            async with asyncio.timeout(5):
                await running

    asyncio.run(scenario())


def test_broken_fleet_stops_so_it_can_be_restarted(database, monkeypatch):
    """One broken robot is enough. The others must not go on without it."""

    def broken(robot, skip_stations):
        if robot == "robot-1":
            raise sqlite3.OperationalError("simulated disk problem")

    async def scenario():
        fleet = FleetManager(database, [], robot_count=3)
        running = asyncio.create_task(fleet.run_all(keep_running=True))
        await asyncio.sleep(0.2)
        assert not running.done()
        monkeypatch.setattr(database, "take_next_order", broken)
        async with asyncio.timeout(5):
            with pytest.raises(ExceptionGroup):
                await running

    asyncio.run(scenario())


def test_operator_cannot_add_a_bad_order(database, capsys):
    arguments = ["--db", database.path, "add-order"]
    assert operator([*arguments, "1", "0", "A"]) == 1
    assert operator([*arguments, "1", "5", "A"]) == 0
    assert operator([*arguments, "1", "5", "A"]) == 1  # the same ID again
    assert capsys.readouterr().err.count("order refused") == 2


def test_station_address():
    dock = parse_dock("A=station-a:5020")
    assert (dock.name, dock.host, dock.port) == ("A", "station-a", 5020)


@pytest.mark.parametrize("text", ["A", "A=5020", "=host:1", "A=host:x"])
def test_wrong_station_address(text):
    with pytest.raises(Exception, match="expected NAME=HOST:PORT"):
        parse_dock(text)
