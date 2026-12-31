"""Tests for the C++ driver program, against a real simulated station."""

import asyncio
from pathlib import Path

import pytest

from fleet_sim import registers as reg
from fleet_sim.station import Station

DRIVER = Path(__file__).parent.parent / "cpp" / "build" / "station_driver"

pytestmark = pytest.mark.skipif(
    not DRIVER.exists(), reason="build the C++ driver first"
)

LIMITS = [
    "--wait-ready", "300", "--docked", "300", "--transfer", "400",
    "--undocking", "300", "--request", "100", "--dock-answer", "300",
]


class Driver:
    """Runs the driver and talks to it, one line at a time."""

    def __init__(self, process):
        self.process = process
        self.heard = []

    @classmethod
    async def start(cls, port, order_id=1, quantity=5, more=()):
        return cls(
            await asyncio.create_subprocess_exec(
                str(DRIVER),
                "--host", "127.0.0.1", "--port", str(port),
                "--order", str(order_id), "--quantity", str(quantity),
                *LIMITS, *more,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
        )

    async def hear(self):
        async with asyncio.timeout(3):
            line = (await self.process.stdout.readline()).decode().strip()
        if line:
            self.heard.append(line)
        return line

    async def hear_until(self, start):
        while line := await self.hear():
            if line.startswith(start):
                return line
        raise AssertionError(f"never heard {start}, only {self.heard}")

    async def say(self, line):
        self.process.stdin.write(f"{line}\n".encode())
        await self.process.stdin.drain()

    async def finish(self):
        """Hear the rest, and return the exit code."""
        while await self.hear():
            pass
        async with asyncio.timeout(3):
            return await self.process.wait()


async def was_docked(station):
    """A station that was never docked has never seen an order."""
    return await station._is_docked() or station._completed_count > 0


def test_complete_handoff():
    async def scenario():
        async with Station(port=0, transfer_time=0.05) as station:
            driver = await Driver.start(station.port, 65535, 7)
            boot_id = await station._get(4, reg.IR_BOOT_ID)
            assert await driver.hear_until("READY") == (
                f"READY {boot_id} 0 0 0"
            )
            assert not await station._is_docked()
            await driver.say("DOCK")
            assert await driver.finish() == 0
            assert driver.heard == [
                "STAGE WAIT_READY",
                f"READY {boot_id} 0 0 0",
                "STAGE DOCKED",
                "STAGE TRANSFER",
                "RESULTS 65535 7",
                "STAGE UNDOCKING",
                f"MEMORY {boot_id} 1 65535 7",
                "END",
            ]
            assert await station._get(2, reg.DI_READY)

    asyncio.run(scenario())


@pytest.mark.parametrize("answer", ["silence", "wrong word", "closed"])
def test_no_dock_without_permission(answer):
    async def scenario():
        async with Station(port=0) as station:
            driver = await Driver.start(station.port)
            await driver.hear_until("READY")
            if answer == "wrong word":
                await driver.say("DOCKING")
            if answer == "closed":
                driver.process.stdin.close()
            assert await driver.finish() == 3
            assert "STAGE DOCKED" not in driver.heard
            assert "END" not in driver.heard
            assert not await was_docked(station)

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["not ready", "done on", "restarted"])
def test_station_is_checked_again_after_dock(change):
    async def scenario():
        async with Station(port=0) as station:
            driver = await Driver.start(station.port)
            await driver.hear_until("READY")
            if change == "not ready":
                await station._set_bit(reg.DI_READY, False)
            elif change == "done on":
                await station._set_bit(reg.DI_DONE, True)
            else:
                await station._set_register(reg.IR_BOOT_ID, 0)
            await driver.say("DOCK")
            assert await driver.finish() == 0
            assert driver.heard[-2:] == [
                "FAILURE station changed before docking", "END"
            ]
            assert not await was_docked(station)

    asyncio.run(scenario())


def test_driver_undocks_if_the_fleet_program_disappears():
    async def scenario():
        async with Station(port=0, transfer_time=60) as station:
            # It must leave right away, not when its time limit is reached.
            driver = await Driver.start(
                station.port, more=["--transfer", "60000"]
            )
            await driver.hear_until("READY")
            await driver.say("DOCK")
            await driver.hear_until("STAGE TRANSFER")
            driver.process.stdin.close()
            driver.process._transport.get_pipe_transport(1).close()
            async with asyncio.timeout(3):
                assert await driver.process.wait() == 0
            assert not await station._is_docked()
            assert await station._get(2, reg.DI_READY)
            assert not await station._get(2, reg.DI_FAULT)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--host", "127.0.0.1", "--port", "5020", "--order", "1"],
        ["--host", "h", "--port", "1", "--order", "0", "--quantity", "5"],
        ["--host", "h", "--port", "1", "--order", "1", "--quantity", "65536"],
        ["--host", "h", "--port", "1x", "--order", "1", "--quantity", "5"],
        ["--host", "h", "--port", "1", "--order", "1", "--quantity"],
        ["--color", "red"],
    ],
)
def test_wrong_arguments_are_refused(arguments):
    async def scenario():
        process = await asyncio.create_subprocess_exec(
            str(DRIVER), *arguments,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        output, errors = await process.communicate()
        assert process.returncode == 2
        assert output == b""
        assert errors.startswith(b"error: ")

    asyncio.run(scenario())
