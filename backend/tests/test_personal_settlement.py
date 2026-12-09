from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.calculation import SHANGHAI
from app.models import (
    PersonalPlan,
    PersonalPlanItem,
    PlanExecution,
    PlanShiftEvent,
    RunSession,
    TaskCredit,
    utcnow,
)
from app.personal_targets import target_result
from app.plan_shift import process_plan
from tests.test_m1_api import begin, finish, points_body, upload
from tests.test_personal_plans import confirm_draft, draft_body, make_draft


def plan(api, token, start, distance=100, extra=None):
    day = start.astimezone(SHANGHAI).date()
    draft = make_draft(
        api,
        token,
        draft_body(
            items=[
                {"date": str(day), "kind": "train", "target": {"distance_m": distance}},
                *(extra or []),
            ]
        ),
    )
    result = confirm_draft(api, token, draft)
    assert result.status_code == 200, result.text
    return result.json()


def linked(api, token, start, distance=100, mode="campus", **extra):
    result = plan(api, token, start, distance)
    opts = {
        "personal_plan_item_id": result["items"][0]["id"],
        "personal_schedule_version": result["schedule_version"],
        **extra,
    }
    if mode == "campus":
        opts.update(
            venue_id=api.catalog["venue_id"],
            plan_version_id=api.catalog["plan_version_id"],
        )
    run, _ = begin(api, token, mode, start=start, **opts)
    return result, run


@pytest.mark.parametrize("metric", [None, float("nan"), float("inf"), -1, True, "100"])
def test_target_missing_metrics_fail_closed(metric):
    assert not target_result({"distance_m": 100}, {"effective_distance_m": metric})[
        "completed"
    ]


def test_single_run_inclusive_all_goals():
    t = {
        "distance_m": 100,
        "duration_s": 40,
        "min_pace_s_per_km": 200,
        "max_pace_s_per_km": 400,
    }
    assert target_result(
        t, {"effective_distance_m": 100, "moving_s": 40, "average_pace_s_per_km": 200}
    )["completed"]
    assert target_result(
        t, {"effective_distance_m": 100, "moving_s": 40, "average_pace_s_per_km": 400}
    )["completed"]
    assert not target_result(
        t, {"effective_distance_m": 99, "moving_s": 40, "average_pace_s_per_km": 200}
    )["completed"]
    assert target_result({}, {})["reasons"] == ["missing_target"]


@pytest.mark.parametrize(
    "distance,personal", [(100, "completed"), (1000, "not_completed")]
)
def test_dual_results_and_duplicate_finish(api, engine, distance, personal):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    result, run = linked(api, token, start, distance)
    upload(api, token, run, points_body(start))
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda _: finish(api, token, run, start + timedelta(seconds=40)),
                range(2),
            )
        )
    assert all(r.status_code == 200 for r in responses)
    done = responses[0].json()["run"]
    assert done == responses[1].json()["run"]
    assert done["decision"]["credited"]
    assert done["extensions"]["personal_plan"]["status"] == personal
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(PlanExecution)) == 1
        assert db.scalar(select(func.count()).select_from(TaskCredit)) == 1
        item = db.get(PersonalPlanItem, UUID(result["items"][0]["id"]))
        assert (item.completed_run_id is not None) == (personal == "completed")


@pytest.mark.parametrize("invalid,replay", [(True, False), (False, True)])
def test_invalid_replay_no_personal_or_school_credit(api, engine, invalid, replay):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    _, run = linked(
        api, token, start, recording_source="replay" if replay else "foreground"
    )
    if not invalid:
        upload(api, token, run, points_body(start))
    done = finish(
        api, token, run, start + timedelta(seconds=40), last=0 if invalid else 5
    ).json()["run"]
    assert not done["decision"]["credited"]
    assert done["extensions"]["personal_plan"]["status"] == "excluded"
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(TaskCredit)) == 0


def test_failure_rolls_back_all_settlement(api, engine, monkeypatch):
    from app import pets

    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    _, run = linked(api, token, start)
    upload(api, token, run, points_body(start))

    def fail(*args):
        raise RuntimeError("injected failure")

    original = pets.settle_reward
    monkeypatch.setattr(pets, "settle_reward", fail)
    with pytest.raises(RuntimeError):
        finish(api, token, run, start + timedelta(seconds=40))
    with Session(engine) as db:
        assert db.get(RunSession, UUID(run["id"])).state == "running"
        assert db.scalar(select(func.count()).select_from(TaskCredit)) == 0
        assert db.scalar(select(func.count()).select_from(PlanExecution)) == 0
        assert db.scalar(select(PersonalPlanItem)).completed_run_id is None
    monkeypatch.setattr(pets, "settle_reward", original)
    assert finish(api, token, run, start + timedelta(seconds=40)).status_code == 200


def shift(engine, plan_id, now):
    with Session(engine) as db, db.begin():
        return process_plan(db, UUID(plan_id), now)


def test_day_order_concurrency_stale_draft_and_rest(api, engine):
    token = api.user()
    now = utcnow()
    start = now - timedelta(days=2)
    first = start.astimezone(SHANGHAI).date()
    formal = plan(
        api,
        token,
        start,
        extra=[{"date": str(first + timedelta(days=1)), "kind": "rest"}],
    )
    draft = make_draft(
        api,
        token,
        draft_body(
            plan_id=formal["id"],
            expected_content_version=1,
            expected_schedule_version=1,
        ),
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: shift(engine, formal["id"], now), range(2)))
    with Session(engine) as db:
        p = db.get(PersonalPlan, UUID(formal["id"]))
        assert p.delay_days == 2 and p.schedule_version == 3
        items = list(
            db.scalars(select(PersonalPlanItem).order_by(PersonalPlanItem.position))
        )
        assert items[0].original_date == first and items[
            0
        ].current_date == first + timedelta(days=2)
        assert items[1].current_date == first + timedelta(days=3)
        assert db.scalar(select(func.count()).select_from(PlanShiftEvent)) == 2
    assert confirm_draft(api, token, draft).status_code == 409


def test_pending_defers_effective_partial_stays_and_completed_fixed(api, engine):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    formal, run = linked(api, token, start, 1000, mode="custom")
    nextday = start + timedelta(days=1)
    upload(api, token, run, points_body(start)[:-1])
    assert (
        finish(api, token, run, start + timedelta(seconds=40)).json()["run"]["state"]
        == "awaiting_upload"
    )
    assert "deferred" in shift(engine, formal["id"], nextday)
    upload(api, token, run, points_body(start)[-1:])
    assert (
        finish(api, token, run, start + timedelta(seconds=40)).json()["run"][
            "extensions"
        ]["personal_plan"]["status"]
        == "not_completed"
    )
    shift(engine, formal["id"], nextday)
    with Session(engine) as db:
        p = db.get(PersonalPlan, UUID(formal["id"]))
        assert p.delay_days == 0
        assert db.scalar(select(PlanShiftEvent)).result["kind"] == "activity"


def test_late_unlinked_upload_does_not_reverse_shift(api, engine):
    token = api.user()
    now = utcnow()
    start = now - timedelta(days=1)
    formal = plan(api, token, start)
    shift(engine, formal["id"], now)
    run, _ = begin(api, token, start=start)
    upload(api, token, run, points_body(start))
    assert finish(api, token, run, start + timedelta(seconds=40)).status_code == 200
    shift(engine, formal["id"], now)
    with Session(engine) as db:
        assert db.get(PersonalPlan, UUID(formal["id"])).delay_days == 1


def test_core_gate(api, monkeypatch):
    from app import worker

    api.app.state.settings.release_stage = "core"
    features = api.request("GET", "/capabilities").json()["features"]
    assert (
        features["personal_plans"]
        and not features["assistant"]
        and not features["fortune"]
    )
    assert not worker.process_one(None, api.app.state.settings)
    assert (
        api.request(
            "POST", "/assistant/pre-run", token=api.user(), json={"mode": "free"}
        ).status_code
        == 409
    )


def test_today_selector_and_stale_start(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    formal = plan(api, token, start)
    items = api.request("GET", "/me/personal-plan-items", token=token)
    assert items.status_code == 200, items.text
    assert items.json()["items"][0]["personal_plan_item_id"] == formal["items"][0]["id"]
    other = api.user("other")
    assert (
        api.request("GET", "/me/personal-plan-items", token=other).json()["items"] == []
    )
    response = api.request(
        "POST",
        "/runs",
        token=token,
        key="stale-start",
        json={
            "client_uuid": str(__import__("uuid").uuid4()),
            "started_at": start.isoformat(),
            "mode": "custom",
            "personal_plan_item_id": formal["items"][0]["id"],
            "personal_schedule_version": 0,
        },
    )
    assert response.status_code == 409
