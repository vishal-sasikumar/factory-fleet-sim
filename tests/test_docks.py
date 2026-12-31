"""Tests for sharing one station between robots."""

import asyncio
import functools
import sys

import pytest

from fleet_sim.cpp_robot import CppRobot
from fleet_sim.docks import Dock
from fleet_sim.handoff import Delivered, Stage, TimeLimits
from fleet_sim.robot import Robot
from fleet_sim.station import Station

# Short limits keep the tests fast.
LIMITS = TimeLimits(
    wait_ready=0.3,
    docked=0.3,
    transfer=0.4,
    undocking=0.3,
    request=0.1,
    save=0.2,
    spare=0.1,
)


@pytest.fixture(autouse=True)
def use_driver(driver, monkeypatch):
    """Run every test here with the Python and the C++ driver."""
    if driver is not None:
        robot = functools.partial(CppRobot, driver=driver)
        monkeypatch.setattr(sys.modules[__name__], "Robot", robot)


async def nothing_to_save(memory):
    pass


def deliver(number, dock, save_docking=nothing_to_save, robots_ahead=4):
    """Send robot number N with order number N."""
    robot = Robot(
        f"robot-{number}",
        drive_time=0,
        limits=LIMITS,
        robots_ahead=robots_ahead,
    )
    return robot.deliver(number, 5, dock, save_docking)


def visit(handoff):
    """When the robot got the key, and when its handoff ended."""
    times = dict(handoff.history)
    return times[Stage.WAIT_READY], handoff.history[-1][1]


@pytest.mark.parametrize("never_done", [False, True])
def test_two_robots_never_use_one_station_together(never_done):
    """Also when the first handoff fails: undocking must end first."""

    async def scenario():
        async with Station(
            port=0, transfer_time=0.05, never_done=never_done
        ) as station:
            dock = Dock("A", station.port)
            return await asyncio.gather(deliver(1, dock), deliver(2, dock))

    first, second = sorted(asyncio.run(scenario()), key=visit)
    _, first_ended = visit(first)
    second_started, _ = visit(second)
    assert second_started >= first_ended
    wanted = Stage.FAILED if never_done else Stage.FINISHED
    assert first.stage is second.stage is wanted


def test_turns_are_first_come_first_served():
    arrivals = [3, 1, 5, 2, 4]

    async def scenario():
        async with Station(port=0, transfer_time=0.02) as station:
            dock = Dock("A", station.port)
            await dock.key.acquire()  # keep the station busy for now
            deliveries = []
            for number in arrivals:
                deliveries.append(asyncio.create_task(deliver(number, dock)))
                await asyncio.sleep(0.02)  # let this one join the line
            dock.key.release()
            return await asyncio.gather(*deliveries)

    handoffs = asyncio.run(scenario())
    assert all(handoff.stage is Stage.FINISHED for handoff in handoffs)
    served = [handoff.order_id for handoff in sorted(handoffs, key=visit)]
    assert served == arrivals


def test_waiting_too_long_for_a_turn_is_a_failure():
    async def scenario():
        async with Station(port=0) as station:
            dock = Dock("A", station.port)
            await dock.key.acquire()  # never given back
            return await deliver(1, dock, robots_ahead=0)

    handoff = asyncio.run(scenario())
    assert handoff.failure_reason == (
        "WAIT_TURN: time limit reached, waiting for a turn"
    )
    assert handoff.delivered is Delivered.NO
    assert [stage for stage, _ in handoff.history] == [
        Stage.DRIVING,
        Stage.WAIT_TURN,
        Stage.FAILED,
    ]


def test_wait_turn_limit_covers_every_robot_ahead():
    limits = TimeLimits()
    for robots_ahead in range(5):
        worst_case = robots_ahead * limits.longest_visit
        assert limits.wait_turn(robots_ahead) > worst_case


async def save_fails(memory):
    raise OSError("simulated disk problem")


async def save_hangs(memory):
    await asyncio.sleep(60)


@pytest.mark.parametrize("save_docking", [save_fails, save_hangs])
def test_robot_does_not_dock_if_the_save_fails(save_docking):
    async def scenario():
        async with Station(port=0) as station:
            dock = Dock("A", station.port)
            handoff = await deliver(1, dock, save_docking)
            return handoff, dock.key.locked()

    handoff, still_locked = asyncio.run(scenario())
    assert handoff.failure_reason.startswith(
        "WAIT_READY: could not save before docking"
    )
    assert handoff.delivered is Delivered.NO
    assert Stage.DOCKED not in dict(handoff.history)
    assert not still_locked


def test_save_happens_before_docked_is_sent():
    seen = []

    async def scenario():
        # Slow, so a robot that docked too early is still there.
        async with Station(port=0, transfer_time=0.3) as station:

            async def save_docking(memory):
                await asyncio.sleep(0.05)  # time for a wrong "docked"
                seen.append(await station._is_docked())

            await deliver(1, Dock("A", station.port), save_docking)

    asyncio.run(scenario())
    assert seen == [False]


def test_stopping_a_robot_gives_the_key_back():
    async def scenario():
        async with Station(port=0, never_done=True) as station:
            dock = Dock("A", station.port)
            delivery = asyncio.create_task(deliver(1, dock))
            async with asyncio.timeout(2):
                while not await station._is_docked():
                    await asyncio.sleep(0.01)
            assert dock.key.locked()
            delivery.cancel()
            with pytest.raises(asyncio.CancelledError):
                await delivery
            return dock.key.locked()

    assert asyncio.run(scenario()) is False
