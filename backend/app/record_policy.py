"""Shared validity boundary for history, statistics and future settlement modules.

Transmission state and goal completion are deliberately independent of validity.
Legacy decisions/credits are never rewritten by this adapter.
"""

POLICY_VERSION = "free-record-v1"


def assess(statistics, *, legacy=False):
    reasons = sorted(
        set(statistics.get("quality_flags", [])) - {"isolated_jump_removed"}
    )
    if statistics.get("effective_distance_m", 0) <= 0:
        reasons.append("no_effective_distance")
    return {
        "status": "invalid" if reasons else "valid",
        "reasons": reasons,
        "policy_version": POLICY_VERSION,
        "source": "legacy_statistics" if legacy else "system",
        "calibrated": False,
    }


def validity_for(run):
    if run.validity is not None:
        return run.validity
    if run.state == "completed" and run.statistics is not None:
        return assess(run.statistics, legacy=True)
    return {"status": "unassessed", "reasons": [], "source": "system"}


def is_effective(run):
    return run.state == "completed" and validity_for(run)["status"] == "valid"


def is_eligible(run):
    """Only official, effective sessions may contribute to core outcomes."""
    return is_effective(run) and run.snapshot.get("recording_source") != "replay"


def settlement_extensions(run):
    """Expose each independently judged result from the committed transaction."""
    return {
        "eligible": is_eligible(run),
        "school_task": run.decision
        if run.mode == "campus"
        else {"status": "not_associated"},
        "personal_plan": run.personal_result or {"status": "not_associated"},
        "pet_reward": run.pet_reward
        if run.pet_reward is not None
        else "not_integrated",
    }
