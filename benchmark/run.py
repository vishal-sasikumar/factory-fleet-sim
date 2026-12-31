"""Runs the benchmark and saves the raw data of every run.

  PYTHONPATH=src python -m benchmark.run --trial    a short trial
  PYTHONPATH=src python -m benchmark.run            the full benchmark

Every run is saved as soon as it finishes. Start the same command again to
go on after an interruption.
"""

import argparse
import asyncio
import contextlib
import io
import json
import logging
import os
import platform
import random
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from pymodbus.client import AsyncModbusTcpClient

from benchmark.settings import (
    FAULT_ROBOTS,
    FAULTS,
    OPERATOR_TIME,
    ORDER_COUNT,
    ORDER_SEEDS,
    ROBOT_COUNTS,
    SHUFFLE_SEED,
    STATIONS,
    make_orders,
)
from fleet_sim import registers as reg
from fleet_sim.database import Database
from fleet_sim.operator_cli import OperatorError, reset_station

# Stations are killed on purpose here, so failed requests are normal.
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)

ROOT = Path(__file__).parent.parent
RELEASE = ROOT / "build" / "release"
DRIVER = RELEASE / "station_driver"
TRIAL_ORDERS = 24
TIME_LIMIT = 900  # seconds. A run that takes longer is saved as it is.
MAX_REPEATS = 3
PAUSE_LIMIT = 2.0  # seconds. A longer gap means the computer was asleep.


# ---------------------------------------------------------------- the plan


def make_plan(trial: bool) -> list[dict]:
    """All runs. In every repeat, the setups come in a different order."""
    setups = [
        {"experiment": "A", "robots": robots, "driver": driver, "faults": []}
        for robots in ((1, 3, 5) if trial else ROBOT_COUNTS)
        for driver in ("python", "cpp")
    ]
    kinds = [list(FAULTS)] if trial else [
        *([kind] for kind in FAULTS), list(FAULTS)
    ]
    setups += [
        {
            "experiment": "B",
            "robots": FAULT_ROBOTS,
            "driver": "cpp",
            "faults": kind,
        }
        for kind in kinds
    ]
    chance = random.Random(SHUFFLE_SEED)
    plan = []
    for seed in ORDER_SEEDS[:1] if trial else ORDER_SEEDS:
        for setup in chance.sample(setups, len(setups)):
            faults = "+".join(setup["faults"]) or "none"
            if len(setup["faults"]) == len(FAULTS):
                faults = "all"
            name = (
                f"{setup['experiment']}-{setup['robots']}robots-"
                f"{setup['driver']}-{faults}-seed{seed}"
            )
            plan.append(
                {
                    **setup,
                    "name": name,
                    "seed": seed,
                    "orders_count": TRIAL_ORDERS if trial else ORDER_COUNT,
                }
            )
    return plan


def fault_times(kinds: list[str], seed: int) -> list[tuple[float, str, int]]:
    """Return (seconds after the start, fault, random number), sorted."""
    result = []
    for kind in kinds:
        chance = random.Random(f"{kind}-{seed}")
        moment = 0.0
        while (moment := moment + chance.expovariate(1 / FAULTS[kind])) < (
            TIME_LIMIT
        ):
            result.append((moment, kind, chance.randrange(1000)))
    return sorted(result)


# ----------------------------------------------------------------- one run


class Run:
    """Starts the stations and the fleet, and watches until all is done."""

    def __init__(self, spec: dict, folder: Path) -> None:
        self.spec = spec
        self.folder = folder
        self.database = Database(str(folder / "run.db"))
        self.stations = {}
        self.ports = {}
        self.fleet = None
        self.stopping = False
        self.unexpected_restarts = 0
        self.faults = []
        self.answers = []  # what the operator did, and when
        self.blocked = []  # when a station waited for the operator
        self.blocked_since = {}
        self.longest_gap = 0.0

    async def start_station(self, name: str) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "benchmark.station_run",
            str(self.ports.get(name, 0)), str(self.log(name)),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            cwd=ROOT, env=environment(),
        )
        self.ports[name] = int(await process.stdout.readline())
        self.stations[name] = process

    def log(self, name: str) -> Path:
        return self.folder / f"station_{name}.log"

    async def start_fleet(self) -> None:
        driver = "python" if self.spec["driver"] == "python" else str(DRIVER)
        self.fleet = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "benchmark.fleet_run",
            self.database.path, str(self.folder / "events.log"), driver,
            str(self.spec["robots"]),
            *(str(self.ports[name]) for name in STATIONS),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=(self.folder / "fleet_errors.log").open("a"),
            cwd=ROOT, env=environment(),
        )

    async def execute(self) -> dict:
        for order in make_orders(self.spec["seed"], self.spec["orders_count"]):
            self.database.add_order(*order)
        for name in STATIONS:
            await self.start_station(name)
        started = time.monotonic()
        await self.start_fleet()
        helpers = [
            asyncio.create_task(self.keep_fleet_running()),
            asyncio.create_task(self.watch_clock()),
        ]
        if self.spec["faults"]:
            helpers.append(asyncio.create_task(self.cause_faults(started)))
            helpers.append(asyncio.create_task(self.watch_stations()))
            helpers.append(asyncio.create_task(self.operate()))
        try:
            finished = await self.wait_until_done(started, helpers)
        finally:
            self.stopping = True
            for helper in helpers:
                helper.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            await self.end_programs()
        return self.collect(finished)

    async def wait_until_done(self, started: float, helpers: list) -> bool:
        ended = {"COMPLETE", "FAILED"}
        if not self.spec["faults"]:
            ended.add("HELD")  # there is no operator in experiment A
        while time.monotonic() - started < TIME_LIMIT:
            for helper in helpers:
                if helper.done():
                    helper.result()  # shows an error in our own code
            orders = await asyncio.to_thread(self.database.get_orders)
            if all(order["status"] in ended for order in orders):
                return True
            await asyncio.sleep(0.2)
        return False

    async def end_programs(self) -> None:
        for process in (self.fleet, *self.stations.values()):
            if process.returncode is None:
                process.terminate()
                try:
                    async with asyncio.timeout(60):
                        await process.wait()
                except TimeoutError:
                    process.kill()
                    await process.wait()

    async def keep_fleet_running(self) -> None:
        """Start the fleet again if it ends, like Docker does."""
        while True:
            fleet = self.fleet
            await fleet.wait()
            if self.stopping:
                return
            if fleet is self.fleet:
                if not getattr(fleet, "was_killed", False):
                    self.unexpected_restarts += 1
                await self.start_fleet()

    async def watch_clock(self) -> None:
        """Find out if the computer or WSL was asleep."""
        last = (time.monotonic(), time.time())
        while True:
            await asyncio.sleep(0.25)
            now = (time.monotonic(), time.time())
            gap = max(now[0] - last[0], now[1] - last[1]) - 0.25
            self.longest_gap = max(self.longest_gap, gap)
            last = now

    async def cause_faults(self, started: float) -> None:
        for moment, kind, number in fault_times(
            self.spec["faults"], self.spec["seed"]
        ):
            await asyncio.sleep(max(0, started + moment - time.monotonic()))
            target = STATIONS[number % len(STATIONS)]
            hit = True
            if kind == "connection_cut":
                self.stations[target].send_signal(signal.SIGUSR1)
            elif kind == "station_restart":
                self.stations[target].kill()
                await self.stations[target].wait()
                await self.start_station(target)
            elif kind == "driver_crash":
                drivers = children(self.fleet.pid)
                hit = bool(drivers)  # no driver may be running right now
                if hit:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(drivers[number % len(drivers)], signal.SIGKILL)
            elif kind == "fleet_crash":
                if self.fleet.returncode is None:
                    self.fleet.was_killed = True
                    self.fleet.kill()
            self.faults.append(
                {"kind": kind, "time": time.monotonic(), "hit": hit}
            )

    async def watch_stations(self) -> None:
        """Write down how long each station is blocked.

        This does not wait for the operator, who may be busy elsewhere.
        """
        while True:
            for name in STATIONS:
                self.note_blocked(
                    name, await self.is_blocked(name), time.monotonic()
                )
            await asyncio.sleep(0.1)

    def note_blocked(self, name: str, blocked: bool, now: float) -> None:
        if blocked:
            self.blocked_since.setdefault(name, now)
        elif name in self.blocked_since:
            self.blocked.append(
                {
                    "station": name,
                    "from": self.blocked_since.pop(name),
                    "to": now,
                }
            )

    async def operate(self) -> None:
        """A simulated operator. One job at a time, 5 s for each."""
        while True:
            for name in STATIONS:
                if name in self.blocked_since:
                    await asyncio.sleep(OPERATOR_TIME)
                    with contextlib.suppress(OperatorError):
                        with contextlib.redirect_stdout(io.StringIO()):
                            await reset_station(
                                self.database, name, self.ports[name]
                            )
                    # The watcher must see the change before we look again.
                    await asyncio.sleep(0.5)
            orders = await asyncio.to_thread(self.database.get_orders)
            for order in orders:
                if order["status"] == "HELD":
                    await asyncio.sleep(OPERATOR_TIME)
                    # The operator looks at the parts, not at the robots.
                    arrived = order["order_id"] in {
                        entry["order_id"]
                        for entry in read_lines(self.log(order["station"]))
                    }
                    await asyncio.to_thread(
                        self.database.answer_held, order["order_id"], arrived
                    )
                    self.answers.append(
                        {
                            "order": order["order_id"],
                            "delivered": arrived,
                            "time": time.monotonic(),
                        }
                    )
            await asyncio.sleep(0.2)

    async def is_blocked(self, name: str) -> bool:
        client = AsyncModbusTcpClient(
            "127.0.0.1", port=self.ports[name], timeout=1, retries=0,
            reconnect_delay=0,
        )
        try:
            if not await client.connect():
                return False
            bits = await client.read_discrete_inputs(reg.DI_FAULT)
            return not bits.isError() and bits.bits[0]
        except Exception:
            return False  # it is restarting right now
        finally:
            client.close()

    def collect(self, finished: bool) -> dict:
        """All the raw data of this run."""
        orders = []
        for row in self.database.get_orders():
            attempts = self.database.get_attempts(row["order_id"])
            orders.append(
                {
                    "order": row["order_id"],
                    "station": row["station"],
                    "quantity": row["quantity"],
                    "status": row["status"],
                    "problems": [a["problem"] for a in attempts],
                    "stages": {
                        stage["stage"]: round(stage["seconds"], 6)
                        for stage in self.database.get_stages(row["order_id"])
                    },
                }
            )
        reason = None
        if self.longest_gap > PAUSE_LIMIT:
            reason = f"the computer paused for {self.longest_gap:.1f} s"
        return {
            "valid": reason is None,
            "invalid_reason": reason,
            "finished": finished,
            "orders": orders,
            "events": read_lines(self.folder / "events.log"),
            "station_logs": {
                name: read_lines(self.log(name)) for name in STATIONS
            },
            "fault_events": self.faults,
            "answers": self.answers,
            "blocked": self.blocked,
            "operator_actions": [
                action["action"]
                for action in self.database.get_operator_actions()
            ],
            "unexpected_restarts": self.unexpected_restarts,
            "fleet_errors": (self.folder / "fleet_errors.log")
            .read_text()[-2000:],
            "longest_gap": round(self.longest_gap, 3),
        }


def read_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    # A killed program may leave half a line at the end.
    lines = path.read_text().split("\n")[:-1]
    return [json.loads(line) for line in lines]


def children(process_id: int) -> list[int]:
    path = Path(f"/proc/{process_id}/task/{process_id}/children")
    return [int(child) for child in path.read_text().split()] if (
        path.exists()
    ) else []


def environment() -> dict:
    return {**os.environ, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT}"}


# ------------------------------------------------------------ all the runs


def git(*arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=ROOT, check=True, capture_output=True,
        text=True,
    ).stdout.strip()


def code_version() -> str:
    """Changes if any code or setting changes, but not if results do."""
    parts = [git("rev-parse", f"HEAD:{name}")
             for name in ("src", "cpp", "benchmark")]
    return "-".join(part[:10] for part in parts)


def describe_computer() -> dict:
    model = "unknown"
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        if line.startswith("model name"):
            model = line.split(":", 1)[1].strip()
            break
    return {
        "processor": model,
        "cores": os.cpu_count(),
        "system": platform.platform(),
        "python": platform.python_version(),
    }


def build_driver() -> None:
    """A fast build, without the sanitizers and the tests."""
    for command in (
        ["cmake", "-S", "cpp", "-B", str(RELEASE), "-DBUILD_TESTS=OFF",
         "-DSANITIZE=OFF", "-DCMAKE_BUILD_TYPE=Release"],
        ["cmake", "--build", str(RELEASE)],
    ):
        subprocess.run(command, cwd=ROOT, check=True, capture_output=True)


def save(path: Path, data: dict) -> None:
    """Write the whole file or nothing, even if the power goes out."""
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as file:
        json.dump(data, file, separators=(",", ":"))
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def next_step(folder: Path, name: str) -> tuple[bool, int]:
    """Return (already done, number of the next try)."""
    tries = sorted(folder.glob(f"{name}.try*.json"))
    done = any(json.loads(path.read_text())["valid"] for path in tries)
    return done, len(tries) + 1


def check_version(folder: Path, version: str) -> None:
    """Going on with different code would mix two different programs."""
    for path in folder.glob("*.json"):
        run = json.loads(path.read_text())
        if run["valid"] and run["code_version"] != version:
            sys.exit(f"{folder} has results of different code.\n"
                     "Move that folder away to start again.")


def save_one_run(folder: Path, spec: dict, version: str, title: str) -> dict:
    _, attempt = next_step(folder, spec["name"])
    path = folder / f"{spec['name']}.try{attempt}.json"
    about = {
        **spec,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": git("rev-parse", "HEAD"),
        "code_version": version,
        "computer": describe_computer(),
        "load_before": os.getloadavg()[0],
    }
    # If we never come back, this stays as an invalid run.
    save(path, {**about, "valid": False, "invalid_reason": "interrupted"})
    print(f"{title}: running", flush=True)
    with tempfile.TemporaryDirectory() as temporary:
        data = asyncio.run(Run(spec, Path(temporary)).execute())
    save(path, {**about, **data})
    return data


def main(trial: bool) -> None:
    folder = ROOT / "results" / ("trial" if trial else "full")
    folder.mkdir(parents=True, exist_ok=True)
    changes = git("status", "--porcelain", "--", "src", "cpp", "benchmark")
    if changes and not trial:
        sys.exit(f"Commit these changes first, so the code is frozen:\n"
                 f"{changes}")
    left_over = subprocess.run(
        ["pgrep", "-f", "benchmark.(station|fleet)_run"], capture_output=True
    ).stdout
    if left_over:
        sys.exit("Programs of an old run are still working and would disturb"
                 " this one.\nStop them with: pkill -f benchmark.")
    version = code_version() + ("-changed" if changes else "")
    check_version(folder, version)
    build_driver()
    plan = make_plan(trial)
    for number, spec in enumerate(plan, 1):
        title = f"[simulated] {number}/{len(plan)} {spec['name']}"
        if next_step(folder, spec["name"])[0]:
            print(f"{title}: already done", flush=True)
            continue
        # An invalid run is saved, and then repeated with the same seed.
        for _ in range(MAX_REPEATS):
            data = save_one_run(folder, spec, version, title)
            if data["valid"]:
                break
            print(f"{title}: INVALID, {data['invalid_reason']}", flush=True)
        else:
            sys.exit("Too many invalid runs. Is the computer going to sleep?")
    print("All runs are done.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", action="store_true")
    try:
        main(parser.parse_args().trial)
    except KeyboardInterrupt:
        sys.exit("\nStopped. Start the same command again to go on.")
