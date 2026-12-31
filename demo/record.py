"""Records one short simulated run, to draw it later.

  PYTHONPATH=src python -m demo.record

Every time in the recording is measured while the real program runs. One
driver is killed on purpose, to show the recovery.
"""

import asyncio
import contextlib
import io
import json
import tempfile
import time
from pathlib import Path

from fleet_sim import registers as reg
from fleet_sim.cpp_robot import DRIVER
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.handoff import TimeLimits
from fleet_sim.manager import FleetManager
from fleet_sim.operator_cli import reset_station
from fleet_sim.robot import HandoffLost
from fleet_sim.station import Station

RECORDING = Path(__file__).parent / "recording.json"

# Chosen, not measured. Slower than in the benchmark, so people can follow.
DRIVE_TIME = 1.2
TRANSFER_TIME = 1.0
OPERATOR_TIME = 2.0
ROBOTS = 3
STATIONS = "ABABBAABABAB"  # the station of order 1, 2, 3, ...
CRASH_ORDER = 4  # its driver is killed in the middle of the transfer


class Recorder:
    def __init__(self) -> None:
        self.start = time.monotonic()
        self.trips = []  # every try of every order
        self.lights = []  # when a station changed its lights
        self.saved = []  # when the database got a new status
        self.received = []  # the stations' own lists
        self.notes = []  # what the operator and the fault did
        self.lost = set()  # orders whose robot could not tell the result
        self.busy = {}  # which robot has which order right now

    def now(self) -> float:
        return round(time.monotonic() - self.start, 3)

    def restart_clock(self) -> None:
        """The robots start now. Before this, the stations only started up."""
        self.start = time.monotonic()
        self.lights.clear()

    def note(self, text: str) -> None:
        self.notes.append({"time": self.now(), "text": text})

    def add_trip(self, robot, station, handoff, lost: bool) -> None:
        if lost:
            self.lost.add(handoff.order_id)
        self.trips.append(
            {
                "robot": robot,
                "order": handoff.order_id,
                "station": station,
                "stages": [
                    [stage.value, round(moment - self.start, 3)]
                    for stage, moment in handoff.history
                ],
                "end": self.now(),
                "lost": lost,
            }
        )


class RecordingDatabase(Database):
    def __init__(self, path: str, recorder: Recorder) -> None:
        super().__init__(path)
        self.recorder = recorder

    def save_result(self, order, problem, durations) -> None:
        super().save_result(order, problem, durations)
        self.recorder.saved.append(
            {
                "time": self.recorder.now(),
                "order": order.order_id,
                "status": order.status.value,
            }
        )
        if order.order_id in self.recorder.lost:
            self.recorder.lost.remove(order.order_id)
            answer = {
                "COMPLETE": "the parts arrived, so they are not sent again",
                "NEW": "the parts did not arrive, so it tries again",
            }.get(order.status.value, "nobody knows, so an operator checks")
            self.recorder.note(
                f"The fleet asks the station about order {order.order_id}: "
                f"{answer}"
            )


class RecordingStation(Station):
    def __init__(self, name, recorder: Recorder, **settings) -> None:
        super().__init__(port=0, **settings)
        self.name = name
        self.recorder = recorder
        self.crash_order = None

    async def _transfer(self) -> bool:
        order_id = await self._get(3, reg.HR_ORDER_ID)
        if order_id == self.crash_order:
            self.crash_order = None  # only once
            loop = asyncio.get_running_loop()
            loop.call_later(self.transfer_time / 2, self._crash, order_id)
        return await super()._transfer()

    def _crash(self, order_id: int) -> None:
        robot = self.recorder.busy[order_id]
        robot.process.kill()
        self.recorder.note(
            f"Fault: the driver of {robot.name} is killed during "
            f"order {order_id}"
        )

    def _write_log(self, order_id: int, quantity: int) -> None:
        super()._write_log(order_id, quantity)
        self.recorder.received.append(
            {
                "time": self.recorder.now(),
                "station": self.name,
                "order": order_id,
            }
        )

    async def _set_bit(self, address, value) -> None:
        await super()._set_bit(address, value)
        names = {reg.DI_READY: "ready", reg.DI_FAULT: "blocked"}
        if address in names:
            self.recorder.lights.append(
                {
                    "time": self.recorder.now(),
                    "station": self.name,
                    "light": names[address],
                    "on": bool(value),
                }
            )


def record_trips(robot, recorder: Recorder) -> None:
    """Write down every trip of this robot."""
    deliver = robot.deliver

    async def deliver_and_record(order_id, quantity, dock, save_docking):
        recorder.busy[order_id] = robot
        try:
            handoff = await deliver(order_id, quantity, dock, save_docking)
        except HandoffLost as lost:
            recorder.add_trip(robot.name, dock.name, lost.handoff, True)
            raise
        recorder.add_trip(robot.name, dock.name, handoff, False)
        return handoff

    robot.deliver = deliver_and_record


async def operator(database, stations, recorder, work_time: float) -> None:
    """Resets a blocked station, a moment after it is blocked."""
    while True:
        for station in stations:
            if await station._get(2, reg.DI_FAULT):
                recorder.note(f"Station {station.name} is blocked. The "
                              "operator checks the dock")
                await asyncio.sleep(work_time)
                with contextlib.redirect_stdout(io.StringIO()):
                    await reset_station(database, station.name, station.port)
                recorder.note(f"The operator resets station {station.name}")
        await asyncio.sleep(0.05)


async def record(
    drive_time: float = DRIVE_TIME,
    transfer_time: float = TRANSFER_TIME,
    operator_time: float = OPERATOR_TIME,
) -> dict:
    recorder = Recorder()
    with tempfile.TemporaryDirectory() as folder:
        database = RecordingDatabase(str(Path(folder, "demo.db")), recorder)
        for number, station in enumerate(STATIONS, 1):
            database.add_order(number, 5, station)
        async with (
            RecordingStation(
                "A", recorder, transfer_time=transfer_time
            ) as station_a,
            RecordingStation(
                "B", recorder, transfer_time=transfer_time
            ) as station_b,
        ):
            stations = [station_a, station_b]
            for station in stations:
                station.crash_order = CRASH_ORDER
            fleet = FleetManager(
                database,
                [Dock(station.name, station.port) for station in stations],
                ROBOTS,
                drive_time,
                TimeLimits(),
                cpp_driver=DRIVER,
            )
            for robot in fleet.robots:
                record_trips(robot, recorder)
            on_duty = asyncio.create_task(
                operator(database, stations, recorder, operator_time)
            )
            recorder.restart_clock()
            await fleet.run_all()
            on_duty.cancel()
            end = recorder.now()
    return {
        "simulated": True,
        "chosen_seconds": {
            "drive": drive_time,
            "transfer": transfer_time,
            "operator": operator_time,
        },
        "robots": [robot.name for robot in fleet.robots],
        "orders": [
            {"order": number, "station": station}
            for number, station in enumerate(STATIONS, 1)
        ],
        "end": end,
        "trips": sorted(recorder.trips, key=lambda t: t["stages"][0][1]),
        "lights": recorder.lights,
        "saved": recorder.saved,
        "received": recorder.received,
        "notes": recorder.notes,
    }


if __name__ == "__main__":
    if not DRIVER.exists():
        raise SystemExit("Build the C++ driver first. See the README.")
    recording = asyncio.run(record())
    RECORDING.write_text(json.dumps(recording, indent=1) + "\n")
    orders = {entry["order"] for entry in recording["received"]}
    print(f"[simulated] {recording['end']:.1f} s recorded, "
          f"{len(recording['received'])} deliveries of {len(orders)} orders")
