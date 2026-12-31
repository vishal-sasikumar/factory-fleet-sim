"""The chosen settings and the orders. Nothing here is measured."""

import random

DRIVE_TIME = 0.5  # seconds a simulated robot drives
TRANSFER_TIME = 0.5  # seconds a simulated station needs for the parts
STATIONS = ("A", "B")
ORDER_COUNT = 120  # can be shared equally by 1, 2, 3, 4 and 5 robots
ROBOT_COUNTS = (1, 2, 3, 4, 5)
# One seed for every repeat. All setups get the same orders.
ORDER_SEEDS = (101, 102, 103, 104, 105)
SHUFFLE_SEED = 2026  # mixes the order of the runs

# Experiment B: how often each fault happens, on average, in seconds. The
# exact moments are random, with a seed for every run.
FAULT_ROBOTS = 3
FAULTS = {
    "connection_cut": 5.0,  # all connections of one station
    "station_restart": 10.0,  # one station is killed and started again
    "driver_crash": 10.0,  # one C++ driver is killed
    "fleet_crash": 20.0,  # the fleet program is killed and started again
}
# The simulated operator does one job at a time. This is an assumption.
OPERATOR_TIME = 5.0


def make_orders(
    seed: int, count: int = ORDER_COUNT
) -> list[tuple[int, int, str]]:
    """Return (order ID, quantity, station), mixed but half for each station."""
    chance = random.Random(seed)
    stations = list(STATIONS) * (count // len(STATIONS))
    chance.shuffle(stations)
    return [
        (order_id, chance.randint(1, 100), station)
        for order_id, station in enumerate(stations, 1)
    ]
