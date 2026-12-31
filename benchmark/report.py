"""Turns the raw data into tables. Every number comes from the saved runs.

  PYTHONPATH=src python -m benchmark.report --trial
  PYTHONPATH=src python -m benchmark.report
"""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median, quantiles

from benchmark.predict import predict
from benchmark.settings import (
    DRIVE_TIME,
    FAULTS,
    OPERATOR_TIME,
    TRANSFER_TIME,
)
from fleet_sim.manager import IDLE_TIME
from fleet_sim.robot import POLL_TIME
from fleet_sim.station import SCAN_TIME

RESULTS = Path(__file__).parent.parent / "results"


def percentile_95(values: list[float]) -> float:
    if len(values) == 1:
        return values[0]
    return quantiles(values, n=20, method="inclusive")[18]


def overlap(start: float, end: float, waits: list[tuple]) -> float:
    """Seconds of start..end that are covered by waits, each counted once."""
    total, position = 0.0, start
    for wait_start, wait_end in sorted(waits):
        wait_start = max(wait_start, position)
        wait_end = min(wait_end, end)
        if wait_end > wait_start:
            total += wait_end - wait_start
            position = wait_end
    return total


def check_deliveries(run: dict) -> dict:
    """Compare the stations' own logs with the database."""
    arrived = Counter(
        entry["order_id"]
        for log in run["station_logs"].values()
        for entry in log
    )
    status = {order["order"]: order["status"] for order in run["orders"]}
    return {
        "orders": len(status),
        "twice": sum(count > 1 for count in arrived.values()),
        # The database says COMPLETE, but the parts never arrived.
        "missing": sum(
            state == "COMPLETE" and not arrived[order]
            for order, state in status.items()
        ),
        # The parts arrived, but the database says FAILED.
        "not_noticed": sum(
            state == "FAILED" and arrived[order] > 0
            for order, state in status.items()
        ),
    }


def order_times(run: dict) -> dict[int, tuple[float, float]]:
    """When each COMPLETE order was first taken, and when it was finished."""
    first, last = {}, {}
    for event in run["events"]:
        order = event["order"]
        if event["event"] == "taken":
            first.setdefault(order, event["time"])
        elif event["status"] == "COMPLETE":
            last[order] = event["time"]
    for answer in run["answers"]:
        if answer["delivered"]:
            last[answer["order"]] = answer["time"]
    complete = {
        order["order"]
        for order in run["orders"]
        if order["status"] == "COMPLETE"
    }
    return {
        order: (first[order], last[order])
        for order in complete & first.keys() & last.keys()
    }


def operator_waits(run: dict) -> dict[int, list[tuple[float, float]]]:
    """For each order: when it was HELD, or its station was blocked."""
    held_since = {}
    for event in run["events"]:
        if event["event"] == "saved" and event["status"] == "HELD":
            held_since.setdefault(event["order"], []).append(event["time"])
    waits = defaultdict(list)
    for answer in run["answers"]:
        starts = held_since.get(answer["order"], [])
        before = [start for start in starts if start <= answer["time"]]
        if before:
            waits[answer["order"]].append((before[-1], answer["time"]))
    for order in run["orders"]:
        for block in run["blocked"]:
            if block["station"] == order["station"]:
                waits[order["order"]].append((block["from"], block["to"]))
    return waits


def analyse(run: dict) -> dict:
    """All the numbers of one run."""
    times = order_times(run)
    waits = operator_waits(run)
    cycles = {order: end - start for order, (start, end) in times.items()}
    without_operator = [
        cycles[order] - overlap(start, end, waits[order])
        for order, (start, end) in times.items()
    ]
    moving = {
        entry["order_id"]: entry["seconds"]
        for log in run["station_logs"].values()
        for entry in log
    }
    overheads, waiting = [], 0.0
    for order in run["orders"]:
        stages = order["stages"]
        waiting += stages.get("WAIT_TURN", 0.0)
        # Only orders that worked the first time, or the parts do not add up.
        if order["order"] in cycles and order["problems"] == [None]:
            overheads.append(
                cycles[order["order"]]
                - stages["DRIVING"]
                - stages["WAIT_TURN"]
                - moving[order["order"]]
            )
    total = (
        max(end for _, end in times.values())
        - min(start for start, _ in times.values())
    )
    return {
        "complete": len(cycles),
        "per_minute": len(cycles) / total * 60,
        "cycle_median": median(cycles.values()),
        "cycle_p95": percentile_95(list(cycles.values())),
        "cycle_median_no_operator": median(without_operator),
        "cycle_p95_no_operator": percentile_95(without_operator),
        "overhead": median(overheads) if overheads else None,
        "waiting_share": waiting / sum(cycles.values()),
        "operator_actions": len(run["operator_actions"]),
        "faults": Counter(
            fault["kind"] for fault in run["fault_events"] if fault["hit"]
        ),
        "failed": sum(o["status"] == "FAILED" for o in run["orders"]),
        "open": sum(
            o["status"] not in ("COMPLETE", "FAILED") for o in run["orders"]
        ),
        "restarts": run["unexpected_restarts"],
        **{f"check_{k}": v for k, v in check_deliveries(run).items()},
    }


def spread(values: list[float], digits: int = 0, factor: float = 1) -> str:
    """Median, with the lowest and highest value of all repeats."""
    numbers = [value * factor for value in values if value is not None]
    if not numbers:
        return "–"
    text = f"{median(numbers):.{digits}f}"
    if len(numbers) > 1:
        text += f" ({min(numbers):.{digits}f}–{max(numbers):.{digits}f})"
    return text


def load(folder: Path) -> tuple[list[dict], list[dict]]:
    """Return (valid, invalid). Results of different code are never mixed."""
    runs = [json.loads(path.read_text())
            for path in sorted(folder.glob("*.json"))]
    valid = [run for run in runs if run["valid"]]
    versions = {run["code_version"] for run in valid}
    if len(versions) > 1:
        raise SystemExit(f"These runs come from different code: {versions}")
    return valid, [run for run in runs if not run["valid"]]


def group(runs: list[dict], experiment: str) -> dict[tuple, list[dict]]:
    groups = defaultdict(list)
    for run in runs:
        if run["experiment"] == experiment:
            key = (run["driver"], run["robots"], tuple(run["faults"]))
            groups[key].append(analyse(run))
    return groups


def column(results: list[dict], name: str) -> list:
    return [result[name] for result in results]


def table(titles: list[str], rows: list[list]) -> list[str]:
    return [
        f"| {' | '.join(titles)} |",
        f"|{'---|' * len(titles)}",
        *(f"| {' | '.join(map(str, row))} |" for row in rows),
    ]


def make_report(valid: list[dict], invalid: list[dict]) -> str:
    if not valid:
        raise SystemExit("There are no valid runs yet.")
    first = valid[0]
    seeds = sorted({run["seed"] for run in valid})
    system = first["computer"]["system"]
    place = "in WSL2" if "microsoft" in system.lower() else "on Linux"
    counts = {run["orders_count"] for run in valid}
    repeats = Counter(
        (run["experiment"], run["driver"], run["robots"], *run["faults"])
        for run in valid
    )
    lines = [
        "**Everything here is simulated.** There are no real robots or PLCs.",
        "",
        f"- **Computer:** {first['computer']['processor']}, "
        f"{first['computer']['cores']} cores, "
        f"{system}, "
        f"Python {first['computer']['python']}. "
        f"Run directly {place}, not in Docker.",
        f"- **Commit:** `{first['commit'][:7]}`, "
        f"from {min(run['started_at'] for run in valid)} "
        f"to {max(run['started_at'] for run in valid)}",
        f"- **Chosen, not measured:** {DRIVE_TIME} s driving, "
        f"{TRANSFER_TIME} s transfer, 2 stations",
        f"- **Orders:** {'/'.join(map(str, sorted(counts)))} per run, half "
        "for each station, in a shuffled order "
        f"(seeds {', '.join(map(str, seeds))}). "
        "In a perfect A, B, A, B order, robots would wait less.",
        f"- **Repeats:** {min(repeats.values())} for every setup, run in "
        "mixed order. Numbers are the median (lowest–highest).",
        f"- **Runs:** {len(valid)} valid, {len(invalid)} invalid. "
        "All of them are in `results/`.",
        "",
    ]

    lines += ["### A. More robots", ""]
    predicted = {row["robots"]: row for row in predict()}
    rows = []
    groups_a = group(valid, "A")
    for (driver, robots, _), results in sorted(
        groups_a.items(), key=lambda item: (item[0][1], item[0][0])
    ):
        rows.append(
            [
                robots,
                "C++" if driver == "cpp" else "Python",
                f"{predicted[robots]['limit']:.0f}",
                f"{predicted[robots]['with_waiting']:.0f}",
                spread(column(results, "per_minute")),
                spread(column(results, "cycle_median"), 2),
                spread(column(results, "cycle_p95"), 2),
                spread(column(results, "overhead"), 0, 1000),
                spread(column(results, "waiting_share"), 0, 100),
            ]
        )
    lines += table(
        ["Robots", "Driver", "Best possible", "Predicted",
         "Measured orders/min", "Cycle time, median (s)",
         "Cycle time, 95% (s)", "Overhead (ms)", "Waiting for a turn (%)"],
        rows,
    )
    lines += [
        "",
        "- **Best possible:** nobody ever waits. **Predicted:** robots wait in"
        " line, but\n  the software needs no time. Both were calculated and"
        " committed before measuring,\n  for 120 orders.",
        "- **Cycle time, 95%:** 95% of the orders were finished within this"
        " time.",
        "- **Overhead:** the median cycle time of an order minus its *measured*"
        " driving,\n  waiting and transfer times. It includes polling: the"
        f" robot and the station each\n  look every {POLL_TIME * 1000:.0f} ms"
        f" and {SCAN_TIME * 1000:.0f} ms. (A free robot looks for work every "
        f"{IDLE_TIME * 1000:.0f} ms.)",
        "",
        "### B. Faults",
        "",
        f"{valid_robots(valid)} robots with the C++ driver. The faults come at"
        " random moments, on average:",
        "",
        *(f"- `{kind}`: every {seconds:.0f} s"
          for kind, seconds in FAULTS.items()),
        "",
        "The seed of a run also sets its fault moments. One simulated operator"
        f" does one job\nat a time and needs {OPERATOR_TIME:.0f} s for each."
        " That time is an assumption.\n\"Without operator\" leaves out the"
        " time when an order was on hold, or its station was\nblocked, until"
        " the operator was done. It still includes waiting in line again.",
        "",
    ]
    rows = []
    for (_, _, faults), results in sorted(
        group(valid, "B").items(), key=lambda item: (len(item[0][2]), item[0])
    ):
        orders = sum(column(results, "check_orders"))
        rows.append(
            [
                "all four" if len(faults) == len(FAULTS)
                else ", ".join(f"`{fault}`" for fault in faults),
                spread([sum(r["faults"].values()) for r in results]),
                f"{sum(column(results, 'complete'))} of {orders}",
                spread(column(results, "per_minute")),
                spread(column(results, "cycle_median"), 2),
                spread(column(results, "cycle_p95"), 2),
                spread(column(results, "cycle_p95_no_operator"), 2),
                f"{sum(column(results, 'operator_actions')) / orders * 100:.1f}",
            ]
        )
    lines += table(
        ["Fault", "Faults per run", "Orders completed", "Orders/min",
         "Cycle time, median (s)", "95% (s)", "95% without operator (s)",
         "Operator actions per 100 orders"],
        rows,
    )

    everything = [analyse(run) for run in valid]
    orders = sum(column(everything, "check_orders"))
    lines += [
        "",
        "### Deliveries, checked against the stations' own logs",
        "",
        f"- **{sum(column(everything, 'check_twice'))} of {orders}** orders"
        " were delivered twice.",
        f"- **{sum(column(everything, 'check_missing'))} of {orders}** orders"
        " were marked COMPLETE without arriving.",
        f"- **{sum(column(everything, 'check_not_noticed'))} of {orders}**"
        " orders arrived but were marked FAILED.",
        f"- {sum(column(everything, 'failed'))} orders ended as FAILED, "
        f"{sum(column(everything, 'open'))} were not finished in time, and "
        "the fleet program\n  ended by itself "
        f"{sum(column(everything, 'restarts'))} times.",
    ]
    return "\n".join(lines) + "\n"


def valid_robots(valid: list[dict]) -> int:
    return next(run["robots"] for run in valid if run["experiment"] == "B")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", action="store_true")
    trial = parser.parse_args().trial
    folder = RESULTS / ("trial" if trial else "full")
    report = make_report(*load(folder))
    if trial:
        report = "TRIAL ONLY. Do not use these numbers.\n\n" + report
    (folder / "report.md").write_text(report)
    print(report)
