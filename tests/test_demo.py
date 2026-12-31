"""Tests for the moving picture: it must show what really happened."""

import asyncio
import json

import pytest

from demo.draw import GREEN, ORANGE, RED, ROBOTS
from demo.draw import DOCK_X, HOME_Y, QUEUE_X, STATION_Y, WAIT_X
from demo.draw import draw, draw_frame, orders_at, robot_at, station_at
from demo.record import CRASH_ORDER, RECORDING, STATIONS, record
from fleet_sim.cpp_robot import DRIVER


def check_recording(recording):
    """Every order arrived exactly once, although one driver was killed."""
    everything = list(range(1, len(STATIONS) + 1))
    assert sorted(r["order"] for r in recording["received"]) == everything
    end = orders_at(recording, recording["end"])
    assert end == {"waiting": [], "complete": len(STATIONS), "twice": 0}
    lost = [t["order"] for t in recording["trips"] if t["lost"]]
    assert lost == [CRASH_ORDER]
    # The parts had arrived, so the order was not sent a second time.
    assert sum(t["order"] == CRASH_ORDER for t in recording["trips"]) == 1
    assert recording["simulated"] is True


@pytest.mark.skipif(not DRIVER.exists(), reason="build the C++ driver first")
def test_a_real_run_is_recorded():
    recording = asyncio.run(
        record(drive_time=0.5, transfer_time=0.2, operator_time=0.1)
    )
    check_recording(recording)
    blocked = [change["on"] for change in recording["lights"]
               if change["light"] == "blocked" and change["station"] == "B"]
    assert True in blocked and blocked[-1] is False


@pytest.mark.skipif(not RECORDING.exists(), reason="nothing recorded yet")
def test_the_saved_recording_is_complete():
    check_recording(json.loads(RECORDING.read_text()))


def example():
    """Two robots go to station A. The second one has to wait."""

    def trip(robot, order, stages, end, lost=False):
        return {"robot": robot, "order": order, "station": "A",
                "stages": stages, "end": end, "lost": lost}

    return {
        "robots": ["robot-1", "robot-2"],
        "orders": [{"order": n, "station": "A"} for n in (1, 2, 3)],
        "trips": [
            trip("robot-1", 1, [["DRIVING", 0], ["WAIT_TURN", 1],
                                ["WAIT_READY", 1], ["DOCKED", 1],
                                ["TRANSFER", 1]], 1.5, lost=True),
            trip("robot-2", 2, [["DRIVING", 0], ["WAIT_TURN", 1.1],
                                ["WAIT_READY", 3], ["DOCKED", 3],
                                ["TRANSFER", 3], ["UNDOCKING", 4],
                                ["FINISHED", 4]], 4),
        ],
        "lights": [
            {"time": 1, "station": "A", "light": "ready", "on": False},
            {"time": 2, "station": "A", "light": "blocked", "on": True},
            {"time": 3, "station": "A", "light": "blocked", "on": False},
        ],
        "received": [{"time": 1.8, "station": "A", "order": 1},
                     {"time": 4, "station": "A", "order": 2}],
        "saved": [{"time": 2, "order": 1, "status": "COMPLETE"},
                  {"time": 4, "order": 2, "status": "COMPLETE"}],
        "notes": [{"time": 1.5, "text": "a fault"}],
        "end": 5,
    }


def test_robots_are_drawn_where_they_were():
    run = example()
    assert robot_at(run, "robot-1", 0)["place"] == (QUEUE_X, HOME_Y[0])
    assert robot_at(run, "robot-2", 1.1)["place"] == (WAIT_X, STATION_Y["A"])
    at_dock = {"place": (DOCK_X, STATION_Y["A"]), "order": 1}
    assert robot_at(run, "robot-1", 1.4) == {**at_dock, "doing": "TRANSFER"}
    # Until the fleet knows what happened, the robot is shown as crashed.
    assert robot_at(run, "robot-1", 1.9) == {**at_dock, "doing": "CRASHED"}
    assert robot_at(run, "robot-1", 2.1)["doing"] == "FREE"
    assert robot_at(run, "robot-2", 2.9)["doing"] == "WAIT_TURN"
    assert robot_at(run, "robot-2", 3.5)["doing"] == "TRANSFER"


def test_waiting_robots_stand_in_line():
    run = example()
    run["trips"][0]["stages"][3:] = [["DOCKED", 1.4], ["TRANSFER", 1.4]]
    first, second = (robot_at(run, name, 1.3)["place"][0]
                     for name in run["robots"])
    assert first == WAIT_X and second < WAIT_X - 48  # they do not overlap
    # The first one has docked, so the second one moves up.
    assert robot_at(run, "robot-2", 1.45)["place"][0] == WAIT_X


def test_station_colors_and_counters():
    run = example()
    assert [station_at(run, "A", now) for now in (0.5, 1.5, 2.5)] == [
        "READY", "TRANSFER", "BLOCKED"
    ]
    assert orders_at(run, 0.5) == {"waiting": [3], "complete": 0, "twice": 0}
    assert orders_at(run, 2.5) == {"waiting": [3], "complete": 1, "twice": 0}
    # The counter must really be able to show a double delivery.
    run["received"].append({"time": 4.5, "station": "A", "order": 1})
    assert orders_at(run, 4.4)["twice"] == 0
    assert orders_at(run, 5)["twice"] == 1


def test_a_frame_can_be_drawn():
    pytest.importorskip("PIL")
    run = example()
    pictures = [draw_frame(run, now).tobytes() for now in (0, 1.9)]
    assert pictures[0] != pictures[1]


def test_the_colors_with_a_meaning_survive_in_the_gif(tmp_path):
    image = pytest.importorskip("PIL.Image")
    color = pytest.importorskip("PIL.ImageColor")
    draw(example(), tmp_path / "demo.gif")
    with image.open(tmp_path / "demo.gif") as gif:
        found = set()
        for frame in range(gif.n_frames):
            gif.seek(frame)
            found |= {rgb for _, rgb in gif.convert("RGB").getcolors(99999)}
    assert {color.getrgb(c) for c in (GREEN, ORANGE, RED, *ROBOTS[:2])} <= found
