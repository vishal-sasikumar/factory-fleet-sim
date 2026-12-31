"""A robot whose handoff is done by the C++ driver program."""

import asyncio
from collections import deque
from contextlib import suppress
from pathlib import Path

from fleet_sim.docks import Dock
from fleet_sim.handoff import Delivered, Handoff, Stage, StationMemory
from fleet_sim.robot import HandoffError, HandoffLost, Robot

DRIVER = Path(__file__).parents[2] / "cpp" / "build" / "station_driver"
SPARE_TIME = 2.0  # seconds, added to the driver's own time limits


class DriverCrashed(HandoffLost):
    """The driver program ended or got stuck in the middle of a handoff."""


class CppRobot(Robot):
    """Drives and waits for its turn in Python, then starts the driver.

    The driver asks before it docks. It gets its answer only after "unknown"
    has been saved in the database.
    """

    def __init__(self, *args, driver: Path = DRIVER, **settings) -> None:
        super().__init__(*args, **settings)
        self.driver = driver
        self.process: asyncio.subprocess.Process | None = None

    async def _visit(self, dock: Dock, handoff: Handoff, save_docking):
        self.process = await asyncio.create_subprocess_exec(
            str(self.driver),
            *self._arguments(dock, handoff),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,  # Ctrl+C must not kill it while docked
        )
        # Always read the logs, or a full pipe would block the driver.
        logs = deque(maxlen=20)
        log_reader = asyncio.create_task(self._read_logs(logs))
        try:
            async with asyncio.timeout(self.limits.longest_visit + SPARE_TIME):
                finished = await self._talk(handoff, save_docking)
            problem = None if finished else "driver stopped"
        except TimeoutError:
            self.process.kill()
            problem = "driver got stuck"
        except ValueError as error:
            self.process.kill()
            problem = f"driver said something wrong: {error}"
        finally:
            await self._end_process()
            await log_reader
        if problem is not None:
            if logs:
                problem += f" ({logs[-1]})"
            raise DriverCrashed(problem, handoff)

    def _arguments(self, dock: Dock, handoff: Handoff) -> list[str]:
        limits = self.limits
        seconds = {
            "--wait-ready": limits.wait_ready,
            "--docked": limits.docked,
            "--transfer": limits.transfer,
            "--undocking": limits.undocking,
            "--request": limits.request,
            # The driver must wait longer than the save may take.
            "--dock-answer": limits.save + 1.0,
        }
        arguments = [
            "--host", dock.host,
            "--port", str(dock.port),
            "--order", str(handoff.order_id),
            "--quantity", str(handoff.quantity),
        ]
        for name, value in seconds.items():
            arguments += [name, str(round(value * 1000))]
        return arguments

    async def _talk(self, handoff: Handoff, save_docking) -> bool:
        """Listen until the driver says END. Return False if it never does."""
        while line := (await self.process.stdout.readline()).decode():
            word, _, rest = line.strip().partition(" ")
            if word == "STAGE":
                handoff.move_to(Stage(rest))
            elif word == "READY":
                handoff.memory_before = _parse_memory(rest)
                try:
                    await self._save_before_docking(save_docking, handoff)
                except HandoffError as error:
                    # We never say DOCK, so the driver leaves.
                    handoff.record_failure(str(error))
                    handoff.finish()
                    return True
                # From here on, the driver may dock at any moment.
                handoff.delivered = Delivered.UNKNOWN
                await self._say("DOCK")
            elif word == "FAILURE":
                handoff.record_failure(rest)
            elif word == "RESULTS":
                order_id, quantity = map(int, rest.split())
                handoff.record_results(order_id, quantity)
            elif word == "MEMORY":
                handoff.record_memory(_parse_memory(rest))
            elif word == "END":
                if handoff.stage is Stage.WAIT_READY:
                    handoff.delivered = Delivered.NO  # it never docked
                handoff.finish()
                return True
            else:
                raise ValueError(f"unknown line {line.strip()!r}")
        return False

    async def _say(self, line: str) -> None:
        with suppress(BrokenPipeError, ConnectionResetError):
            self.process.stdin.write(f"{line}\n".encode())
            await self.process.stdin.drain()

    async def _read_logs(self, logs: deque) -> None:
        async for line in self.process.stderr:
            logs.append(line.decode(errors="replace").strip()[:200])

    async def _end_process(self) -> None:
        """Make sure the driver is gone before the station key is released."""
        if not self.powered and self.process.returncode is None:
            self.process.kill()  # the robot lost its power
        # Closing its input tells the driver to undock and leave.
        self.process.stdin.close()
        try:
            async with asyncio.timeout(self.limits.undocking + SPARE_TIME):
                await self.process.wait()
        except TimeoutError:
            self.process.kill()
            await self.process.wait()


def _parse_memory(text: str) -> StationMemory:
    boot_id, count, order_id, quantity = map(int, text.split())
    return StationMemory(boot_id, count, order_id, quantity)
