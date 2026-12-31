"""Runs the fleet until it is told to stop, and waits for new orders.

When it is told to stop, it takes no new orders. Every robot first finishes
its order and undocks.
"""

import argparse
import asyncio
import logging
import signal
import sys

from fleet_sim.cpp_robot import DRIVER
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.manager import MAX_ROBOTS, FleetManager


def parse_dock(text: str) -> Dock:
    """Turn "A=station-a:5020" into a dock."""
    name, _, address = text.partition("=")
    host, _, port = address.rpartition(":")
    if not name or not host or not port.isdigit():
        raise argparse.ArgumentTypeError(
            f"expected NAME=HOST:PORT, got {text!r}"
        )
    return Dock(name, int(port), host)


async def main(options: argparse.Namespace) -> None:
    fleet = FleetManager(
        Database(options.db),
        options.station,
        options.robots,
        cpp_driver=DRIVER if options.driver == "cpp" else None,
    )
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, fleet.stop)
    logging.info("[simulated] fleet: %d robot(s) started", options.robots)
    await fleet.run_all(keep_running=True)
    logging.info("[simulated] fleet: stopped, every robot has undocked")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="database file")
    parser.add_argument(
        "--station",
        type=parse_dock,
        action="append",
        required=True,
        help="NAME=HOST:PORT, once for every station",
    )
    parser.add_argument(
        "--robots", type=int, default=3, choices=range(1, MAX_ROBOTS + 1)
    )
    parser.add_argument(
        "--driver", choices=("python", "cpp"), default="python"
    )
    logging.basicConfig(
        level=logging.INFO, format="%(message)s", stream=sys.stdout
    )
    asyncio.run(main(parser.parse_args()))
