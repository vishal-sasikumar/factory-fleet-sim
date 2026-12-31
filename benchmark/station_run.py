"""One station for the benchmark. SIGUSR1 cuts all its connections."""

import asyncio
import signal
import sys
from pathlib import Path

from benchmark.settings import TRANSFER_TIME
from fleet_sim.station import Station


async def main(port: int, log: str) -> None:
    stop = asyncio.Event()
    async with Station(
        port=port, transfer_time=TRANSFER_TIME, transfer_log=Path(log)
    ) as station:

        def cut_connections() -> None:
            for item in list(station._server.active_connections.values()):
                item.close()

        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGUSR1, cut_connections)
        loop.add_signal_handler(signal.SIGTERM, stop.set)
        print(station.port, flush=True)
        await stop.wait()


asyncio.run(main(int(sys.argv[1]), sys.argv[2]))
