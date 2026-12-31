"""The chosen settings and the orders. Nothing here is measured."""

import random

DRIVE_TIME = 0.5  # seconds a simulated robot drives
TRANSFER_TIME = 0.5  # seconds a simulated station needs for the parts
STATIONS = ("A", "B")
ORDER_COUNT = 120  # can be shared equally by 1, 2, 3, 4 and 5 robots
ROBOT_COUNTS = (1, 2, 3, 4, 5)
# One seed for every repeat. All setups get the same orders.
ORDER_SEEDS = (101, 102, 103, 104, 105)


def make_orders(seed: int) -> list[tuple[int, int, str]]:
    """Return (order ID, quantity, station), mixed but half for each station."""
    chance = random.Random(seed)
    stations = list(STATIONS) * (ORDER_COUNT // len(STATIONS))
    chance.shuffle(stations)
    return [
        (order_id, chance.randint(1, 100), station)
        for order_id, station in enumerate(stations, 1)
    ]
