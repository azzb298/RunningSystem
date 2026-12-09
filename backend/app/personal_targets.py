"""Pure evaluation of one personal target against one run's statistics.

Rules (kb/chunks.jsonl DEV-D01): a single valid run is evaluated on its own;
results are never accumulated across runs. This module only evaluates; which
runs are eligible (validity/replay filtering, plan association) is decided by
the surrounding settlement service.

Statistics keys used: ``effective_distance_m``, ``moving_s``,
``average_pace_s_per_km``.

Every configured goal must pass, inclusively. A configured goal whose metric
is missing, nonnumeric, boolean, non-finite or negative fails closed (no
fabricated zero). Reasons are stable strings.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

REASON_DISTANCE = "distance_target_not_met"
REASON_DURATION = "duration_target_not_met"
REASON_PACE_TOO_FAST = "pace_too_fast"
REASON_PACE_TOO_SLOW = "pace_too_slow"
REASON_MISSING_TARGET = "missing_target"

# Order used to keep the reasons list deterministic.
_REASON_ORDER = (
    REASON_DISTANCE,
    REASON_DURATION,
    REASON_PACE_TOO_FAST,
    REASON_PACE_TOO_SLOW,
)


def _lookup(source: Any, key: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(key)
    return getattr(source, key, None)


def _threshold(source: Any, key: str) -> float | None:
    """Return a usable positive threshold, or None when not configured."""
    value = _lookup(source, key)
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _metric(statistics: Any, key: str) -> float | None:
    """Return a usable non-negative finite metric, or None (fail closed)."""
    value = _lookup(statistics, key)
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return None
    return number


def target_result(target: Any, statistics: Any) -> dict:
    """Evaluate one personal target against a single run's statistics.

    Returns ``{"completed": bool, "reasons": list[str]}``. ``completed`` is
    True only when at least distance or duration is configured and every
    configured goal is met (inclusive). Otherwise ``reasons`` lists the failed
    goals in a stable order; a target with neither distance nor duration
    yields ``completed=False`` with ``["missing_target"]``.
    """
    distance_target = _threshold(target, "distance_m")
    duration_target = _threshold(target, "duration_s")
    min_pace = _threshold(target, "min_pace_s_per_km")
    max_pace = _threshold(target, "max_pace_s_per_km")

    if distance_target is None and duration_target is None:
        return {"completed": False, "reasons": [REASON_MISSING_TARGET]}

    failed: set[str] = set()

    if distance_target is not None:
        distance = _metric(statistics, "effective_distance_m")
        if distance is None or distance < distance_target:
            failed.add(REASON_DISTANCE)

    if duration_target is not None:
        moving = _metric(statistics, "moving_s")
        if moving is None or moving < duration_target:
            failed.add(REASON_DURATION)

    if min_pace is not None or max_pace is not None:
        pace = _metric(statistics, "average_pace_s_per_km")
        if pace is None:
            if min_pace is not None:
                failed.add(REASON_PACE_TOO_FAST)
            if max_pace is not None:
                failed.add(REASON_PACE_TOO_SLOW)
        else:
            # Averages faster than min_pace violate the fast bound; slower than
            # max_pace violate the slow bound. Both bounds are inclusive.
            if min_pace is not None and pace < min_pace:
                failed.add(REASON_PACE_TOO_FAST)
            if max_pace is not None and pace > max_pace:
                failed.add(REASON_PACE_TOO_SLOW)

    reasons = [reason for reason in _REASON_ORDER if reason in failed]
    return {"completed": not reasons, "reasons": reasons}
