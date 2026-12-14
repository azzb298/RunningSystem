"""F01: real HTTP handlers, isolated PostgreSQL and pgvector, offline providers."""

import json
from datetime import datetime, time, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app import plan_generation as pg
from app.calculation import SHANGHAI
from app.models import Venue, utcnow
from app.plan_generation_worker import Seams
from tests import test_plan_generation_jobs as jobs
from tests import test_rag as rag
from tests.test_m1_api import begin, finish, points_body, upload
from tests.test_personal_settlement import linked, shift


def feedback(api, token, run):
    return api.request(
        "POST", f"/runs/{run['id']}/feedback", token=token, json={"feeling": "hard"}
    )


@pytest.mark.parametrize("mode", ["free", "custom", "campus"])
def test_resume_finish_retry_feedback_and_model_failure(api, engine, mode):
    jobs.use(api, jobs.settings_for())
    token = api.user()
    if mode == "campus":
        # A's published task already recognizes this venue. Place it on B's
        # campus in the isolated fixture, with external access explicitly open.
        with Session(engine) as db, db.begin():
            venue = db.get(Venue, UUID(api.catalog["venue_id"]))
            venue.school_id = UUID(api.catalog["other_school_id"])
    start = utcnow() - timedelta(seconds=40)
    end = start + timedelta(seconds=40)
    if mode == "free":
        run, _ = begin(api, token, start=start)
    else:
        _, run = linked(api, token, start, mode=mode)
    data = points_body(start)
    upload(api, token, run, data[:-1])
    pending = finish(api, token, run, end).json()["run"]
    assert pending["state"] == "awaiting_upload"
    assert feedback(api, token, run).status_code == 409
    upload(api, token, run, data[-1:])
    settled = finish(api, token, run, end).json()["run"]
    assert settled["state"] == "completed"
    assert settled["extensions"]["eligible"]
    if mode != "free":
        assert settled["extensions"]["personal_plan"]["status"] == "completed"
    if mode == "campus":
        assert settled["decision"]["credited"]
    assert finish(api, token, run, end).json()["run"] == settled
    assert feedback(api, token, run).status_code == 200
    month = start.astimezone(SHANGHAI).strftime("%Y-%m")
    path = f"/me/runs?month={month}"
    history = api.request("GET", path, token=token).json()
    assert [item["id"] for item in history["items"]] == [run["id"]]
    assert history["summary"]["valid_count"] == 1
    assert history["summary"]["distance_m"] == pytest.approx(200, abs=0.1)
    created = jobs.generate(api, token, jobs.future_window()).json()
    calls = []

    def timeout(_settings, context, *_args):
        calls.append(context)
        raise TimeoutError

    assert jobs.run_worker(api.app.state.settings, jobs.Seams(timeout), api) == "failed"
    assert len(calls) == 1
    assert json.loads(calls[0]["feedback"])["recent"][0]["run_id"] == run["id"]
    assert jobs.job_row(api, created["job_id"]).draft_version_id is None
    assert api.request("GET", path, token=token).json() == history


@pytest.mark.parametrize("replay", [False, True])
def test_ineligible_runs_cannot_supply_feedback(api, replay):
    jobs.use(api, jobs.settings_for())
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(
        api, token, start=start, recording_source="replay" if replay else "foreground"
    )
    if replay:
        upload(api, token, run, points_body(start))
    result = finish(
        api, token, run, start + timedelta(seconds=40), last=5 if replay else 0
    )
    assert result.json()["run"]["extensions"]["eligible"] is False
    assert feedback(api, token, run).status_code == 409


def test_adjustment_uses_selected_feedback_and_published_vectors(api, engine):
    settings = jobs.settings_for(plan_rag_min_score=0.0)
    jobs.use(api, settings)
    token = api.user()
    embedder = rag.SyntheticEmbedder()
    doc = rag._import(engine)
    rag._publish(engine, doc)
    rag._index(engine, doc, embedder)
    draft = rag._import(engine, source_key="draft-only")
    rag._index(engine, draft, embedder)
    start = utcnow() - timedelta(seconds=40)
    plan, run = linked(api, token, start, mode="custom")
    upload(api, token, run, points_body(start))
    assert finish(api, token, run, start + timedelta(seconds=40)).status_code == 200
    assert feedback(api, token, run).status_code == 200
    # A selected source can fall outside the ten most recent feedback entries.
    for _ in range(pg.MAX_HISTORY_FEEDBACKS):
        jobs.create_run(api, feeling="easy")
    window = jobs.future_window()
    response = api.request(
        "POST",
        f"/me/personal-plans/{plan['id']}/adjustments",
        token=token,
        json=jobs.body(
            window,
            uuid4(),
            feedback_run_id=run["id"],
            expected_content_version=1,
            expected_schedule_version=1,
        ),
    )
    assert response.status_code == 202, response.text
    contexts = []

    def model(_settings, context, constraints, ids):
        contexts.append(context)
        output = jobs.plan_output(window, citations=ids[:1])
        return jobs.FakeOutcome(plan=jobs.validated(output, constraints, ids))

    seams = Seams(model, pg.make_retrieve_fn(), lambda: embedder)
    state = jobs.run_worker(settings, seams, api)
    job = jobs.job_row(api, response.json()["job_id"])
    assert state == "ready", job.failure_code
    assert job.citations and {c["document_id"] for c in job.citations} == {str(doc)}
    assert job.result["citations"] == [job.citations[0]["chunk_id"]]
    assert len(job.history_snapshot["feedback"]) == pg.MAX_HISTORY_FEEDBACKS
    assert len(contexts[0]["feedback"]) <= 1200
    sent = json.loads(contexts[0]["feedback"])
    assert (
        sent["recent"]
        and sent["recent"] == job.history_snapshot["feedback"][: len(sent["recent"])]
    )
    source = sent["source"]
    assert source["run_id"] == run["id"] and source["feeling"] == "hard"
    path = f"/me/personal-plans/{plan['id']}"
    before = api.request("GET", path, token=token).json()
    assert before["items"][0]["completed_run_id"] == run["id"]
    rejected = api.request(
        "POST",
        f"/me/plan-adjustments/{job.id}/reject",
        token=token,
        json=jobs.decision_body(),
    )
    assert rejected.status_code == 200, rejected.text
    after = api.request("GET", path, token=token).json()
    assert before.pop("suggestions")[0]["decision"] == "pending"
    assert after.pop("suggestions")[0]["decision"] == "rejected"
    assert after == before


def test_real_daily_shift_invalidates_pending_adjustment(api, engine):
    jobs.use(api, jobs.settings_for())
    token = api.user()
    plan_id, job_id = jobs.seed_adjustment(api, token)
    path = f"/me/personal-plans/{plan_id}"
    first_day = jobs.future_window()[0]
    now = datetime.combine(first_day + timedelta(days=2), time(1), SHANGHAI)
    assert shift(engine, plan_id, now)["delay_days"] == 2
    assert shift(engine, plan_id, now)["processed"] == 0
    shifted = api.request("GET", path, token=token).json()
    assert shifted["schedule_version"] == 3
    response = api.request(
        "POST",
        f"/me/plan-adjustments/{job_id}/accept",
        token=token,
        json=jobs.decision_body(),
    )
    assert response.status_code == 409, response.text
    assert api.request("GET", path, token=token).json() == shifted


def test_legacy_demo_replay_still_supports_fixture_feedback(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start, recording_source="replay")
    upload(api, token, run, points_body(start))
    assert finish(api, token, run, start + timedelta(seconds=40)).status_code == 200
    assert feedback(api, token, run).status_code == 200
