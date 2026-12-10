"""DEV-D03: management marks never rewrite a settled run's credit/plan/pet/raw GPS."""

from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    PetInstance,
    PetRunReward,
    PlanExecution,
    TaskCredit,
    utcnow,
)
from tests.test_m1_api import finish, points_body, upload
from tests.test_personal_settlement import linked


def _mark(api, admin, run_id, value, expected):
    response = api.request(
        "POST",
        f"/admin/runs/{run_id}/marks",
        token=admin,
        json={
            "value": value,
            "reason": f"settlement {value}",
            "expected_version": expected,
            "request_key": str(uuid4()),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _snapshot(api, token, run_id, plan_id):
    body = api.request("GET", f"/runs/{run_id}", token=token)
    assert body.status_code == 200, body.text
    points = api.request("GET", f"/runs/{run_id}/points?limit=100", token=token)
    assert points.status_code == 200, points.text
    plan = api.request("GET", f"/me/personal-plans/{plan_id}", token=token)
    assert plan.status_code == 200, plan.text
    raw = points.json()
    return body.json(), raw["items"] if isinstance(raw, dict) else raw, plan.json()


def _counts(engine, run_id):
    with Session(engine) as db:
        counts = [
            db.execute(
                select(func.count())
                .select_from(model)
                .where(model.run_id == UUID(run_id))
            ).scalar_one()
            for model in (PlanExecution, PetRunReward)
        ]
    return tuple(counts)


def test_mark_reversal_keeps_credit_plan_pet_and_raw_points(api, engine):
    token, admin = api.user(), api.admin()
    settings = api.app.state.settings
    settings.pet_enabled = True
    settings.pet_drop_probability = 1.0
    start = utcnow() - timedelta(seconds=40)
    formal, run = linked(api, token, start)
    run_id = run["id"]
    upload(api, token, run, points_body(start))
    done = finish(api, token, run, start + timedelta(seconds=40))
    assert done.status_code == 200, done.text
    settle = done.json()["run"]
    assert settle["decision"]["credited"] is True
    ext = settle["extensions"]
    assert ext["personal_plan"]["status"] == "completed"
    assert ext["pet_reward"]["kind"] == "egg"

    before_run, before_gps, before_plan = _snapshot(
        api, token, run_id, formal["id"]
    )
    assert before_run["decision"]["credited"] is True
    assert before_plan["items"][0]["completed_run_id"] == run_id
    with Session(engine) as db:
        credit = db.execute(
            select(TaskCredit).where(TaskCredit.session_id == UUID(run_id))
        ).scalar_one()
        pet = db.execute(select(PetInstance)).scalar_one()
        before_ids = (credit.id, pet.id, pet.energy, pet.stage)
    assert _counts(engine, run_id) == (1, 1)

    assert _mark(api, admin, run_id, "valid", 0)["version"] == 1
    assert _mark(api, admin, run_id, "invalid", 1)["version"] == 2

    after_run, after_gps, after_plan = _snapshot(
        api, token, run_id, formal["id"]
    )
    assert after_run == before_run
    assert after_gps == before_gps
    assert after_plan == before_plan
    assert after_plan["items"][0]["completed_run_id"] == run_id
    again = api.request(
        "GET", f"/me/personal-plans/{formal['id']}", token=token
    )
    assert again.status_code == 200, again.text
    assert again.json() == before_plan
    assert _counts(engine, run_id) == (1, 1)
    with Session(engine) as db:
        credit = db.execute(
            select(TaskCredit).where(TaskCredit.session_id == UUID(run_id))
        ).scalar_one()
        pet = db.execute(select(PetInstance)).scalar_one()
        assert (credit.id, pet.id, pet.energy, pet.stage) == before_ids
