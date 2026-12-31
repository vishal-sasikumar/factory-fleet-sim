"""Runs one simulated station until it is told to stop."""

import argparse
import asyncio
import signal

from fleet_sim.station import Station

FREE_LIMIT = 10.0  # seconds to wait for a docked robot before stopping


async def main(name: str, host: str, port: int, transfer_time: float) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)

    async with Station(host, port, transfer_time) as station:
        print(f"[simulated] station {name}: port {station.port}", flush=True)
        await stop.wait()
        # Let a docked robot finish and leave first.
        if not await station.wait_until_undocked(FREE_LIMIT):
            print(f"[simulated] station {name}: still docked", flush=True)
    print(f"[simulated] station {name}: stopped", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5020)
    parser.add_argument("--transfer-time", type=float, default=0.5)
    options = parser.parse_args()
    asyncio.run(
        main(options.name, options.host, options.port, options.transfer_time)
    )
