"""Deterministic candidate algorithms; parameters still need field calibration."""

import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ALGORITHM_VERSION = "ab-2026-12-06.1"
MAX_ACCURACY_M = 30
MAX_INTERVAL_S = 15
MAX_SPEED_MPS = 10
SHANGHAI = ZoneInfo("Asia/Shanghai")


def instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.astimezone(timezone.utc)


def haversine(a, b):
    lat1, lat2 = math.radians(a["latitude"]), math.radians(b["latitude"])
    dlat = lat2 - lat1
    dlon = math.radians(b["longitude"] - a["longitude"])
    value = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 6371008.8 * 2 * math.asin(min(1, math.sqrt(value)))


def inside(point, polygon):
    x, y = point["longitude"], point["latitude"]
    result = False
    for a, b in zip(polygon, polygon[1:] + polygon[:1]):
        ax, ay, bx, by = a["longitude"], a["latitude"], b["longitude"], b["latitude"]
        cross = (x - ax) * (by - ay) - (y - ay) * (bx - ax)
        if (
            abs(cross) < 1e-12
            and min(ax, bx) <= x <= max(ax, bx)
            and min(ay, by) <= y <= max(ay, by)
        ):
            return True
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            result = not result
    return result


def valid_polygon(poly):
    pairs = [(p["longitude"], p["latitude"]) for p in poly]
    if len(set(pairs)) != len(pairs):
        return False
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pairs, pairs[1:] + pairs[:1]))
    if abs(area) < 1e-10:
        return False

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    edges = list(zip(pairs, pairs[1:] + pairs[:1]))
    for i, (a, b) in enumerate(edges):
        for j, (c, d) in enumerate(edges):
            if j <= i or j == i + 1 or (i == 0 and j == len(edges) - 1):
                continue
            if (
                cross(a, b, c) * cross(a, b, d) <= 0
                and cross(c, d, a) * cross(c, d, b) <= 0
            ):
                return False
    return True


def event_state(events, start):
    """Validate the contiguous event prefix; holes can arrive in later batches."""
    paused, hidden, expected, previous = False, False, 1, start
    for event in events:
        when = instant(event["occurred_at"])
        if when < previous:
            raise ValueError("事件时间必须与序号一致")
        previous = when
        if event["seq"] != expected:
            break
        expected += 1
        kind = event["kind"]
        if kind == "pause":
            if paused:
                raise ValueError("不能重复暂停")
            paused = True
        elif kind == "resume":
            if not paused:
                raise ValueError("尚未暂停，不能继续")
            paused = False
        elif kind == "hide":
            if hidden:
                raise ValueError("不能重复离开前台")
            hidden = True
        elif kind == "show":
            if not hidden:
                raise ValueError("尚未离开前台，不能返回")
            hidden = False
    return paused, hidden


def intervals(events, end, opening, closing):
    result, began = [], None
    for event in events:
        if event["kind"] == opening:
            began = instant(event["occurred_at"])
        elif event["kind"] == closing and began is not None:
            result.append((began, instant(event["occurred_at"])))
            began = None
    if began is not None:
        result.append((began, end))
    return result


class LapCounter:
    def __init__(self, config=None):
        self.config = config
        self.start = None
        self.last = None
        self.current_zone = None
        self.steps = 0
        self.count = 0
        self.last_at = None
        self.anomalies = []

    def reset(self):
        self.start = self.last = self.current_zone = None
        self.steps = 0
        self.last_at = None

    def visit(self, zone, when):
        if zone is None:
            self.current_zone = None
            return
        if zone == self.current_zone:
            return
        if self.last_at is not None and (
            when - self.last_at
        ).total_seconds() < self.config.get("debounce_seconds", 2):
            return
        self.current_zone, self.last_at = zone, when
        if self.start is None:
            self.start = self.last = zone
            return
        if zone == self.last:
            return
        direction = 1 if self.config.get("direction", "forward") == "forward" else -1
        if zone != (self.last + direction) % 4:
            self.anomalies.append("lap_order_violation")
            self.start = self.last = zone
            self.steps = 0
            return
        self.last = zone
        self.steps += 1
        if self.steps == 4 and zone == self.start:
            self.count += 1
            self.steps = 0

    def point(self, point, when):
        if not self.config:
            return
        zones = self.config["checkpoints"]
        # Hysteresis: must exit 1.3x the current region before a new entry.
        if self.current_zone is not None:
            zone = zones[self.current_zone]
            if haversine(point, zone) <= zone["radius_m"] * 1.3:
                return
        self.current_zone = None
        zone = next(
            (i for i, z in enumerate(zones) if haversine(point, z) <= z["radius_m"]),
            None,
        )
        self.visit(zone, when)


def calculate(points, events, start, end, lap_config=None, weight_kg=None):
    event_state(events, start)
    pauses = intervals(events, end, "pause", "resume")
    hides = intervals(events, end, "hide", "show")
    paused_s = sum((b - a).total_seconds() for a, b in pauses)
    elapsed = (end - start).total_seconds()

    def moving_clock(when):
        return (when - start).total_seconds() - sum(
            max(0, (min(when, b) - a).total_seconds()) for a, b in pauses if a < when
        )

    def blocked(when):
        return any(a <= when < b for a, b in pauses + hides)

    total, raw, previous, anchor = 0.0, 0.0, None, None
    flags, point_flags, segments, processed = set(), {}, [], []
    # Remove at most an isolated middle outlier. Never interpolate coordinates,
    # bridge long gaps, join across events, or mutate original samples.
    repaired = set()
    for i in range(1, len(points) - 1):
        a, p, b = points[i - 1 : i + 2]
        ta, tp, tb = (instant(v["collected_at"]) for v in (a, p, b))
        dt = (tb - ta).total_seconds()
        if (
            a["seq"] not in repaired
            and a["seq"] + 1 == p["seq"] == b["seq"] - 1
            and ta < tp < tb
            and 0 < dt <= MAX_INTERVAL_S
            and all(v["accuracy"] <= MAX_ACCURACY_M for v in (a, p, b))
            and not any(ta <= instant(e["occurred_at"]) <= tb for e in events)
            and not any(blocked(t) for t in (ta, tp, tb))
            and haversine(a, p) / (tp - ta).total_seconds() > MAX_SPEED_MPS
            and haversine(p, b) / (tb - tp).total_seconds() > MAX_SPEED_MPS
            and haversine(a, b) / dt <= MAX_SPEED_MPS
        ):
            repaired.add(p["seq"])
    laps = LapCounter(lap_config)
    if hides or any(e["kind"] == "location_gap" for e in events):
        flags.add("location_gap")
    for point in points:
        seq, when = point["seq"], instant(point["collected_at"])
        tags = []
        if previous is not None:
            dt = (when - instant(previous["collected_at"])).total_seconds()
            if dt <= 0:
                tags.append("non_monotonic_time")
            elif seq != previous["seq"] + 1 or dt > MAX_INTERVAL_S:
                tags.append("location_gap")
            else:
                raw += haversine(previous, point)
        if point["accuracy"] > MAX_ACCURACY_M:
            tags.append("poor_accuracy")
        if not start <= when <= end:
            tags.append("outside_time_bounds")
        if previous is not None:
            a = instant(previous["collected_at"])
            boundaries = [e for e in events if a < instant(e["occurred_at"]) <= when]
            if boundaries:
                anchor = None
                laps.reset()
        if blocked(when):
            tags.append("paused_or_hidden")
        if seq in repaired:
            point_flags[str(seq)] = ["isolated_jump_removed"]
            flags.add("isolated_jump_removed")
            previous = point
            continue
        severe = [t for t in tags if t != "paused_or_hidden"]
        flags.update(severe)
        if tags:
            anchor = None
            laps.reset()
        else:
            if anchor is not None:
                dt = (when - instant(anchor["collected_at"])).total_seconds()
                distance = haversine(anchor, point)
                if dt > MAX_INTERVAL_S:
                    # Sparse slow movement is not bridged across long intervals.
                    anchor = point
                elif dt > 0 and distance / dt > MAX_SPEED_MPS:
                    tags.append("implausible_jump")
                    flags.add("implausible_jump")
                    anchor = None
                    laps.reset()
                elif distance >= max(
                    3, min(10, max(anchor["accuracy"], point["accuracy"]) / 2)
                ):
                    total += distance
                    processed.append([anchor["seq"], seq])
                    segments.append(
                        (
                            moving_clock(instant(anchor["collected_at"])),
                            moving_clock(when),
                            distance,
                        )
                    )
                    anchor = point
            else:
                anchor = point
            if "implausible_jump" not in tags:
                laps.point(point, when)
        point_flags[str(seq)] = tags
        previous = point
    flags.update(laps.anomalies)
    # A single point (or absent endpoint coverage) cannot establish a whole run.
    if (
        not points
        or (instant(points[0]["collected_at"]) - start).total_seconds() > MAX_INTERVAL_S
        or (end - instant(points[-1]["collected_at"])).total_seconds() > MAX_INTERVAL_S
    ):
        flags.add("endpoint_gap")
    moving_s = max(0, elapsed - paused_s)
    splits, cumulative, boundary, previous_clock = [], 0.0, 1000.0, 0.0
    for a, b, distance in segments:
        while cumulative + distance >= boundary:
            clock = a + (b - a) * (boundary - cumulative) / distance
            splits.append(
                {
                    "kilometre": int(boundary / 1000),
                    "pace_s_per_km": None
                    if flags - {"isolated_jump_removed"}
                    else round(clock - previous_clock, 3),
                    "quality": "incomplete"
                    if flags - {"isolated_jump_removed"}
                    else "accepted",
                }
            )
            previous_clock, boundary = clock, boundary + 1000
        cumulative += distance
    recent = [s for s in segments if s[1] >= moving_s - 30]
    recent_distance = sum(d for _, _, d in recent)
    recent_time = sum(b - a for a, b, _ in recent)
    return {
        "algorithm_version": ALGORITHM_VERSION,
        "parameters": {
            "max_accuracy_m": MAX_ACCURACY_M,
            "max_interval_s": MAX_INTERVAL_S,
            "max_speed_mps": MAX_SPEED_MPS,
            "calibrated": False,
        },
        "recorded_distance_m": round(raw, 3),
        "effective_distance_m": round(total, 3),
        "elapsed_s": round(elapsed, 3),
        "moving_s": round(moving_s, 3),
        "paused_s": round(paused_s, 3),
        "average_pace_s_per_km": round(moving_s * 1000 / total, 3)
        if total > 0
        else None,
        "smoothed_pace_s_per_km": round(recent_time * 1000 / recent_distance, 3)
        if recent_distance > 0
        else None,
        "splits": splits,
        "lap_count": laps.count if lap_config else None,
        "calories_kcal": round(weight_kg * total / 1000, 1)
        if weight_kg is not None and total > 0
        else None,
        "calorie_basis": "rough: self_reported_weight_kg * distance_km"
        if weight_kg is not None and total > 0
        else None,
        "quality_flags": sorted(flags),
        "point_quality": point_flags,
        "processed_segments": processed,
    }


def in_time_window(start, end, windows, days):
    """The whole session must fit one window; overnight belongs to its start day."""
    local_start, local_end = start.astimezone(SHANGHAI), end.astimezone(SHANGHAI)
    for delta in (-1, 0):
        day = local_start.date() + timedelta(days=delta)
        if day.isoweekday() not in days:
            continue
        midnight = datetime.combine(day, datetime.min.time(), SHANGHAI)
        for window in windows:
            a = midnight + timedelta(minutes=window["start_minute"])
            b = midnight + timedelta(minutes=window["end_minute"])
            if b <= a:
                b += timedelta(days=1)
            if a <= local_start <= local_end <= b:
                return True
    return False


def decide(rules, stats, start, end, venue_id, points, boundary):
    reasons = []
    if str(venue_id) not in rules["recognized_venue_ids"]:
        reasons.append("venue_not_recognized")
    if not in_time_window(start, end, rules["time_windows"], rules["days_of_week"]):
        reasons.append("outside_time_window")
    if rules["requires_uninterrupted"] and stats["paused_s"] > 0:
        reasons.append("pause_not_allowed")
    distance = (
        stats["effective_distance_m"]
        if rules["distance_basis"] == "gps"
        else stats["lap_count"] * rules["lap_length_m"]
    )
    if distance < rules["min_distance_m"]:
        reasons.append("insufficient_distance")
    if rules["min_laps"] > 0 and (
        stats["lap_count"] is None or stats["lap_count"] < rules["min_laps"]
    ):
        reasons.append("insufficient_laps")
    duration = (
        stats["elapsed_s"] if rules["timing_basis"] == "elapsed" else stats["moving_s"]
    )
    pace = duration * 1000 / distance if distance > 0 else None
    if rules.get("min_pace_s_per_km") is not None and (
        pace is None or pace < rules["min_pace_s_per_km"]
    ):
        reasons.append("pace_too_fast")
    if rules.get("max_pace_s_per_km") is not None and (
        pace is None or pace > rules["max_pace_s_per_km"]
    ):
        reasons.append("pace_too_slow")
    if boundary and any(
        not inside(p, boundary)
        for p in points
        if not stats["point_quality"].get(str(p["seq"]))
    ):
        reasons.append("outside_venue")
    quality = [f for f in stats["quality_flags"] if f != "isolated_jump_removed"]
    return {
        "status": "not_completed"
        if quality
        else "not_completed"
        if reasons
        else "completed",
        "reasons": sorted(set(reasons + quality)),
        "credited": False,
        "distance_m": round(distance, 3),
        "pace_s_per_km": round(pace, 3) if pace is not None else None,
        "timing_basis": rules["timing_basis"],
        "distance_basis": rules["distance_basis"],
    }
