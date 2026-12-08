import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from app.calculation import LapCounter, calculate, decide, in_time_window
from app.schemas import LapConfig
from app.seed import demo_venue_input

START = datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)


def square_points(start=START):
    venue = demo_venue_input(uuid4()).model_dump(mode="json")
    corners = venue["lap_config"]["checkpoints"]
    return [
        {
            "seq": i + 1,
            "collected_at": start + timedelta(seconds=i * 10),
            "latitude": p["latitude"],
            "longitude": p["longitude"],
            "accuracy": 3,
        }
        for i, p in enumerate(corners + corners[:1])
    ], venue["lap_config"]


def event(seq, seconds, kind):
    return {"seq": seq, "occurred_at": START + timedelta(seconds=seconds), "kind": kind}


def test_known_square_distance_pace_splits_and_missing_weight():
    points, config = square_points()
    stats = calculate(points, [], START, START + timedelta(seconds=40), config)
    assert stats["effective_distance_m"] == pytest.approx(200, abs=0.1)
    assert stats["average_pace_s_per_km"] == pytest.approx(200, abs=0.2)
    assert stats["elapsed_s"] == stats["moving_s"] == 40
    assert stats["lap_count"] == 1
    assert stats["quality_flags"] == []
    assert stats["calories_kcal"] is None


@pytest.mark.parametrize("start_zone", range(4))
@pytest.mark.parametrize("direction", ["forward", "reverse"])
def test_four_starting_zones_and_both_directions(start_zone, direction):
    counter = LapCounter({"direction": direction, "debounce_seconds": 2})
    sign = 1 if direction == "forward" else -1
    for i in range(5):
        counter.visit((start_zone + sign * i) % 4, START + timedelta(seconds=10 * i))
    assert counter.count == 1


@pytest.mark.parametrize("zones", [[0, 0, 0, 0, 0], [0, 3, 2, 1, 0], [0, 1, 3, 0]])
def test_lap_repetition_reverse_and_missing_zone_do_not_credit(zones):
    counter = LapCounter({"direction": "forward", "debounce_seconds": 2})
    for i, zone in enumerate(zones):
        counter.visit(zone, START + timedelta(seconds=10 * i))
    assert counter.count == 0


def test_lap_interruption_discards_partial_loop():
    counter = LapCounter({"direction": "forward", "debounce_seconds": 2})
    counter.visit(0, START)
    counter.visit(1, START + timedelta(seconds=10))
    counter.reset()
    for i, zone in enumerate([2, 3, 0]):
        counter.visit(zone, START + timedelta(seconds=30 + i * 10))
    assert counter.count == 0


def test_leaving_and_reentering_same_zone_neither_advances_nor_reports_reverse():
    counter = LapCounter({"direction": "forward", "debounce_seconds": 2})
    for i, zone in enumerate([0, None, 0, None, 0]):
        counter.visit(zone, START + timedelta(seconds=10 * i))
    assert counter.count == 0 and counter.steps == 0 and counter.anomalies == []


def test_static_jitter_adds_no_effective_distance():
    points = [
        {
            "seq": i + 1,
            "collected_at": START + timedelta(seconds=i),
            "latitude": 30 + (i % 2) * 0.000005,
            "longitude": 120,
            "accuracy": 8,
        }
        for i in range(30)
    ]
    stats = calculate(points, [], START, START + timedelta(seconds=29))
    assert stats["recorded_distance_m"] > 0
    assert stats["effective_distance_m"] == 0
    assert stats["average_pace_s_per_km"] is None
    assert stats["lap_count"] is None


@pytest.mark.parametrize(
    "mutation,flag",
    [
        ("gap", "location_gap"),
        ("jump", "implausible_jump"),
        ("accuracy", "poor_accuracy"),
        ("time", "non_monotonic_time"),
    ],
)
def test_bad_segments_are_not_bridged(mutation, flag):
    points, config = square_points()
    if mutation == "gap":
        for p in points[2:]:
            p["collected_at"] += timedelta(seconds=40)
    elif mutation == "jump":
        points[2]["latitude"] += 1
    elif mutation == "accuracy":
        points[2]["accuracy"] = 100
    else:
        points[2]["collected_at"] = START
    stats = calculate(points, [], START, START + timedelta(seconds=80), config)
    assert flag in stats["quality_flags"]
    assert stats["effective_distance_m"] < 200
    assert stats["lap_count"] == 0


def test_pause_changes_moving_time_but_does_not_add_paused_distance():
    points, _ = square_points()
    events = [event(1, 9, "pause"), event(2, 21, "resume")]
    stats = calculate(
        points, events, START, START + timedelta(seconds=40), weight_kg=60
    )
    assert stats["elapsed_s"] == 40 and stats["moving_s"] == 28
    assert stats["effective_distance_m"] == pytest.approx(50, abs=0.1)
    assert stats["calories_kcal"] == pytest.approx(3, abs=0.1)


def test_whole_session_time_window_including_overnight():
    # UTC 15:30 = local 23:30; UTC 17:00 = next local 01:00.
    a = START.replace(hour=15, minute=30)
    b = START.replace(hour=17)
    assert in_time_window(a, b, [{"start_minute": 22 * 60, "end_minute": 2 * 60}], [4])
    assert not in_time_window(
        a, b, [{"start_minute": 22 * 60, "end_minute": 24 * 60}], [4]
    )


def test_overlapping_checkpoint_configuration_is_rejected():
    _, config = square_points()
    config["checkpoints"][1] = config["checkpoints"][0].copy()
    with pytest.raises(ValueError):
        LapConfig.model_validate(config)


@pytest.mark.parametrize("case_name", ["square", "paused"])
def test_shared_frontend_backend_replay_contract(case_name):
    fixture = json.loads(
        (
            Path(__file__).resolve().parents[2] / "tests/fixtures/m1-replay.json"
        ).read_text()
    )[case_name]
    points = [
        {**p, "collected_at": START + timedelta(seconds=p["offset_s"])}
        for p in fixture["points"]
    ]
    events = [
        {**e, "occurred_at": START + timedelta(seconds=e["offset_s"])}
        for e in fixture["events"]
    ]
    _, config = square_points()
    stats = calculate(
        points,
        events,
        START,
        START + timedelta(seconds=fixture["end_offset_s"]),
        config,
    )
    expected = fixture["expected"]
    assert stats["effective_distance_m"] == pytest.approx(
        expected["effective_distance_m"], abs=expected["distance_tolerance_m"]
    )
    assert stats["elapsed_s"] == expected["elapsed_s"]
    assert stats["moving_s"] == expected["moving_s"]
    assert stats["lap_count"] == expected["lap_count"]


def test_elapsed_rule_cannot_be_evaded_with_paused_timer():
    venue_id = str(uuid4())
    rules = {
        "recognized_venue_ids": [venue_id],
        "min_distance_m": 100,
        "min_laps": 0,
        "requires_uninterrupted": False,
        "time_windows": [{"start_minute": 0, "end_minute": 1440}],
        "days_of_week": list(range(1, 8)),
        "distance_basis": "gps",
        "timing_basis": "elapsed",
        "min_pace_s_per_km": None,
        "max_pace_s_per_km": 400,
    }
    stats = {
        "effective_distance_m": 1000,
        "lap_count": 0,
        "elapsed_s": 600,
        "moving_s": 300,
        "paused_s": 300,
        "quality_flags": [],
        "point_quality": {},
    }
    result = decide(
        rules, stats, START, START + timedelta(seconds=600), venue_id, [], None
    )
    assert result["status"] == "not_completed" and "pace_too_slow" in result["reasons"]
    assert result["pace_s_per_km"] == 600


def test_split_pace_is_interpolated_from_real_segments():
    points = [
        {
            "seq": i + 1,
            "collected_at": START + timedelta(seconds=i * 10),
            "latitude": i * 25 / 111195.08,
            "longitude": 0,
            "accuracy": 3,
        }
        for i in range(45)
    ]
    stats = calculate(points, [], START, START + timedelta(seconds=440))
    assert stats["effective_distance_m"] == pytest.approx(1100, abs=0.1)
    assert stats["splits"][0]["pace_s_per_km"] == pytest.approx(400, abs=0.1)
