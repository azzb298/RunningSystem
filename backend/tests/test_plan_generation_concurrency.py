"""DEV-E02 real-connection worker concurrency tests.

The PostgreSQL ``engine`` comes from the parent ``conftest`` fixture and the
:func:`api` fixture below forwards to ``test_plan_generation_jobs.api`` under a
different function name (no fixture-name shadowing / duplicate imports). The
native ``e02_jobs`` test id does not collect this module; the host full suite
does.
"""

import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import plan_generation_worker as worker
from app.models import (
    PersonalPlan,
    PersonalPlanItem,
    PersonalPlanVersion,
    PlanGenerationJob,
)
from tests import test_plan_generation_jobs as jobs


@pytest.fixture(name="api")
def fixture_api(engine):
    # ``jobs.api`` is itself a fixture function: call the wrapped body with the
    # parent engine instead of importing/rebinding a same-named fixture.
    return jobs.api.__wrapped__(engine)


def _release(threads, release):
    release.set()
    for thread in threads:
        thread.join(timeout=60)


def _ready_outcome(window):
    return jobs.FakeOutcome(
        plan=jobs.validated(jobs.plan_output(window), jobs.constraints(*window))
    )


def test_second_worker_idle_while_provider_blocked(api, engine):
    token = api.user()
    window = jobs.future_window()
    created = jobs.generate(api, token, window).json()
    settings = api.app.state.settings
    inside, release = threading.Event(), threading.Event()
    result, calls = {}, []

    def blocked_provider(_settings, _context, _constraints, _citations):
        calls.append(1)
        inside.set()
        assert release.wait(timeout=30), "provider was never released"
        return _ready_outcome(window)

    first = threading.Thread(
        target=lambda: result.setdefault(
            "state",
            worker.run_once(settings, jobs.Seams(outcome=blocked_provider), engine),
        )
    )
    first.start()
    second_result = {}
    try:
        assert inside.wait(timeout=30), "first worker never reached the provider"
        second_seams = jobs.Seams(outcome=_ready_outcome(window))
        second = threading.Thread(
            target=lambda: second_result.setdefault(
                "state", worker.run_once(settings, second_seams, engine)
            )
        )
        second.start()
        second.join(timeout=30)
        assert not second.is_alive()
        # The leased job is invisible to the second worker: idle, zero calls.
        assert second_result == {"state": "idle"}, second_result
        assert second_seams.calls["model"] == 0
    finally:
        _release([first], release)
    assert result == {"state": "ready"}, result
    assert len(calls) == 1
    row = jobs.job_row(api, created["job_id"])
    assert row.state == "ready" and row.draft_version_id is not None


def test_expired_claim_late_reply_cannot_publish(api, engine):
    token = api.user()
    window = jobs.future_window()
    created = jobs.generate(api, token, window).json()
    job_id = uuid.UUID(created["job_id"])
    settings = api.app.state.settings
    inside, release = threading.Event(), threading.Event()
    result, calls = {}, []

    def blocked_provider(_settings, _context, _constraints, _citations):
        calls.append(1)
        inside.set()
        assert release.wait(timeout=30), "provider was never released"
        return _ready_outcome(window)

    first = threading.Thread(
        target=lambda: result.setdefault(
            "state",
            worker.run_once(settings, jobs.Seams(outcome=blocked_provider), engine),
        )
    )
    first.start()
    try:
        assert inside.wait(timeout=30), "first worker never reached the provider"
        # Lease expires mid-flight; a second worker marks it interrupted without
        # re-calling the provider (the first request may already be billed).
        with Session(engine) as db, db.begin():
            db.get(PlanGenerationJob, job_id).lease_until = datetime.now(
                timezone.utc
            ) - timedelta(seconds=5)
        sweeper = jobs.Seams()
        assert worker.run_once(settings, sweeper, engine) == "idle"
        assert sweeper.calls["model"] == 0
        row = jobs.job_row(api, created["job_id"])
        assert row.state == "failed" and row.failure_code == "lease_expired"
        assert row.attempts == 1
    finally:
        _release([first], release)
    # The late reply arrives after the failure and must be dropped.
    assert result == {"state": "lost"}, result
    assert len(calls) == 1
    row = jobs.job_row(api, created["job_id"])
    assert row.state == "failed" and row.failure_code == "lease_expired"
    assert row.draft_version_id is None
    assert row.worker_token is None and row.lease_until is None
    with Session(engine) as db:
        plan = db.get(PersonalPlan, uuid.UUID(created["plan_id"]))
        assert plan.status == "draft"
        assert plan.content_version == 0 and plan.schedule_version == 0
        assert (
            db.scalar(
                select(func.count(PersonalPlanVersion.id)).where(
                    PersonalPlanVersion.plan_id == plan.id
                )
            )
            == 0
        )
    detail = api.request(
        "GET", f"/me/personal-plans/{created['plan_id']}", token=token
    ).json()
    assert detail["status"] == "draft"
    assert detail["items"] == []
    assert detail["versions"] == []
    assert {item["state"] for item in detail["suggestions"]} == {"failed"}


def test_late_retrieval_never_rewrites_expired_claim(api, engine):
    """Late retrieval/context persistence must not touch a lost claim."""

    token = api.user()
    window = jobs.future_window()
    settings = jobs.use(
        api, jobs.settings_for(plan_rag_min_score=0.5, embedding_provider="disabled")
    ).app.state.settings
    created = jobs.generate(api, token, window).json()
    job_id = uuid.UUID(created["job_id"])
    inside, release = threading.Event(), threading.Event()
    result, calls = {}, []

    def slow_retrieve(_db, _query, _embedder, *, top_k, min_score):
        inside.set()
        assert release.wait(timeout=30), "retrieval was never released"
        return [
            {
                "chunk_id": "chunk-late-1",
                "document_id": "doc-late",
                "source_key": "kb-late",
                "source_url": None,
                "version": "1",
                "title": "迟到证据",
                "start_offset": 0,
                "end_offset": 10,
                "body": "迟到证据正文",
                "score": 0.9,
                "embedding_model": "embed-1",
                "embedding_revision": "r1",
            }
        ]

    def model_caller(*_args):
        calls.append(1)
        return _ready_outcome(window)

    seams = jobs.Seams(outcome=model_caller, embedder=object())
    seams.retrieve_fn = slow_retrieve
    first = threading.Thread(
        target=lambda: result.setdefault(
            "state", worker.run_once(settings, seams, engine)
        )
    )
    first.start()
    try:
        assert inside.wait(timeout=30), "retrieval was never reached"
        # Another worker expires the blocked claim and fails it.
        with Session(engine) as db, db.begin():
            db.execute(
                update(PlanGenerationJob)
                .where(PlanGenerationJob.id == job_id)
                .values(lease_until=datetime.now(timezone.utc) - timedelta(seconds=5))
            )
        assert worker.run_once(settings, jobs.Seams(), engine) == "idle"
        row = jobs.job_row(api, created["job_id"])
        assert row.state == "failed" and row.failure_code == "lease_expired"
        failed_at = row.updated_at
    finally:
        _release([first], release)
    # The late retrieval result is dropped without any write or paid call.
    assert result == {"state": "lost"}, result
    assert calls == []
    row = jobs.job_row(api, created["job_id"])
    assert row.state == "failed" and row.failure_code == "lease_expired"
    assert row.worker_token is None and row.lease_until is None
    assert row.updated_at == failed_at
    assert row.context_snapshot is None and row.citations is None
    assert row.draft_version_id is None
    with Session(engine) as db:
        plan = db.get(PersonalPlan, uuid.UUID(created["plan_id"]))
        assert plan.content_version == 0 and plan.schedule_version == 0
        assert db.scalar(select(PersonalPlanItem).limit(1)) is None


def test_pending_reservations_count_against_daily_calls(api):
    """Pending (unattempted) reservations already consume the daily cap."""

    token = api.user()
    window = jobs.future_window()
    jobs.use(api, jobs.settings_for(llm_daily_calls=1))
    first = jobs.generate(api, token, window)
    assert first.status_code == 202, first.text
    job_id = first.json()["job_id"]
    row = jobs.job_row(api, job_id)
    assert row.attempts == 0 and row.reserved_calls == 1
    # A different request key is refused before any worker/model/embedding ran.
    assert jobs.generate(api, token, window).status_code == 429
    # Server-side accounting agrees: the pending reservation is counted.
    with Session(api.app.state.engine) as db:
        owner = db.get(jobs.User, jobs.user_id_for(api, token))
        calls, tokens = jobs.pg.reserved_today(db, owner, jobs.pg.shanghai_today())
    assert calls == 1 and tokens >= row.reserved_tokens
