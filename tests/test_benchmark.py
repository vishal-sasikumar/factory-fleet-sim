"""Tests for the benchmark. Wrong numbers are worse than no numbers."""

import json

import pytest

from benchmark.predict import limit_seconds, predict, with_waiting
from benchmark.report import (
    analyse,
    check_deliveries,
    load,
    overlap,
    percentile_95,
    spread,
)
from benchmark.run import (
    check_version,
    Run,
    fault_times,
    make_plan,
    next_step,
    read_lines,
    save,
)
from benchmark.settings import (
    ORDER_COUNT,
    ORDER_SEEDS,
    ROBOT_COUNTS,
    make_orders,
)


@pytest.mark.parametrize("seed", ORDER_SEEDS)
def test_orders_are_the_same_every_time_and_balanced(seed):
    orders = make_orders(seed)
    assert orders == make_orders(seed)
    stations = [station for _, _, station in orders]
    assert stations.count("A") == stations.count("B") == ORDER_COUNT / 2
    assert len({order_id for order_id, _, _ in orders}) == ORDER_COUNT >= 100


def test_every_seed_gives_different_orders():
    lists = [str(make_orders(seed)) for seed in ORDER_SEEDS]
    assert len(set(lists)) == len(ORDER_SEEDS)


def test_limits_calculated_by_hand():
    # 1 robot: 120 orders of 0.5 s + 0.5 s each.
    assert limit_seconds(1)[0] == 120
    assert limit_seconds(4)[0] == 30
    # Each station: 0.5 s until the first robot arrives, then 60 x 0.5 s.
    assert limit_seconds(1)[1] == limit_seconds(5)[1] == 30.5


@pytest.mark.parametrize("seed", ORDER_SEEDS)
@pytest.mark.parametrize("robots", ROBOT_COUNTS)
def test_waiting_is_never_faster_than_the_limit(robots, seed):
    seconds, _ = with_waiting(robots, seed)
    assert seconds >= max(limit_seconds(robots)) - 1e-9


def test_one_robot_never_waits():
    assert with_waiting(1, ORDER_SEEDS[0]) == (120, 0)


def test_best_possible_stops_improving_at_four_robots():
    limits = [row["limit"] for row in predict()]
    assert limits[0] < limits[1] < limits[2] < limits[3] == limits[4]


def test_alternating_orders_would_look_much_better(monkeypatch):
    """Why the README must say that the orders are shuffled."""
    alternating = [(n, 5, "AB"[n % 2]) for n in range(1, ORDER_COUNT + 1)]
    monkeypatch.setattr(
        "benchmark.predict.make_orders", lambda seed: alternating
    )
    seconds, _ = with_waiting(4, 0)
    assert round(ORDER_COUNT / seconds * 60) == 236


def test_every_setup_gets_the_same_seeds_in_a_mixed_order():
    plan = make_plan(trial=False)
    assert len({spec["name"] for spec in plan}) == len(plan) == 75
    per_setup = {}
    for spec in plan:
        key = (spec["driver"], spec["robots"], *spec["faults"])
        per_setup.setdefault(key, []).append(spec["seed"])
    assert set(map(tuple, per_setup.values())) == {ORDER_SEEDS}
    first, second = plan[:15], plan[15:30]
    assert [s["name"][:-7] for s in first] != [s["name"][:-7] for s in second]
    assert plan == make_plan(trial=False)


def test_faults_come_at_the_same_moments_every_time():
    faults = fault_times(["connection_cut", "fleet_crash"], seed=101)
    assert faults == fault_times(["connection_cut", "fleet_crash"], seed=101)
    assert faults != fault_times(["connection_cut", "fleet_crash"], seed=102)
    assert faults == sorted(faults)
    # Adding a fault type does not move the others.
    alone = fault_times(["fleet_crash"], seed=101)
    assert alone == [f for f in faults if f[1] == "fleet_crash"]


def example_run():
    """Three orders with times that are easy to add up."""

    def order(number, station, status, problems, stages):
        return {"order": number, "station": station, "quantity": 5,
                "status": status, "problems": problems, "stages": stages}

    def taken(number, time):
        return {"event": "taken", "order": number, "time": time}

    def saved(number, status, time):
        return {"event": "saved", "order": number, "status": status,
                "time": time}

    def arrived(number):
        return {"order_id": number, "quantity": 5, "seconds": 0.6}

    return {
        "orders": [
            order(1, "A", "COMPLETE", [None],
                  {"DRIVING": 0.5, "WAIT_TURN": 0.2, "TRANSFER": 0.7}),
            order(2, "A", "COMPLETE", ["a problem"], {"DRIVING": 0.5}),
            order(3, "B", "COMPLETE", ["a problem", None],
                  {"DRIVING": 0.5, "WAIT_TURN": 0.1}),
        ],
        "events": [
            taken(1, 100.0), taken(2, 100.0), taken(3, 101.0),
            saved(1, "COMPLETE", 101.5),
            saved(3, "NEW", 102.0), taken(3, 103.0),
            saved(2, "HELD", 104.0),
            saved(3, "COMPLETE", 105.0),
        ],
        "answers": [{"order": 2, "delivered": True, "time": 110.0}],
        "blocked": [{"station": "A", "from": 102.0, "to": 105.0}],
        "station_logs": {"A": [arrived(1), arrived(2)], "B": [arrived(3)]},
        "operator_actions": ["DELIVERED", "RESET_STATION"],
        "fault_events": [
            {"kind": "driver_crash", "time": 101.0, "hit": True},
            {"kind": "driver_crash", "time": 102.0, "hit": False},
        ],
        "unexpected_restarts": 0,
    }


def test_numbers_calculated_by_hand():
    result = analyse(example_run())
    # 3 orders from 100 to 110 seconds.
    assert result["complete"] == 3
    assert result["per_minute"] == pytest.approx(18)
    # The cycle times are 1.5, 10 and 4 s. A retry counts from the start.
    assert result["cycle_median"] == pytest.approx(4)
    # Order 2 waited for the operator from 102 to 110: 10 - 8 = 2 s.
    assert result["cycle_median_no_operator"] == pytest.approx(2)
    # Only order 1 worked the first time: 1.5 - 0.5 - 0.2 - 0.6.
    assert result["overhead"] == pytest.approx(0.2)
    assert result["waiting_share"] == pytest.approx(0.3 / 15.5)
    assert result["operator_actions"] == 2
    assert result["faults"] == {"driver_crash": 1}


def test_double_and_missing_deliveries_are_found():
    run = example_run()
    assert check_deliveries(run) == {
        "orders": 3, "twice": 0, "missing": 0, "not_noticed": 0
    }
    run["station_logs"]["B"].append(run["station_logs"]["A"][0])
    assert check_deliveries(run)["twice"] == 1
    run["station_logs"]["A"].pop()
    assert check_deliveries(run)["missing"] == 1
    run["orders"][2]["status"] = "FAILED"
    assert check_deliveries(run)["not_noticed"] == 1


def test_overlapping_waits_are_counted_once():
    assert overlap(0, 10, [(2, 5), (4, 6), (9, 20)]) == 5
    assert overlap(0, 10, [(-5, 1), (11, 12)]) == 1
    assert overlap(0, 10, []) == 0


def test_a_blocked_station_counts_from_the_start_of_the_block(tmp_path):
    run = Run({}, tmp_path)
    # The operator is busy, so nobody comes for 8 seconds.
    for blocked, now in [(False, 1), (True, 2), (True, 6), (False, 10)]:
        run.note_blocked("A", blocked, now)
    assert run.blocked == [{"station": "A", "from": 2, "to": 10}]
    assert run.blocked_since == {}


def test_percentile_and_spread():
    assert percentile_95(list(range(101))) == 95
    assert percentile_95([3.0]) == 3.0
    assert spread([3, 1, 2]) == "2 (1–3)"
    assert spread([0.0123], 0, 1000) == "12"


def test_interrupted_runs_are_kept_and_repeated(tmp_path):
    assert next_step(tmp_path, "x") == (False, 1)
    save(tmp_path / "x.try1.json", {"valid": False, "code_version": "a"})
    assert next_step(tmp_path, "x") == (False, 2)
    save(tmp_path / "x.try2.json", {"valid": True, "code_version": "a"})
    assert next_step(tmp_path, "x")[0] is True
    valid, invalid = load(tmp_path)
    assert (len(valid), len(invalid)) == (1, 1)


def test_results_of_different_code_are_never_mixed(tmp_path):
    for number, version in enumerate("ab"):
        save(tmp_path / f"{number}.json",
             {"valid": True, "code_version": version})
    with pytest.raises(SystemExit, match="different code"):
        load(tmp_path)
    with pytest.raises(SystemExit, match="different code"):
        check_version(tmp_path, "b")


def test_half_written_line_is_ignored(tmp_path):
    path = tmp_path / "log"
    path.write_text(json.dumps({"a": 1}) + '\n{"a": ')
    assert read_lines(path) == [{"a": 1}]
