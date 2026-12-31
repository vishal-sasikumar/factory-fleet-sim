"""Demo: simulated robots share two simulated stations and a database."""

import argparse
import asyncio
from pathlib import Path

from fleet_sim.cpp_robot import DRIVER
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.manager import MAX_ROBOTS, FleetManager
from fleet_sim.station import Station

DEMO_FILE = Path("demo.db")  # made new on every run

# Order ID, quantity, station. Station Z does not exist, on purpose.
DEMO_ORDERS = [
    (101, 5, "A"),
    (102, 8, "A"),
    (103, 3, "B"),
    (104, 12, "A"),
    (105, 7, "Z"),
    (106, 20, "B"),
    (107, 1, "A"),
    (108, 9, "B"),
]


def print_results(database: Database) -> None:
    print("order  station  robot    status    delivered  waited for turn")
    for row in database.get_orders():
        stages = {
            stage["stage"]: stage["seconds"]
            for stage in database.get_stages(row["order_id"])
        }
        waited = f"{stages['WAIT_TURN']:.2f} s" if stages else "-"
        print(
            f"{row['order_id']:<7}{row['station']:<9}{row['robot']:<9}"
            f"{row['status']:<10}{row['delivered']:<11}{waited}"
        )
        if row["failure_reason"]:
            print(f"       reason: {row['failure_reason']}")


async def main(
    robot_count: int, bad_station: bool, cpp_driver: Path | None
) -> None:
    DEMO_FILE.unlink(missing_ok=True)
    database = Database(str(DEMO_FILE))
    for order_id, quantity, station in DEMO_ORDERS:
        database.add_order(order_id, quantity, station)

    driver = "C++" if cpp_driver else "Python"
    print(f"[simulated] {robot_count} robot(s), 2 stations, "
          f"{len(DEMO_ORDERS)} orders, {driver} driver")
    count_error = -1 if bad_station else 0
    station_b = Station(port=0, count_error=count_error)
    async with Station(port=0) as a, station_b as b:
        docks = [Dock("A", a.port), Dock("B", b.port)]
        await FleetManager(
            database, docks, robot_count, cpp_driver=cpp_driver
        ).run_all()
    print_results(database)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--robots",
        type=int,
        default=3,
        choices=range(1, MAX_ROBOTS + 1),
        help="how many robots to simulate (default: 3)",
    )
    parser.add_argument(
        "--bad-station",
        action="store_true",
        help="make station B count one part too few",
    )
    parser.add_argument(
        "--driver",
        choices=("python", "cpp"),
        default="python",
        help="which driver talks to the stations",
    )
    options = parser.parse_args()
    use_cpp = options.driver == "cpp"
    if use_cpp and not DRIVER.exists():
        parser.error("build the C++ driver first, see the README")
    asyncio.run(
        main(
            options.robots,
            options.bad_station,
            DRIVER if use_cpp else None,
        )
    )
