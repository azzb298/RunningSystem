"""DEV-E02 job/adjustment persistence tests.

Real PostgreSQL schema creation is delegated to the shared ``engine`` fixture
(``TEST_DATABASE_URL``); it skips offline. Provider, retrieval and embedding
network calls are always injected/offline, so no credentials are needed.
"""

import hashlib
import os
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import (
    assistant_service,
    capabilities,
    plan_generation,
    plan_generation_routes,
)
from app import plan_generation as pg
from app import plan_generation_schemas as plan_schemas
from app import plan_generation_worker as worker
from app.config import Settings
from app.main import create_app
from app.models import (
    AccessToken,
    AssistantAdvice,
    ModelUsage,
    PersonalPlan,
    PlanGenerationJob,
    RunFeedback,
    RunSession,
    User,
    utcnow,
)
from app.plan_generation_schemas import (
    PlanConstraints,
    validate_generated_plan,
)
from tests.conftest import Client, seed

TEST_KEY = "fixture-credential-not-real"
TEST_BASE = "https://model.example.test/v1"


def settings_for(**overrides):
    values = {
        "_env_file": None,
        "app_env": "test",
        "auth_mode": "mock",
        "release_stage": "core",
        "database_url": os.environ.get("TEST_DATABASE_URL"),
        "plan_generation_enabled": True,
        "llm_provider": "openai-compatible",
        "llm_api_base": TEST_BASE,
        "llm_api_key": TEST_KEY,
        "llm_model": "runner-model-1",
        "llm_daily_calls": 20,
        "llm_daily_tokens": 30000,
        "embedding_provider": "disabled",
        "plan_rag_min_score": None,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def api(engine):
    with Session(engine) as db, db.begin():
        catalog = seed(db, "fixture-password-only")
    app = create_app(settings_for())
    client = Client(app, catalog)
    app.state.engine = engine
    return client


def use(api, settings):
    """Rebuild the whole app from ``settings`` (same DB/tokens/catalog).

    ``create_app`` captures config in its middleware/capability closures, so
    only replacing ``app.state.settings`` would leave gates reading the old
    config. The isolated engine and catalog are reused so tokens persisted in
    the DB stay valid.
    """

    replacement = create_app(settings)
    replacement.state.engine = api.app.state.engine
    api.app = replacement
    return api


def constraints(start: date, end: date, **overrides):
    allowed = tuple(
        start + timedelta(days=offset) for offset in range((end - start).days + 1)
    )
    payload = {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "allowed_training_dates": [day.isoformat() for day in allowed],
        "rest_dates": [],
        "max_session_distance_m": 10000.0,
        "max_session_duration_s": 7200.0,
        "max_consecutive_training_days": 3,
        "require_full_coverage": True,
        "max_rest_days": 7,
    }
    payload.update(overrides)
    return PlanConstraints.model_validate(payload)


def future_window(days=3):
    start = pg.shanghai_today() + timedelta(days=1)
    return start, start + timedelta(days=days - 1)


def plan_output(window, name="生成计划", goal="循序渐进", citations=()):
    start, end = window
    items = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        if offset == 2:
            items.append({"date": day.isoformat(), "kind": "rest", "target": None})
        else:
            items.append(
                {
                    "date": day.isoformat(),
                    "kind": "train",
                    "target": {"distance_m": 3000.0, "duration_s": 1800},
                }
            )
    return {
        "name": name,
        "goal": goal,
        "items": items,
        "reason": "根据用户约束生成的基础计划草稿",
        "citations": list(citations),
    }


def validated(values, constraints_value, citations=()):
    return validate_generated_plan(values, constraints_value, list(citations))


class FakeOutcome:
    def __init__(self, status="ok", plan=None, detail=None, usage=None):
        self.status = status
        self.plan = plan
        self.detail = detail
        self.model = "runner-model-1"
        self.attempts = 1
        self.duration_ms = 5
        self.usage = usage


class FakeUsage:
    prompt_tokens = 100
    completion_tokens = 50
    total_tokens = 150


class BigFakeUsage(FakeUsage):
    """Reported usage far above any worker reservation and the daily cap."""

    prompt_tokens = 40000
    completion_tokens = 20000
    total_tokens = 60000


class Seams:
    def __init__(self, outcome=None, hits=None, embedder=None):
        self.outcome = outcome
        self.hits = hits if hits is not None else []
        self.embedder = embedder
        self.calls = {"model": 0, "retrieve": 0, "embed": 0}

    def model_caller(self, settings, context, constraints_value, citations):
        self.calls["model"] += 1
        # Task-A signature: plain chunk-ID strings, never metadata dicts.
        assert isinstance(citations, list), type(citations)
        assert all(isinstance(item, str) for item in citations), citations
        if callable(self.outcome):
            return self.outcome(settings, context, constraints_value, citations)
        return self.outcome

    def retrieve_fn(self, db, query, embedder, *, top_k, min_score):
        self.calls["retrieve"] += 1
        return self.hits

    def embedder_factory(self):
        self.calls["embed"] += 1
        return self.embedder


def body(window, key, **overrides):
    payload = {
        "name": "我的计划",
        "goal": "按自己给的约束推进",
        "constraints": constraints(*window).model_dump(mode="json"),
        "request_key": str(key),
    }
    payload.update(overrides)
    return payload


def generate(api, token, window, key=None, **overrides):
    return api.request(
        "POST",
        "/me/personal-plans:generate",
        token=token,
        json=body(window, key or uuid.uuid4(), **overrides),
    )


def run_worker(settings, seams, api):
    return worker.run_once(settings, seams, engine=api.app.state.engine)


def job_row(api, job_id):
    with Session(api.app.state.engine) as db:
        return db.get(PlanGenerationJob, uuid.UUID(str(job_id)))


def job_json(api, token, job_id):
    response = api.request("GET", f"/me/assistant-jobs/{job_id}", token=token)
    return response


def job_url(job_id):
    return f"/me/assistant-jobs/{job_id}"


def create_run(api, feeling="moderate", valid=True, replay=False, user_id=None):
    """Insert an owned completed run (+feedback) for ``user_id`` (or newest)."""

    with Session(api.app.state.engine) as db, db.begin():
        if user_id is None:
            user = db.scalar(select(User).order_by(User.created_at.desc()).limit(1))
        else:
            user = db.get(User, user_id)
        session = RunSession(
            user_id=user.id,
            client_uuid=uuid.uuid4(),
            start_fingerprint="f" * 64,
            mode="free",
            snapshot={"recording_source": "replay"} if replay else {},
            state="completed",
            started_at=datetime.now(timezone.utc) - timedelta(days=1),
            ended_at=datetime.now(timezone.utc) - timedelta(days=1),
            statistics={"effective_distance_m": 5000},
            validity={
                "status": "valid" if valid else "invalid",
                "reasons": [] if valid else ["no_effective_distance"],
                "policy_version": "free-record-v1",
            },
        )
        db.add(session)
        db.flush()
        db.add(RunFeedback(session_id=session.id, feeling=feeling))
        return session.id


def user_id_for(api, token):
    """Resolve the REAL owner of ``token`` via its SHA256 token hash.

    Never "newest user": that breaks cross-user fixtures. Return the UUID as
    stored (no re-wrapping), so passing it to ``db.get``/``uuid.UUID`` works.
    """

    with Session(api.app.state.engine) as db:
        return db.scalar(
            select(AccessToken.user_id).where(
                AccessToken.token_hash == hashlib.sha256(
                    token.encode("utf-8")
                ).hexdigest()
            )
        )


def test_disabled_gate_rejects_and_capability_hidden(api):
    token = api.user()
    window = future_window()
    use(api, settings_for(plan_generation_enabled=False))
    response = generate(api, token, window)
    assert response.status_code == 409, response.text
    features = api.request("GET", "/capabilities", token=token).json()["features"]
    assert features["plan_generation"] is False
    assert features["run_feedback"] is False


def test_free_run_gate_and_saved_plans_still_readable(api):
    token = api.user()
    use(api, settings_for(release_stage="free_run"))
    assert generate(api, token, future_window()).status_code == 409
    job_id = uuid.uuid4()
    assert api.request("GET", "/me/assistant-jobs", token=token).status_code == 409
    assert (
        api.request("GET", job_url(job_id), token=token).status_code == 409
    )
    # Preserved legacy baseline: free_run keeps the entire personal-plan module
    # gated (409), including reads of already-saved plans.
    assert api.request("GET", "/me/personal-plans", token=token).status_code == 409

    # In core, saved plans stay readable even while plan generation is disabled.
    use(api, settings_for(plan_generation_enabled=False))
    assert generate(api, token, future_window()).status_code == 409
    plans = api.request("GET", "/me/personal-plans", token=token)
    assert plans.status_code == 200


def test_core_stage_keeps_old_assistant_gated(api):
    token = api.user()
    features = api.request("GET", "/capabilities", token=token).json()["features"]
    assert features["plan_generation"] is True
    assert features["run_feedback"] is True
    assert features["assistant"] is False


def test_generate_persists_pending_without_network(api):
    token = api.user()
    response = generate(api, token, future_window())
    assert response.status_code == 202, response.text
    data = response.json()
    assert data["state"] == "pending"
    row = job_row(api, data["job_id"])
    assert row.context_snapshot is None
    assert row.attempts == 0
    assert row.citations is None
    # A small default window reserves real (byte-bounded) tokens, well inside
    # the default daily cap instead of pessimistically reserving the max input.
    assert 0 < row.reserved_tokens < 30000
    assert row.reserved_calls == 1


def test_generate_idempotent_and_conflict(api):
    token = api.user()
    window = future_window()
    key = uuid.uuid4()
    first = generate(api, token, window, key)
    second = generate(api, token, window, key)
    assert first.status_code == second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]
    changed = generate(api, token, window, key, goal="换一个目标")
    assert changed.status_code == 409


def test_foreign_and_unauthenticated_are_rejected(api):
    owner = api.user("owner_a")
    other = api.user("runner_b")
    created = generate(api, owner, future_window())
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    assert api.request("GET", job_url(job_id), token=other).status_code == 404
    assert api.request("GET", job_url(job_id)).status_code == 401
    plan_id = created.json()["plan_id"]
    assert api.request(
        "GET", f"/me/personal-plans/{plan_id}", token=other
    ).status_code == 404


def test_worker_success_creates_ready_unconfirmed_draft(api):
    token = api.user()
    window = future_window()
    created = generate(api, token, window).json()
    settings = api.app.state.settings
    seams = Seams(
        outcome=FakeOutcome(
            plan=validated(plan_output(window), constraints(*window)),
            usage=FakeUsage(),
        )
    )
    assert run_worker(settings, seams, api) == "ready"
    assert seams.calls == {"model": 1, "retrieve": 0, "embed": 0}
    row = job_row(api, created["job_id"])
    assert row.state == "ready"
    assert row.draft_version_id is not None
    assert row.known_usage["total_tokens"] == 150
    plan = api.request(
        "GET", f"/me/personal-plans/{row.plan_id}", token=token
    ).json()
    assert plan["status"] == "draft"
    assert plan["items"] == []
    assert plan["suggestions"][0]["state"] == "ready"
    assert str(row.id) in plan["job_ids"]


def test_confirm_initial_and_replay(api):
    token = api.user()
    window = future_window()
    created = generate(api, token, window).json()
    seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(window), constraints(*window)))
    )
    assert run_worker(api.app.state.settings, seams, api) == "ready"
    row = job_row(api, created["job_id"])
    payload = {
        "draft_version_id": str(row.draft_version_id),
        "expected_content_version": 0,
        "expected_schedule_version": 0,
        "request_key": str(uuid.uuid4()),
    }
    url = f"/me/personal-plans/{created['plan_id']}/confirm"
    first = api.request("POST", url, token=token, json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "active"
    again = api.request("POST", url, token=token, json=payload)
    assert again.status_code == 200
    assert again.json()["content_version"] == first.json()["content_version"]
    assert job_row(api, created["job_id"]).decision == "accepted"


def test_provider_failure_is_safe_and_rolls_back(api):
    token = api.user()
    created = generate(api, token, future_window()).json()

    def boom(*_args):
        raise RuntimeError("provider body leak")

    seams = Seams(outcome=boom)
    assert run_worker(api.app.state.settings, seams, api) == "failed"
    row = job_row(api, created["job_id"])
    assert row.draft_version_id is None
    assert "provider body leak" not in (row.failure_message or "")
    plan = api.request(
        "GET", f"/me/personal-plans/{created['plan_id']}", token=token
    ).json()
    assert plan["versions"] == []


def test_malformed_output_fails_independently(api):
    token = api.user()
    window = future_window()
    created = generate(api, token, window).json()
    constraints_value = constraints(*window)
    real_plan = validated(plan_output(window), constraints_value)
    # The provider calls are genuine, but its citation list is corrupted after
    # validation, exactly like a provider returning citations the validator
    # never saw. The worker must re-check against the ACTUAL stored retrieval
    # (no evidence => no citation may be claimed), despite ``status == ok``.
    ghost_plan = real_plan.model_copy(update={"citations": ("chunk-ghost-1",)})
    seams = Seams(outcome=FakeOutcome(plan=ghost_plan))
    assert run_worker(api.app.state.settings, seams, api) == "failed"
    row = job_row(api, created["job_id"])
    assert row.failure_code.startswith("ingest_"), row.failure_code
    assert row.draft_version_id is None


def test_history_filters_other_user_invalid_and_replay(api):
    token = api.user()
    other = api.user("runner_z")
    other_id = user_id_for(api, other)
    mine = user_id_for(api, token)
    valid_id = create_run(api, user_id=mine)
    create_run(api, valid=False, user_id=mine)
    create_run(api, replay=True, user_id=mine)
    create_run(api, user_id=other_id)
    with Session(api.app.state.engine) as db:
        snapshot = pg.history_snapshot(db, db.get(User, mine))
    assert [run["id"] for run in snapshot["runs"]] == [str(valid_id)]
    assert snapshot["feedback"][0]["run_id"] == str(valid_id)


def test_rag_uses_real_dict_sources_and_fails_safely(api):
    token = api.user()
    window = future_window()
    settings = use(
        api, settings_for(plan_rag_min_score=0.5, embedding_provider="disabled")
    ).app.state.settings
    created = generate(api, token, window).json()
    hit = {
        "chunk_id": "chunk-published-1",
        "document_id": "doc-1",
        "source_key": "kb-safety",
        "source_url": None,
        "version": "3",
        "title": "安全提示",
        "start_offset": 10,
        "end_offset": 40,
        "body": "保持循序渐进，注意休息。",
        "score": 0.82,
        "embedding_model": "embed-1",
        "embedding_revision": "r1",
    }
    seams = Seams(
        outcome=FakeOutcome(
            plan=validated(
                plan_output(window, citations=["chunk-published-1"]),
                constraints(*window),
                citations=["chunk-published-1"],
            )
        ),
        hits=[hit],
        embedder=object(),
    )
    assert run_worker(settings, seams, api) == "ready"
    row = job_row(api, created["job_id"])
    assert row.citations == [hit]
    assert row.missing_evidence is False

    created2 = generate(api, token, window).json()

    def broken(*_args, **_kwargs):
        raise RuntimeError("index down")

    seams2 = Seams(embedder=object())
    seams2.retrieve_fn = broken
    assert run_worker(settings, seams2, api) == "failed"
    assert job_row(api, created2["job_id"]).citations is None


def test_unconfigured_evidence_allows_uncited_draft(api):
    token = api.user()
    window = future_window()
    created = generate(api, token, window).json()
    seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(window), constraints(*window)))
    )
    assert run_worker(api.app.state.settings, seams, api) == "ready"
    row = job_row(api, created["job_id"])
    assert row.missing_evidence is True
    assert row.evidence_notice


def test_lease_expiry_never_recalls_or_rebills(api):
    token = api.user()
    created = generate(api, token, future_window()).json()
    settings = api.app.state.settings
    with Session(api.app.state.engine) as db:
        claimed = worker.claim(db, settings, "claim-token-1")
        assert str(claimed) == created["job_id"]
    with Session(api.app.state.engine) as db:
        row = db.get(PlanGenerationJob, claimed)
        row.lease_until = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
    seams = Seams()
    assert run_worker(settings, seams, api) == "idle"
    assert seams.calls["model"] == 0
    row = job_row(api, created["job_id"])
    assert row.state == "failed"
    assert row.failure_code == "lease_expired"
    assert row.attempts == 1


def test_pending_survives_restart(api):
    token = api.user()
    created = generate(api, token, future_window()).json()
    restarted = create_app(settings_for())
    restarted.state.engine = api.app.state.engine
    fresh = Client(restarted, api.catalog)
    state = fresh.request(
        "GET", job_url(created["job_id"]), token=token
    ).json()["state"]
    assert state == "pending"


def test_budget_exhaustion(api):
    token = api.user()
    use(api, settings_for(llm_daily_calls=1))
    assert generate(api, token, future_window()).status_code == 202
    seams = Seams(
        outcome=FakeOutcome(status="timeout", detail="call_deadline")
    )
    run_worker(api.app.state.settings, seams, api)
    assert generate(api, token, future_window()).status_code == 429


def test_reject_then_generic_confirm_is_blocked(api):
    token = api.user()
    window = future_window()
    created = generate(api, token, window).json()
    seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(window), constraints(*window)))
    )
    assert run_worker(api.app.state.settings, seams, api) == "ready"
    row = job_row(api, created["job_id"])
    reject = {
        "expected_content_version": 0,
        "expected_schedule_version": 0,
        "request_key": str(uuid.uuid4()),
    }
    rejected = api.request(
        "POST",
        f"/me/plan-adjustments/{created['job_id']}/reject",
        token=token,
        json=reject,
    )
    assert rejected.status_code == 200, rejected.text
    bypass = api.request(
        "POST",
        f"/me/personal-plans/{created['plan_id']}/versions/"
        f"{row.draft_version_id}:confirm",
        token=token,
        json={
            "expected_content_version": 0,
            "expected_schedule_version": 0,
            "request_key": str(uuid.uuid4()),
        },
    )
    assert bypass.status_code == 409
    plan = api.request(
        "GET", f"/me/personal-plans/{created['plan_id']}", token=token
    )
    assert plan.json()["status"] == "draft"


def test_accept_then_reject_race_considers_once(api):
    token = api.user()
    window = future_window()
    created = generate(api, token, window).json()
    seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(window), constraints(*window)))
    )
    run_worker(api.app.state.settings, seams, api)
    payload = {
        "expected_content_version": 0,
        "expected_schedule_version": 0,
        "request_key": str(uuid.uuid4()),
    }
    accepted = api.request(
        "POST",
        f"/me/plan-adjustments/{created['job_id']}/accept",
        token=token,
        json=payload,
    )
    assert accepted.status_code == 200, accepted.text
    rejected = api.request(
        "POST",
        f"/me/plan-adjustments/{created['job_id']}/reject",
        token=token,
        json={**payload, "request_key": str(uuid.uuid4())},
    )
    assert rejected.status_code == 409


def test_real_llm_config_required(api):
    token = api.user()
    window = future_window()
    # Insecure (non-HTTPS) base is rejected as unavailable: service 503 with a
    # controlled code, and no job row is ever created.
    use(api, settings_for(llm_api_base="http://insecure.example.test/v1"))
    response = generate(api, token, window)
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "PLAN_GENERATION_UNAVAILABLE"
    with Session(api.app.state.engine) as db:
        assert db.scalar(select(PlanGenerationJob).limit(1)) is None
    # The mock provider can never produce a successful production plan.
    use(api, settings_for(llm_provider="mock"))
    mocked = generate(api, token, window)
    assert mocked.status_code == 503, mocked.text
    assert mocked.json()["error"]["code"] == "PLAN_GENERATION_UNAVAILABLE"
    with Session(api.app.state.engine) as db:
        assert db.scalar(select(PlanGenerationJob).limit(1)) is None


def test_capabilities_helper_disabled_by_default():
    features = capabilities.capabilities(Settings(_env_file=None, app_env="test"))[
        "features"
    ]
    assert features["plan_generation"] is False
    assert plan_generation_routes.router.prefix == "/api/v1"


def test_free_run_gate_disabled(api):
    token = api.user()
    use(api, settings_for(release_stage="free_run"))
    response = generate(api, token, future_window())
    assert response.status_code == 409
    assert api.request("GET", "/me/assistant-jobs", token=token).status_code == 409
    assert (
        api.request("GET", "/me/assistant-jobs/" + str(uuid.uuid4()), token=token)
        .status_code
        == 409
    )
    assert (
        api.request(
            "POST",
            f"/me/plan-adjustments/{uuid.uuid4()}/reject",
            token=token,
            json={
                "expected_content_version": 0,
                "expected_schedule_version": 0,
                "request_key": str(uuid.uuid4()),
            },
        ).status_code
        == 409
    )


def test_generate_persists_job_without_network(api):
    token = api.user()
    window = future_window()
    response = generate(api, token, window)
    assert response.status_code == 202, response.text
    data = response.json()
    assert data["state"] == "pending"
    row = job_row(api, data["job_id"])
    assert row.context_snapshot is None
    assert row.attempts == 0
    assert job_json(api, token, data["job_id"]).json()["state"] == "pending"


def seed_adjustment(api, token):
    """Active baseline plan + a ready adjustment suggestion; returns ids."""

    window = future_window()
    created = generate(api, token, window).json()
    seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(window), constraints(*window)))
    )
    engine = api.app.state.engine
    assert worker.run_once(api.app.state.settings, seams, engine=engine) == "ready"
    with Session(engine) as db:
        job = db.get(PlanGenerationJob, uuid.UUID(created["job_id"]))
        draft = str(job.draft_version_id)
        plan_id = str(job.plan_id)
    confirmed = api.request(
        "POST",
        f"/me/personal-plans/{plan_id}/confirm",
        token=token,
        json={
            "draft_version_id": draft,
            "expected_content_version": 0,
            "expected_schedule_version": 0,
            "request_key": str(uuid.uuid4()),
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    run_id = create_run(api)
    start, end = window
    later = (start + timedelta(days=1), end + timedelta(days=1))
    adjusted = api.request(
        "POST",
        f"/me/personal-plans/{plan_id}/adjustments",
        token=token,
        json={
            "name": "调整后的计划",
            "goal": "按反馈调整",
            "constraints": constraints(*later).model_dump(mode="json"),
            "request_key": str(uuid.uuid4()),
            "expected_content_version": 1,
            "expected_schedule_version": 1,
            "feedback_run_id": str(run_id),
        },
    )
    assert adjusted.status_code == 202, adjusted.text
    adjust_seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(later), constraints(*later)))
    )
    assert (
        worker.run_once(api.app.state.settings, adjust_seams, engine=engine)
        == "ready"
    )
    return plan_id, adjusted.json()["job_id"]


def decision_body():
    return {
        "expected_content_version": 1,
        "expected_schedule_version": 1,
        "request_key": str(uuid.uuid4()),
    }


def test_core_stage_enables_effective_feedback_but_not_analysis(api):
    token = api.user()
    run_id = create_run(api, feeling="easy")
    feedback = api.request(
        "POST",
        f"/runs/{run_id}/feedback",
        token=token,
        json={"feeling": "hard"},
    )
    assert feedback.status_code == 200, feedback.text
    assert feedback.json()["feeling"] == "hard"
    analysis = api.request("POST", f"/runs/{run_id}/analysis", token=token)
    assert analysis.status_code == 409
    features = api.request("GET", "/capabilities", token=token).json()["features"]
    assert features["plan_generation"] is True
    assert features["assistant"] is False
    assert features["fortune"] is False


def test_core_feedback_rejects_invalid_run(api):
    token = api.user()
    run_id = create_run(api, valid=False)
    response = api.request(
        "POST", f"/runs/{run_id}/feedback", token=token, json={"feeling": "hard"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_RUN"


def test_core_feedback_gated_when_capability_off(api):
    token = api.user()
    run_id = create_run(api)
    use(api, settings_for(plan_generation_enabled=False))
    response = api.request(
        "POST", f"/runs/{run_id}/feedback", token=token, json={"feeling": "hard"}
    )
    assert response.status_code == 409


def test_adjustment_accept_persists_jsonb_and_versions(api):
    token = api.user()
    plan_id, job_id = seed_adjustment(api, token)
    accepted = api.request(
        "POST",
        f"/me/plan-adjustments/{job_id}/accept",
        token=token,
        json=decision_body(),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["content_version"] == 2
    assert accepted.json()["schedule_version"] == 2
    with Session(api.app.state.engine) as db:
        job = db.get(PlanGenerationJob, uuid.UUID(job_id))
        assert job.state == "accepted" and job.decision == "accepted"
        # JSONB must hold a JSON string, never a raw UUID object.
        assert isinstance(job.result["version_id"], str)
        assert job.feedback_source["run_id"] == str(job.feedback_run_id)
    detail = api.request(
        "GET", f"/me/personal-plans/{plan_id}", token=token
    ).json()
    suggestion = [s for s in detail["suggestions"] if str(s["id"]) == job_id][0]
    assert suggestion["decision"] == "accepted"
    assert suggestion["before"]["items"] and suggestion["after"]["items"]


def shift_schedule(api, plan_id):
    """Simulate the automatic date shift bumping ``schedule_version``."""

    with Session(api.app.state.engine) as db, db.begin():
        plan = db.get(PersonalPlan, uuid.UUID(str(plan_id)))
        plan.schedule_version += 1
        plan.delay_days += 1
        return plan.schedule_version


def test_stale_reject_only_changes_suggestion(api):
    token = api.user()
    plan_id, job_id = seed_adjustment(api, token)
    shifted = shift_schedule(api, plan_id)
    before = api.request(
        "GET", f"/me/personal-plans/{plan_id}", token=token
    ).json()
    # Accept stays strict: the shifted plan no longer matches the job base.
    stale = api.request(
        "POST",
        f"/me/plan-adjustments/{job_id}/accept",
        token=token,
        json=decision_body(),
    )
    assert stale.status_code == 409, stale.text
    # One explicit reject payload (and key) is reused verbatim for the replay:
    # idempotence is per request_key, never "any new key on a decided job".
    reject_payload = decision_body()
    rejected = api.request(
        "POST",
        f"/me/plan-adjustments/{job_id}/reject",
        token=token,
        json=reject_payload,
    )
    assert rejected.status_code == 200, rejected.text
    replay = api.request(
        "POST",
        f"/me/plan-adjustments/{job_id}/reject",
        token=token,
        json=reject_payload,
    )
    assert replay.status_code == 200, replay.text
    changed = api.request(
        "POST",
        f"/me/plan-adjustments/{job_id}/reject",
        token=token,
        json={**reject_payload, "expected_schedule_version": 0},
    )
    assert changed.status_code == 409
    after = api.request("GET", f"/me/personal-plans/{plan_id}", token=token).json()
    assert after["schedule_version"] == shifted == before["schedule_version"]
    assert after["content_version"] == before["content_version"]
    assert after["delay_days"] == before["delay_days"]
    assert after["items"] == before["items"]
    with Session(api.app.state.engine) as db:
        job = db.get(PlanGenerationJob, uuid.UUID(job_id))
        assert job.state == "rejected" and job.decision == "rejected"


def test_pending_reservation_shares_legacy_daily_call_cap(api):
    token = api.user()
    key = uuid.uuid4()
    window = future_window()
    use(api, settings_for(llm_daily_calls=1))
    first = generate(api, token, window, key)
    assert first.status_code == 202, first.text
    row = job_row(api, first.json()["job_id"])
    # An unattempted pending job already holds a real (future) paid call.
    assert row.attempts == 0 and row.reserved_calls == 1
    assert generate(api, token, window, key).json()["job_id"] == first.json()[
        "job_id"
    ]
    assert generate(api, token, window).status_code == 429
    with Session(api.app.state.engine) as db:
        owner = db.get(User, user_id_for(api, token))
        calls, tokens = pg.reserved_today(db, owner, pg.shanghai_today())
    assert calls == 1 and tokens >= row.reserved_tokens


def test_accept_versions_must_match_job_base(api):
    token = api.user()
    _, job_id = seed_adjustment(api, token)
    payload = decision_body()
    payload["expected_content_version"] = 0
    stale = api.request(
        "POST",
        f"/me/plan-adjustments/{job_id}/accept",
        token=token,
        json=payload,
    )
    assert stale.status_code == 409


def test_concurrent_accept_and_reject_applies_once(api):
    token = api.user()
    plan_id, job_id = seed_adjustment(api, token)
    wall = threading.Barrier(2)
    results = {}

    def call(kind):
        wall.wait(timeout=10)
        results[kind] = api.request(
            "POST",
            f"/me/plan-adjustments/{job_id}/{kind}",
            token=token,
            json=decision_body(),
        )

    threads = [
        threading.Thread(target=call, args=(kind,)) for kind in ("accept", "reject")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    statuses = sorted(response.status_code for response in results.values())
    assert statuses.count(200) == 1, statuses
    assert set(statuses) <= {200, 409}, statuses
    with Session(api.app.state.engine) as db:
        decision = db.get(PlanGenerationJob, uuid.UUID(job_id)).decision
    assert decision in ("accepted", "rejected")
    detail = api.request(
        "GET", f"/me/personal-plans/{plan_id}", token=token
    ).json()
    assert detail["content_version"] == (2 if decision == "accepted" else 1)


def test_worker_claims_are_exclusive_across_connections(api):
    token = api.user()
    window = future_window()
    generate(api, token, window)
    generate(api, token, window)
    engine = api.app.state.engine
    wall = threading.Barrier(2)
    claimed = {}

    def take(name):
        with Session(engine) as db:
            wall.wait(timeout=10)
            claimed[name] = worker.claim(db, api.app.state.settings, name)

    threads = [
        threading.Thread(target=take, args=(name,))
        for name in ("worker-a", "worker-b")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    ids = [value for value in claimed.values() if value is not None]
    assert len(ids) == 2 and len(set(ids)) == 2


def test_network_call_runs_without_owner_lock(api):
    token = api.user()
    window = future_window()
    generate(api, token, window)
    user_id = user_id_for(api, token)
    engine = api.app.state.engine
    seen = {}

    def slow_model(settings, context, constraints_value, citations):
        # Another connection must get the owner row lock while the model call
        # is in flight: no lock may be held across the network.
        with Session(engine) as other:
            other.execute(
                select(User).where(User.id == user_id).with_for_update()
            ).one()
            seen["lock"] = True
            other.rollback()
        return FakeOutcome(plan=validated(plan_output(window), constraints(*window)))

    started = time.monotonic()
    seams = Seams(outcome=slow_model)
    assert worker.run_once(api.app.state.settings, seams, engine=engine) == "ready"
    assert seen["lock"] is True
    assert time.monotonic() - started < 60


def test_legacy_model_usage_counts_against_job_budget(api):
    token = api.user()
    user_id = user_id_for(api, token)
    with Session(api.app.state.engine) as db, db.begin():
        advice = AssistantAdvice(
            user_id=user_id,
            kind="pre_run",
            input_hash=uuid.uuid4().hex,
            input_data={},
            expires_at=utcnow() + timedelta(days=1),
        )
        db.add(advice)
        db.flush()
        db.add(
            ModelUsage(
                advice_id=advice.id,
                user_id=user_id,
                business_date=pg.shanghai_today(),
                provider="openai-compatible",
                reserved_tokens=1000,
            )
        )
    with Session(api.app.state.engine) as db:
        assert pg.reserved_today(db, db.get(User, user_id), pg.shanghai_today())[0] == 1
    use(api, settings_for(llm_daily_calls=1))
    assert generate(api, token, future_window()).status_code == 429


def test_over_reservation_usage_blocks_jobs_and_legacy(api):
    """Reconciled usage above the durable reservation consumes real quota.

    ``_record_usage`` raises ``reserved_tokens`` to the reported total when it
    exceeds the enqueue-time reservation; that larger persisted number must
    fund later E02 enqueues AND the legacy assistant from the same daily
    counters. A second pending job must then fail the shared call cap.
    """

    token = api.user()
    user_id = user_id_for(api, token)
    window = future_window()
    created = generate(api, token, window)
    assert created.status_code == 202, created.text
    # The reported usage (60000) exceeds both the durable worker reservation
    # and the 30000 daily token cap; no artificial reservation shrinking.
    seams = Seams(
        outcome=FakeOutcome(
            plan=validated(plan_output(window), constraints(*window)),
            usage=BigFakeUsage(),
        )
    )
    assert run_worker(api.app.state.settings, seams, api) == "ready"
    row = job_row(api, created.json()["job_id"])
    assert row.state == "ready"
    assert row.draft_version_id is not None
    assert row.known_usage["prompt_tokens"] == 40000
    assert row.known_usage["completion_tokens"] == 20000
    assert row.known_usage["total_tokens"] == 60000
    assert row.reserved_tokens == 60000
    with Session(api.app.state.engine) as db:
        calls, tokens = pg.reserved_today(
            db, db.get(User, user_id), pg.shanghai_today()
        )
    assert calls == 1
    assert tokens == 60000
    # Daily cap unchanged (30000) but actual reconciled usage already exceeds
    # it: the next E02 enqueue must be refused without any new spend.
    settings = settings_for()
    assert settings.llm_daily_tokens == 30000
    use(api, settings)
    refused = generate(api, token, window)
    assert refused.status_code == 429, refused.text
    advice_id = seed_advice(api, user_id)
    with Session(api.app.state.engine) as db:
        advice = db.get(AssistantAdvice, advice_id)
        original = assistant_service.call_provider
        calls = {"model": 0}

        def fake_provider(*args, **kwargs):
            calls["model"] += 1
            return ({"choice_id": "safe", "reason_codes": ["known"]}, "ok", 1, 10)

        assistant_service.call_provider = fake_provider
        try:
            result = assistant_service.resolve(db, api.app.state.settings, advice)
        finally:
            assistant_service.call_provider = original
        assert db.scalar(
            select(ModelUsage).where(ModelUsage.advice_id == advice_id)
        ) is None
    assert result["status"] == "budget_exhausted"
    assert calls["model"] == 0
    with Session(api.app.state.engine) as db:
        pending = db.scalar(
            select(PlanGenerationJob).where(
                PlanGenerationJob.user_id == user_id,
                PlanGenerationJob.state == "pending",
            )
        )
        assert pending is None


def seed_advice(api, user_id):
    """Persisted legacy advice whose model call would hit the shared budget."""

    with Session(api.app.state.engine) as db, db.begin():
        advice = AssistantAdvice(
            user_id=user_id,
            kind="pre_run",
            input_hash=uuid.uuid4().hex,
            input_data={
                "choices": [{"id": "safe", "headline": "固定事实"}],
                "facts": {"known": "来自数据库"},
            },
            expires_at=utcnow() + timedelta(days=1),
        )
        db.add(advice)
        db.flush()
        return advice.id


def test_pending_job_blocks_legacy_assistant_before_provider(api):
    token = api.user()
    user_id = user_id_for(api, token)
    use(api, settings_for(llm_daily_calls=1))
    assert generate(api, token, future_window()).status_code == 202
    advice_id = seed_advice(api, user_id)
    seams = Seams()
    settings = api.app.state.settings
    with Session(api.app.state.engine) as db:
        advice = db.get(AssistantAdvice, advice_id)
        original = assistant_service.call_provider

        def fake_provider(*args, **kwargs):
            seams.calls["model"] += 1
            return (
                {"choice_id": "safe", "reason_codes": ["known"]},
                "ok",
                1,
                10,
            )

        assistant_service.call_provider = fake_provider
        try:
            first = assistant_service.resolve(db, settings, advice)
            # Legacy renders its exact template fallback, never a paid call.
            assert first["status"] == "budget_exhausted"
            assert first["source"] == "template"
            assert seams.calls["model"] == 0
            assert (
                db.scalar(
                    select(ModelUsage).where(ModelUsage.advice_id == advice_id)
                )
                is None
            )
            # Freeing the shared reservation restores the legacy paid path.
            job = db.scalar(
                select(PlanGenerationJob).where(PlanGenerationJob.user_id == user_id)
            )
            db.delete(job)
            db.commit()
            fresh = db.get(AssistantAdvice, advice_id)
            fresh.state, fresh.result = "pending", None
            db.commit()
            resumed = assistant_service.resolve(db, settings, fresh)
            db.commit()
        finally:
            assistant_service.call_provider = original
    assert resumed["status"] == "ok"
    assert seams.calls["model"] == 1
    with Session(api.app.state.engine) as db:
        assert (
            db.scalar(select(ModelUsage).where(ModelUsage.advice_id == advice_id))
            is not None
        )


def test_history_summary_uses_shanghai_business_date(api):
    token = api.user()
    user_id = user_id_for(api, token)
    # 16:00 UTC is 00:00 the NEXT day in Shanghai; the raw UTC date is wrong.
    started = datetime(2026, 3, 1, 16, 0, tzinfo=timezone.utc)
    with Session(api.app.state.engine) as db, db.begin():
        session = RunSession(
            user_id=user_id,
            client_uuid=uuid.uuid4(),
            start_fingerprint="e" * 64,
            mode="free",
            snapshot={},
            state="completed",
            started_at=started,
            ended_at=started + timedelta(minutes=30),
            statistics={"effective_distance_m": 3000},
            validity={
                "status": "valid",
                "reasons": [],
                "policy_version": "free-record-v1",
            },
        )
        db.add(session)
    with Session(api.app.state.engine) as db:
        session = db.scalar(select(RunSession).limit(1))
        summary = plan_generation.run_summary(session)
    # Raw UTC would report 2026-03-01 (wrong business day).
    assert summary["date"] == "2026-03-02"
    assert started.date() == date(2026, 3, 1)


def test_restart_keeps_pending_jobs_and_reservations(api):
    token = api.user()
    first = generate(api, token, future_window())
    second = generate(api, token, future_window())
    assert first.status_code == second.status_code == 202
    restarted = create_app(api.app.state.settings)
    restarted.state.engine = api.app.state.engine
    fresh = Client(restarted, api.catalog)
    listed = fresh.request("GET", "/me/assistant-jobs", token=token).json()
    assert {str(item["id"]) for item in listed["items"]} == {
        first.json()["job_id"],
        second.json()["job_id"],
    }
    with Session(api.app.state.engine) as db:
        rows = db.scalars(
            select(PlanGenerationJob).where(
                PlanGenerationJob.user_id == user_id_for(api, token)
            )
        ).all()
        assert [row.state for row in rows] == ["pending", "pending"]
        assert all(row.attempts == 0 and row.reserved_tokens > 0 for row in rows)


def test_budget_refusal_never_calls_model_and_fails_job(api):
    token = api.user()
    window = future_window()
    # Enqueue under the default budget: the small serialized request reserves
    # real tokens well inside the cap.
    created = generate(api, token, window)
    assert created.status_code == 202, created.text
    payload = created.json()
    row = job_row(api, payload["job_id"])
    initial = int(row.reserved_tokens)
    assert 0 < initial < 30000
    # Now cap the day above the saved initial reservation but far below the
    # enlarged actual request produced at worker time.
    use(api, settings_for(llm_daily_tokens=initial + 500))
    settings = api.app.state.settings
    assert settings.llm_daily_tokens == initial + 500
    huge = {f"note_{index}": "上下文" * 200 for index in range(80)}
    original = worker._prepare_context

    def prefilled(*args, **kwargs):
        prepared = original(*args, **kwargs)
        # Bounded enlargement AFTER preflight, BEFORE the durable top-up: the
        # exact request must therefore be refused before any paid call.
        prepared[1].update(huge)
        return prepared

    seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(window), constraints(*window)))
    )
    worker._prepare_context = prefilled
    try:
        assert run_worker(settings, seams, api) == "failed"
    finally:
        worker._prepare_context = original
    assert seams.calls["model"] == 0
    row = job_row(api, payload["job_id"])
    assert row.state == "failed"
    assert row.failure_code.startswith("budget_"), row.failure_code
    assert row.draft_version_id is None
    plan = api.request(
        "GET", f"/me/personal-plans/{payload['plan_id']}", token=token
    ).json()
    assert plan["versions"] == []
    assert plan["items"] == []


def test_expired_budget_day_fails_before_embedding(api):
    token = api.user()
    window = future_window()
    use(api, settings_for(plan_rag_min_score=0.5, embedding_provider="disabled"))
    created = generate(api, token, window).json()
    job_uuid = uuid.UUID(created["job_id"])
    with Session(api.app.state.engine) as db:
        row = db.get(PlanGenerationJob, job_uuid)
        row.business_date = row.business_date - timedelta(days=1)
        db.commit()
    seams = Seams(outcome=FakeOutcome(plan=None), hits=[], embedder=object())
    assert run_worker(api.app.state.settings, seams, api) == "failed"
    assert seams.calls == {"model": 0, "retrieve": 0, "embed": 0}
    row = job_row(api, created["job_id"])
    assert row.state == "failed"
    assert row.business_date != pg.shanghai_today()


def test_sparse_allowed_dates_matches_provider_output_cap():
    # Output reservation must use the provider's full span, never only the
    # (few) allowed dates actually requested by the user.
    window = future_window(7)
    sparse = constraints(
        window[0],
        window[1],
        allowed_training_dates=[window[0].isoformat()],
    )
    assert pg.max_output_tokens_for(sparse) == pg.exact_output_tokens(sparse)
    assert sparse.span_days == 7


def test_generic_confirm_gated_when_plan_generation_off(api):
    token = api.user()
    window = future_window()
    key = uuid.uuid4()
    created = generate(api, token, window, key).json()
    seams = Seams(
        outcome=FakeOutcome(plan=validated(plan_output(window), constraints(*window)))
    )
    assert run_worker(api.app.state.settings, seams, api) == "ready"
    row = job_row(api, created["job_id"])
    # A manual draft on the same DB must keep confirming while the feature is off.
    manual = api.request(
        "POST",
        "/me/personal-plans/drafts",
        token=token,
        json={
            "plan_id": None,
            "name": "手动计划",
            "goal": "手动",
            "expected_content_version": 0,
            "expected_schedule_version": 0,
            "items": [
                {
                    "date": (pg.shanghai_today() + timedelta(days=1)).isoformat(),
                    "kind": "train",
                    "target": {"distance_m": 2000.0, "duration_s": 900},
                }
            ],
            "request_key": str(uuid.uuid4()),
        },
    )
    assert manual.status_code == 201, manual.text
    manual_body = manual.json()
    use(api, settings_for(plan_generation_enabled=False))
    bypass = api.request(
        "POST",
        f"/me/personal-plans/{created['plan_id']}/versions/"
        f"{row.draft_version_id}:confirm",
        token=token,
        json={
            "expected_content_version": 0,
            "expected_schedule_version": 0,
            "request_key": str(uuid.uuid4()),
        },
    )
    assert bypass.status_code == 409, bypass.text
    assert job_row(api, created["job_id"]).state == "ready"
    still_manual = api.request(
        "POST",
        f"/me/personal-plans/{manual_body['plan_id']}/versions/"
        f"{manual_body['draft']['id']}:confirm",
        token=token,
        json={
            "expected_content_version": 0,
            "expected_schedule_version": 0,
            "request_key": str(uuid.uuid4()),
        },
    )
    assert still_manual.status_code == 200, still_manual.text
    assert still_manual.json()["status"] == "active"


def test_empty_selected_citations_keeps_retrieval_and_notice(api):
    token = api.user()
    window = future_window()
    settings = use(
        api, settings_for(plan_rag_min_score=0.5, embedding_provider="disabled")
    ).app.state.settings
    created = generate(api, token, window).json()
    hit = {
        "chunk_id": "chunk-published-2",
        "document_id": "doc-2",
        "source_key": "kb-recovery",
        "source_url": None,
        "version": "1",
        "title": "恢复提示",
        "start_offset": 0,
        "end_offset": 20,
        "body": "训练后注意恢复。",
        "score": 0.71,
        "embedding_model": "embed-1",
        "embedding_revision": "r1",
    }
    # Retrieval finds a published chunk, but the model selects no citation:
    # the validated draft must carry the explicit no-evidence notice.
    plan = validated(
        plan_output(window), constraints(*window), citations=[hit["chunk_id"]]
    )
    empty = plan.model_copy(
        update={
            "citations": (),
            "missing_evidence": True,
            "evidence_notice": plan_schemas.EVIDENCE_NOTICE,
        }
    )
    seams = Seams(outcome=FakeOutcome(plan=empty), hits=[hit], embedder=object())
    assert plan_schemas.EVIDENCE_NOTICE
    assert run_worker(settings, seams, api) == "ready"
    row = job_row(api, created["job_id"])
    assert row.citations == [hit]
    assert row.missing_evidence is True
    assert row.evidence_notice
    assert row.result["citations"] == []
