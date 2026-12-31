"""Calculates the best possible results, before anything is measured.

Both predictions assume software that needs no time at all:

  limit    Nobody ever waits for a turn. No system can be faster.
  waiting  The same orders as in the benchmark. Robots take the oldest order
           and wait in line if its station is busy.
"""

import heapq
import json
from math import ceil
from pathlib import Path
from statistics import mean

from benchmark.settings import (
    DRIVE_TIME,
    ORDER_COUNT,
    ORDER_SEEDS,
    ROBOT_COUNTS,
    STATIONS,
    TRANSFER_TIME,
    make_orders,
)

RESULT = Path(__file__).parent / "predictions.json"


def limit_seconds(robots: int) -> tuple[float, float]:
    """The shortest time for all orders, for the robots and the stations."""
    rounds = ceil(ORDER_COUNT / robots)
    for_robots = rounds * (DRIVE_TIME + TRANSFER_TIME)
    for_stations = DRIVE_TIME + ORDER_COUNT / len(STATIONS) * TRANSFER_TIME
    return for_robots, for_stations


def with_waiting(robots: int, seed: int) -> tuple[float, float]:
    """Return the total time and the share of robot time spent waiting."""
    robot_free = [0.0] * robots
    station_free = dict.fromkeys(STATIONS, 0.0)
    waited = 0.0
    for _, _, station in make_orders(seed):
        # The robot that is free first takes the oldest order.
        arrives = heapq.heappop(robot_free) + DRIVE_TIME
        starts = max(arrives, station_free[station])
        waited += starts - arrives
        station_free[station] = starts + TRANSFER_TIME
        heapq.heappush(robot_free, station_free[station])
    working = ORDER_COUNT * (DRIVE_TIME + TRANSFER_TIME)
    return max(robot_free), waited / (waited + working)


def predict() -> list[dict]:
    rows = []
    for robots in ROBOT_COUNTS:
        for_robots, for_stations = limit_seconds(robots)
        runs = [with_waiting(robots, seed) for seed in ORDER_SEEDS]
        rows.append(
            {
                "robots": robots,
                "robot_limit": per_minute(for_robots),
                "station_limit": per_minute(for_stations),
                "limit": per_minute(max(for_robots, for_stations)),
                "with_waiting": mean(per_minute(time) for time, _ in runs),
                "waiting_share": mean(share for _, share in runs),
            }
        )
    return rows


def per_minute(seconds: float) -> float:
    return ORDER_COUNT / seconds * 60


if __name__ == "__main__":
    rows = predict()
    RESULT.write_text(json.dumps(rows, indent=2) + "\n")
    print("Predicted orders per minute (simulated, software needs no time)\n")
    print("robots  robot limit  station limit  best possible  with waiting"
          "  robots waiting")
    for row in rows:
        print(
            f"{row['robots']:>6}{row['robot_limit']:>13.0f}"
            f"{row['station_limit']:>15.0f}{row['limit']:>15.0f}"
            f"{row['with_waiting']:>14.0f}{row['waiting_share']:>15.0%}"
        )
