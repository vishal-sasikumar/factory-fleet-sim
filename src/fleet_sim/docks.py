"""Docks: where to find each station, and whose turn it is."""

import asyncio


class Dock:
    """A station's address, plus the key a robot must hold to use it.

    asyncio.Lock hands the key out first come, first served. It only works
    while all the robots run in the same program.
    """

    def __init__(self, name: str, port: int, host: str = "127.0.0.1") -> None:
        self.name = name
        self.port = port
        self.host = host
        self.key = asyncio.Lock()
