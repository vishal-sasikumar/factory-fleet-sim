"""Tests for the operator commands."""

import asyncio

import pytest

from fleet_sim import registers as reg
from fleet_sim.database import Database
from fleet_sim.handoff import Delivered
from fleet_sim.operator_cli import OperatorError, main, reset_station
from fleet_sim.station import Station


@pytest.fixture
def database(tmp_path):
    return Database(str(tmp_path / "test.db"))


@pytest.fixture
def held_order(database):
    """Order 7 is HELD."""
    database.add_order(7, quantity=5, station="A")
    order, _ = database.take_next_order("robot-1")
    order.end_attempt(Delivered.UNKNOWN, "a problem")
    database.save_result(order, "a problem", [])


def run(database, *arguments):
    return main(["--db", database.path, *arguments])


def test_held_orders_are_listed(database, held_order, capsys):
    database.add_order(8, quantity=5, station="A")  # not held
    assert run(database, "held") == 0
    output = capsys.readouterr().out
    assert "order 7: 5 parts, station A, robot-1" in output
    assert "a problem" in output
    assert "order 8" not in output


@pytest.mark.parametrize(
    "command, status, action",
    [
        ("delivered", "COMPLETE", "DELIVERED"),
        ("not-delivered", "NEW", "NOT_DELIVERED"),
    ],
)
def test_operator_answers(database, held_order, command, status, action):
    assert run(database, command, "7") == 0
    assert database.get_orders()[0]["status"] == status
    assert [a["action"] for a in database.get_operator_actions()] == [action]


def test_answering_twice_is_refused(database, held_order, capsys):
    assert run(database, "delivered", "7") == 0
    assert run(database, "not-delivered", "7") == 1
    assert "order 7 is not HELD" in capsys.readouterr().err
    assert database.get_orders()[0]["status"] == "COMPLETE"
    assert len(database.get_operator_actions()) == 1


def test_wrong_file_name_does_not_make_a_new_database(tmp_path, capsys):
    missing = tmp_path / "missing.db"
    assert main(["--db", str(missing), "held"]) == 1
    assert "no database file" in capsys.readouterr().err
    assert not missing.exists()


def test_reset_needs_a_checked_dock(database, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda question: "no")
    assert run(database, "reset-station", "A", "--port", "1") == 1
    assert "check the dock first" in capsys.readouterr().err
    assert database.get_operator_actions() == []


async def block(station):
    """Dock without a heartbeat, so the station thinks the robot is lost."""
    await station._server.async_setValues(1, 1, reg.COIL_DOCKED, [True])
    async with asyncio.timeout(2):
        while not await station._get(2, reg.DI_FAULT):
            await asyncio.sleep(0.01)


def test_blocked_station_is_reset_and_saved(database):
    async def scenario():
        async with Station(port=0, heartbeat_timeout=0.1) as station:
            # A reset from before the fault must not count.
            await station._server.async_setValues(
                1, 1, reg.COIL_RESET, [True]
            )
            await block(station)
            await asyncio.sleep(0.1)
            assert await station._get(2, reg.DI_FAULT)
            await reset_station(database, "A", station.port)
            assert await station._get(2, reg.DI_READY)
            assert not await station._is_docked()
            # It must be able to block again: the reset is used up.
            await block(station)
            await asyncio.sleep(0.1)
            assert await station._get(2, reg.DI_FAULT)

    asyncio.run(scenario())
    (saved,) = database.get_operator_actions()
    assert (saved["action"], saved["station"]) == ("RESET_STATION", "A")


def test_healthy_station_is_not_reset(database):
    async def scenario():
        async with Station(port=0) as station:
            with pytest.raises(OperatorError, match="is not blocked"):
                await reset_station(database, "A", station.port)

    asyncio.run(scenario())
    assert database.get_operator_actions() == []
