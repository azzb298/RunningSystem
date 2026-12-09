from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import PersonalPlan, PersonalPlanItem


def draft_body(**changes):
    today = date.today()
    return {
        "name": "Manual test plan",
        "goal": "Complete the chosen running goal",
        "request_key": str(uuid4()),
        "items": [
            {"date": str(today), "kind": "train", "target": {"distance_m": 1000}},
            {"date": str(today + timedelta(days=1)), "kind": "rest"},
        ],
        **changes,
    }


def make_draft(api, token, body=None):
    response = api.request(
        "POST", "/me/personal-plans/drafts", token=token, json=body or draft_body()
    )
    assert response.status_code == 201, response.text
    return response.json()


def confirm_draft(api, token, draft, body=None):
    v = draft["draft"]
    return api.request(
        "POST",
        f"/me/personal-plans/{draft['plan_id']}/versions/{v['id']}:confirm",
        token=token,
        json=body
        or {
            "expected_content_version": v["based_content_version"],
            "expected_schedule_version": v["based_schedule_version"],
            "request_key": str(uuid4()),
        },
    )


def test_draft_confirmation_history_and_request_replay(api, engine):
    token = api.user()
    body = draft_body()
    draft = make_draft(api, token, body)
    assert make_draft(api, token, body) == draft
    before = api.request(
        "GET", "/me/personal-plans/" + draft["plan_id"], token=token
    ).json()
    assert before["content_version"] == 0 and before["items"] == []
    request = {
        "expected_content_version": 0,
        "expected_schedule_version": 0,
        "request_key": str(uuid4()),
    }
    first = confirm_draft(api, token, draft, request)
    assert first.status_code == 200, first.text
    assert first.json()["content_version"] == 1 and len(first.json()["items"]) == 2
    assert confirm_draft(api, token, draft, request).json() == first.json()
    newer = make_draft(
        api,
        token,
        draft_body(
            plan_id=draft["plan_id"],
            expected_content_version=1,
            expected_schedule_version=1,
        ),
    )
    unchanged = api.request(
        "GET", "/me/personal-plans/" + draft["plan_id"], token=token
    ).json()
    assert unchanged["items"] == first.json()["items"]
    assert confirm_draft(api, token, newer).status_code == 200
    with Session(engine) as db:
        assert len(list(db.scalars(select(PersonalPlanItem)))) == 4
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE personal_plan_versions SET goal='changed' WHERE id=:id"),
                {"id": draft["draft"]["id"]},
            )


def test_confirm_rejects_stale_draft_after_schedule_change(api, engine):
    token = api.user()
    draft = make_draft(api, token)
    assert confirm_draft(api, token, draft).status_code == 200
    later = make_draft(
        api,
        token,
        draft_body(
            plan_id=draft["plan_id"],
            expected_content_version=1,
            expected_schedule_version=1,
        ),
    )
    with Session(engine) as db, db.begin():
        db.get(PersonalPlan, UUID(draft["plan_id"])).schedule_version += 1
    response = confirm_draft(api, token, later)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PLAN_VERSION_CONFLICT"


def test_other_user_cannot_read_draft_or_confirm(api):
    a, b = api.user(), api.user("runner_b")
    draft = make_draft(api, a)
    assert (
        api.request(
            "GET", "/me/personal-plans/" + draft["plan_id"], token=b
        ).status_code
        == 404
    )
    assert confirm_draft(api, b, draft).status_code == 404
    assert (
        api.request(
            "POST",
            "/me/personal-plans/drafts",
            token=b,
            json=draft_body(plan_id=draft["plan_id"]),
        ).status_code
        == 404
    )


def test_concurrent_confirmation_is_single_execution(api, engine):
    token = api.user()
    draft = make_draft(api, token)
    body = {
        "expected_content_version": 0,
        "expected_schedule_version": 0,
        "request_key": str(uuid4()),
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: confirm_draft(api, token, draft, body), range(2))
        )
    assert [r.status_code for r in results] == [200, 200]
    assert results[0].json() == results[1].json()
    with Session(engine) as db:
        assert len(list(db.scalars(select(PersonalPlanItem)))) == 2


@pytest.mark.parametrize(
    "change",
    [
        {"name": "  "},
        {"goal": " "},
        {"items": []},
        {"items": [{"date": "2026-12-09", "kind": "train"}]},
        {
            "items": [
                {"date": "2026-12-09", "kind": "rest", "target": {"distance_m": 1000}}
            ]
        },
        {"items": [{"date": "2026-12-09", "kind": "rest"}]},
        {
            "items": [
                {"date": "2026-12-10", "kind": "train", "target": {"distance_m": 1000}},
                {"date": "2026-12-09", "kind": "rest"},
            ]
        },
        {"expected_content_version": True},
    ],
)
def test_invalid_drafts_rejected(api, change):
    assert (
        api.request(
            "POST",
            "/me/personal-plans/drafts",
            token=api.user(),
            json=draft_body(**change),
        ).status_code
        == 422
    )


def test_conflicting_key_and_stage_gate(api):
    token = api.user()
    body = draft_body()
    make_draft(api, token, body)
    assert (
        api.request(
            "POST",
            "/me/personal-plans/drafts",
            token=token,
            json={**body, "name": "changed"},
        ).status_code
        == 409
    )
    api.app.state.settings.release_stage = "free_run"
    assert api.request("GET", "/me/personal-plans", token=token).status_code == 409
