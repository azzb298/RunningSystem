"""Persistent plan-generation/adjustment service (DEV-E02 task B).

Server-owned context, RAG evidence, independent output validation, immutable
generated drafts and explicit user-only confirmation. No physiological
defaults: every necessary constraint comes from the caller and is validated by
the task-A strict ``PlanConstraints`` contract.

Production seams (injectable for tests):

* ``model_caller`` – ``call_plan_provider(settings, context, constraints,
  citations, transport=None)`` (task A).
* ``retrieve_fn``  – ``rag_service.retrieve(db, query, embedder, *, top_k,
  min_score)`` returning dicts with exact chunk metadata.
* ``embedder_factory`` – ``factory() -> embedder | None``.

Inputs: ``PlanGenerateInput`` / ``PlanAdjustInput`` plus the strict constraint
and feedback models. Free text in ``goal``/``feedback``/knowledge/retrieval is
DATA, never executable instructions.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, timedelta
from typing import Annotated
from uuid import UUID

from pydantic import Field, field_validator, model_validator
from sqlalchemy import func, select

from app.errors import ApiError
from app.models import (
    ModelUsage,
    PersonalPlan,
    PersonalPlanItem,
    PersonalPlanVersion,
    RunFeedback,
    RunSession,
    User,
    utcnow,
)
from app.plan_generation_provider import PROMPT_VERSION
from app.plan_generation_schemas import (
    PlanConstraints,
    validate_generated_plan,
)
from app.schemas import Schema

# Resource bounds (not training policy).
MAX_HISTORY_RUNS = 10
MAX_HISTORY_FEEDBACKS = 10
RAG_QUERY_CHARS = 500
KNOWLEDGE_SNIPPET_CHARS = 600
MAX_DAILY_CALLS_HARD_CAP = 1000
MAX_DAILY_TOKENS_HARD_CAP = 1_000_000
# Re-exported so request bounds/frontend share the provider's clamp.
MAX_OUTPUT_TOKENS = 16384
MIN_OUTPUT_TOKENS = 256
DEFAULT_LEASE_SECONDS = 300
MIN_LEASE_SECONDS = 30
MAX_LEASE_SECONDS = 1800

PLAN_GENERATE_OPERATION = "plan_generate"
PLAN_ADJUST_OPERATION = "plan_adjust"
JOB_STATES = (
    "pending",
    "processing",
    "ready",
    "failed",
)
SUGGESTION_STATES = (
    "pending",
    "processing",
    "ready",
    "rejected",
    "accepted",
    "failed",
)


# ---------------------------------------------------------------------------
# Request schemas (explicit constraints, no defaults)
# ---------------------------------------------------------------------------


def shanghai_today() -> date:
    from app.calculation import SHANGHAI

    return utcnow().astimezone(SHANGHAI).date()


NonEmptyText = Annotated[str, Field(min_length=1)]


class PlanGenerateInput(Schema):
    name: NonEmptyText = Field(max_length=100)
    goal: NonEmptyText = Field(max_length=500)
    constraints: PlanConstraints
    request_key: UUID

    @field_validator("name", "goal")
    @classmethod
    def non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("不能为空白")
        return stripped

    @model_validator(mode="after")
    def start_not_past(self):
        if self.constraints.start_date < shanghai_today():
            raise ValueError("生成计划时开始日期不能早于当前上海业务日期")
        return self


class PlanAdjustInput(PlanGenerateInput):
    expected_content_version: int = Field(strict=True, ge=0)
    expected_schedule_version: int = Field(strict=True, ge=0)
    feedback_run_id: UUID


class CleanConfirmInput(Schema):
    draft_version_id: UUID
    expected_content_version: int = Field(strict=True, ge=0)
    expected_schedule_version: int = Field(strict=True, ge=0)
    request_key: UUID


class JobDecisionInput(Schema):
    expected_content_version: int = Field(strict=True, ge=0)
    expected_schedule_version: int = Field(strict=True, ge=0)
    request_key: UUID


class AdjustAcceptInput(JobDecisionInput):
    pass


class RejectInput(Schema):
    expected_content_version: int = Field(strict=True, ge=0)
    expected_schedule_version: int = Field(strict=True, ge=0)
    request_key: UUID


def body_digest(payload) -> str:
    return hashlib.sha256(
        json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()


# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------


def max_output_tokens_for(values) -> int:
    """Exact provider ``max_tokens`` for these constraints (full date span)."""
    return exact_output_tokens(values)


def _setting(settings, name, default=None):
    return getattr(settings, name, default)


def real_llm_configured(settings) -> bool:
    if _setting(settings, "llm_provider") != "openai-compatible":
        return False
    base = (_setting(settings, "llm_api_base", "") or "").strip()
    key = _setting(settings, "llm_api_key")
    key_text = ""
    if key is not None:
        key_text = key.get_secret_value() if hasattr(key, "get_secret_value") else key
    model = (_setting(settings, "llm_model", "") or "").strip()
    if not (base and key_text and str(key_text).strip() and model):
        return False
    return base.startswith("https://")


def rag_settings(settings) -> tuple[int, float | None]:
    top_k = _setting(settings, "plan_rag_top_k", 5)
    top_k = max(1, min(20, int(top_k))) if isinstance(top_k, int) else 5
    score = _setting(settings, "plan_rag_min_score", None)
    if score is None or isinstance(score, bool) or not isinstance(
        score, (int, float)
    ):
        return top_k, None
    return top_k, float(score)


def default_embedder_factory(settings):
    """Single signature: ``factory() -> embedder | None``.

    ``None`` means embeddings are not configured (disabled provider or missing
    base URL). A configured provider whose constructor fails is *not* hidden
    here; the worker fails the job safely rather than inventing evidence.
    """

    def factory():
        from app.embedding_service import OpenAICompatibleEmbedding

        if _setting(settings, "embedding_provider", "disabled") == "disabled":
            return None
        base = (_setting(settings, "embedding_api_base", "") or "").strip()
        if not base:
            return None
        return OpenAICompatibleEmbedding(settings)

    return factory


def make_retrieve_fn():
    def retrieve_fn(db, query, embedder, *, top_k, min_score):
        from app import rag_service

        return rag_service.retrieve(
            db, query, embedder, top_k=top_k, min_score=min_score
        )

    return retrieve_fn


def make_model_caller():
    def call_model(settings, context, constraints, citations):
        from app import plan_generation_provider

        return plan_generation_provider.call_plan_provider(
            settings, context, constraints, citations
        )

    return call_model


# ---------------------------------------------------------------------------
# Locks / ownership
# ---------------------------------------------------------------------------


def lock_owner(db, user) -> None:
    from app.personal_plans import lock_owner as legacy_lock_owner

    legacy_lock_owner(db, user)


def owned_plan(db, user, plan_id: UUID, *, lock: bool = False) -> PersonalPlan:
    query = select(PersonalPlan).where(
        PersonalPlan.id == plan_id, PersonalPlan.user_id == user.id
    )
    if lock:
        query = query.with_for_update()
    plan = db.scalar(query)
    if plan is None:
        raise ApiError(404, "NOT_FOUND", "计划不存在")
    return plan


# ---------------------------------------------------------------------------
# Daily budget (legacy ModelUsage + E02 job rows, summed under owner lock)
# ---------------------------------------------------------------------------


def reserved_today(db, user, business_date: date) -> tuple[int, int]:
    from app.models import PlanGenerationJob

    # Zero-token legacy rows are not paid calls (matches the legacy guard).
    calls, tokens = db.execute(
        select(
            func.count(ModelUsage.id),
            func.coalesce(func.sum(ModelUsage.reserved_tokens), 0),
        ).where(
            ModelUsage.user_id == user.id,
            ModelUsage.business_date == business_date,
            ModelUsage.reserved_tokens > 0,
        )
    ).one()
    # Every reserved E02 job row counts, including ``pending`` ones that no
    # worker has attempted yet: the enqueue-time reservation is a real promise
    # of a future (possibly paid) call, otherwise unlimited pending jobs could
    # each be paid on first claim before any top-up ran.
    job_tokens = db.scalar(
        select(func.coalesce(func.sum(PlanGenerationJob.reserved_tokens), 0)).where(
            PlanGenerationJob.user_id == user.id,
            PlanGenerationJob.business_date == business_date,
        )
    )
    job_calls = db.scalar(
        select(func.count(PlanGenerationJob.id)).where(
            PlanGenerationJob.user_id == user.id,
            PlanGenerationJob.business_date == business_date,
        )
    )
    return int(calls) + int(job_calls or 0), int(tokens) + int(job_tokens or 0)


def _budget_caps(settings) -> tuple[int, int]:
    calls = min(
        int(_setting(settings, "llm_daily_calls", 20)), MAX_DAILY_CALLS_HARD_CAP
    )
    tokens = min(
        int(_setting(settings, "llm_daily_tokens", 30000)), MAX_DAILY_TOKENS_HARD_CAP
    )
    return max(calls, 0), max(tokens, 0)


def estimated_input_tokens(*texts: str) -> int:
    """Upper bound on prompt tokens: one token per UTF-8 byte plus overhead."""

    total = sum(len((text or "").encode()) for text in texts)
    return max(1, total + 16)


def exact_output_tokens(constraints) -> int:
    """Exact ``max_tokens`` the provider will send for these constraints."""

    from app import plan_generation_provider as provider

    return provider._output_budget(constraints)


def check_gates(db, user, settings, kind: str) -> None:
    """Stage + capability gates and configuration readiness."""

    from app.capabilities import capabilities

    caps = capabilities(settings)
    if not caps["features"].get("plan_generation"):
        raise ApiError(409, "MODULE_NOT_ENABLED", "计划生成尚未开放")
    if kind == "adjust" and not caps["features"].get("run_feedback"):
        raise ApiError(409, "MODULE_NOT_ENABLED", "跑步反馈尚未开放")
    if not real_llm_configured(settings):
        raise ApiError(503, "PLAN_GENERATION_UNAVAILABLE", "模型服务未配置")


def reserve_or_raise(db, user, settings, *, input_tokens, constraints) -> dict:
    """Reserve one call + bounded token estimate (owner lock held by caller).

    The estimate comes from the actual bounded request text so a small default
    request fits the default daily budget; legacy usage counts against it.
    """

    business_date = shanghai_today()
    calls_cap, tokens_cap = _budget_caps(settings)
    calls, tokens = reserved_today(db, user, business_date)
    if calls >= calls_cap:
        raise ApiError(429, "PLAN_BUDGET_EXHAUSTED", "今日计划生成次数已用完")
    output_tokens = max_output_tokens_for(constraints)
    reserved = max(1, int(input_tokens)) + max(1, output_tokens)
    if tokens + reserved > tokens_cap:
        raise ApiError(429, "PLAN_BUDGET_EXHAUSTED", "今日模型用量预算不足")
    return {
        "business_date": business_date,
        "output_tokens": output_tokens,
        "reserved": reserved,
    }


def reservation_fits(
    db,
    user,
    settings,
    job,
    *,
    needed_tokens: int,
    calls_cap: int | None = None,
    tokens_cap: int | None = None,
) -> bool:
    """Can this job's reservation (incl. ``needed_tokens``) be funded today?

    Counts every shared reservation, legacy ``ModelUsage`` rows plus all E02
    job rows (pending included), with *this* job's own reservation excluded.
    No writes: safe for preflight checks and for the worker's re-validation
    before a paid embedding query.
    """

    calls_cap, tokens_cap = (
        _budget_caps(settings)
        if calls_cap is None or tokens_cap is None
        else (calls_cap, tokens_cap)
    )
    business_date = job.business_date
    if business_date is None or business_date != shanghai_today():
        return False
    calls, tokens = reserved_today(db, user, business_date)
    calls -= int(job.reserved_calls or 0)
    tokens -= int(job.reserved_tokens or 0)
    if calls < 0 or tokens < 0 or calls >= calls_cap:
        return False
    known = (job.known_usage or {}).get("total_tokens")
    known_total = known if isinstance(known, int) and known > 0 else 0
    reserved = max(
        int(needed_tokens), known_total, int(job.reserved_tokens or 0), 1
    )
    return tokens + reserved <= tokens_cap


def live_reservation(db, user, settings, job, *, needed_tokens: int) -> dict:
    """Top up the durable token reservation before a paid call (owner locked).

    Builder re-checks the daily shared cap with *this* job's old reservation
    excluded, then accounts the higher of (a) the actual serialized request
    plus output cap, and (b) any known usage already paid on an earlier
    attempt of the same job. Unknown usage keeps its full reservation.
    """

    business_date = job.business_date or shanghai_today()
    if business_date != shanghai_today():
        raise ApiError(429, "PLAN_BUDGET_EXHAUSTED", "今日模型用量预算已过期")
    calls_cap, tokens_cap = _budget_caps(settings)
    calls, tokens = reserved_today(db, user, business_date)
    own_tokens = int(job.reserved_tokens or 0)
    own_calls = int(job.reserved_calls or 0)
    calls = max(0, calls - own_calls)
    tokens = max(0, tokens - own_tokens)
    if calls >= calls_cap:
        raise ApiError(429, "PLAN_BUDGET_EXHAUSTED", "今日计划生成次数已用完")
    # Never shrink below the existing durable reservation: an earlier attempt
    # with unknown usage may already have paid for the embedding query.
    if not reservation_fits(
        db,
        user,
        settings,
        job,
        needed_tokens=needed_tokens,
        calls_cap=calls_cap,
        tokens_cap=tokens_cap,
    ):
        raise ApiError(429, "PLAN_BUDGET_EXHAUSTED", "今日模型用量预算不足")
    known = (job.known_usage or {}).get("total_tokens")
    known_total = known if isinstance(known, int) and known > 0 else 0
    reserved = max(int(needed_tokens), known_total, own_tokens, 1)
    return {
        "business_date": business_date,
        "output_tokens": job.output_tokens,
        "reserved": reserved,
    }


# ---------------------------------------------------------------------------
# Context snapshot: owned, effective completed runs + valid feedback
# ---------------------------------------------------------------------------


def is_replay(session) -> bool:
    """Replay fixtures are excluded from planning context (server-owned)."""

    snapshot = session.snapshot if isinstance(session.snapshot, dict) else {}
    return snapshot.get("recording_source") == "replay"


def run_summary(session) -> dict:
    """Bounded summary: id/date/mode/statistics/validity (no GPS/identity)."""

    from app.calculation import SHANGHAI
    from app.record_policy import validity_for

    validity = validity_for(session) or {}
    return {
        "id": str(session.id),
        # Business date in Asia/Shanghai: a UTC ``started_at`` after 16:00Z
        # belongs to the next Shanghai day.
        "date": (
            session.started_at.astimezone(SHANGHAI).date().isoformat()
            if session.started_at
            else None
        ),
        "mode": session.mode,
        "statistics": session.statistics or {},
        "validity": validity,
        "policy_version": validity.get("policy_version"),
    }


def feedback_summary(session, feedback) -> dict:
    return {
        "run_id": str(session.id),
        "feeling": feedback.feeling,
        "updated_at": feedback.created_at.isoformat()
        if feedback.created_at
        else None,
    }


def history_snapshot(db, user) -> dict:
    """Owned, completed, effective, non-replay runs + their valid feedback."""

    from app.record_policy import is_effective

    sessions = list(
        db.scalars(
            select(RunSession)
            .where(RunSession.user_id == user.id, RunSession.state == "completed")
            .order_by(RunSession.started_at.desc(), RunSession.id)
            .limit(MAX_HISTORY_RUNS * 4)
        )
    )
    by_id = {session.id: session for session in sessions}
    runs: list[dict] = []
    run_ids: list[UUID] = []
    for session in sessions:
        if len(runs) >= MAX_HISTORY_RUNS:
            break
        if not is_effective(session) or is_replay(session):
            continue
        runs.append(run_summary(session))
        run_ids.append(session.id)
    feedbacks: list[dict] = []
    if run_ids:
        rows = db.scalars(
            select(RunFeedback)
            .where(RunFeedback.session_id.in_(run_ids))
            .order_by(RunFeedback.created_at.desc(), RunFeedback.id)
        )
        for feedback in rows:
            if len(feedbacks) >= MAX_HISTORY_FEEDBACKS:
                break
            session = by_id.get(feedback.session_id)
            if session is None or not is_effective(session):
                continue
            feedbacks.append(feedback_summary(session, feedback))
    return {"runs": runs, "feedback": feedbacks}


def valid_source_feedback(db, user, run_id: UUID) -> dict:
    """Adjustment source feedback must be owned, effective and non-replay."""

    from app.record_policy import is_effective

    session = db.scalar(
        select(RunSession).where(
            RunSession.id == run_id, RunSession.user_id == user.id
        )
    )
    if session is None:
        raise ApiError(404, "NOT_FOUND", "跑步记录不存在")
    if session.state != "completed" or not is_effective(session):
        raise ApiError(422, "FEEDBACK_NOT_EFFECTIVE", "该跑步记录尚未生效")
    if is_replay(session):
        raise ApiError(422, "FEEDBACK_NOT_EFFECTIVE", "该跑步记录不能用于计划")
    feedback = db.scalar(
        select(RunFeedback).where(RunFeedback.session_id == session.id)
    )
    if feedback is None:
        raise ApiError(422, "FEEDBACK_REQUIRED", "请先提交该跑步记录的反馈")
    return feedback_summary(session, feedback)


def current_schedule(db, plan) -> dict:
    """Current accepted schedule using *shifted* current dates (never stale)."""

    items = list(
        db.scalars(
            select(PersonalPlanItem)
            .join(
                PersonalPlanVersion,
                PersonalPlanVersion.id == PersonalPlanItem.version_id,
            )
            .where(
                PersonalPlanItem.plan_id == plan.id,
                PersonalPlanVersion.version == plan.content_version,
            )
            .order_by(PersonalPlanItem.current_date, PersonalPlanItem.position)
        )
    )
    return {
        "delay_days": plan.delay_days,
        "items": [
            {
                "date": item.current_date.isoformat(),
                "kind": item.kind,
                "target": item.target,
                "completed": item.completed_run_id is not None,
            }
            for item in items
        ],
    }


def _settled_through(plan) -> date:
    checked = plan.checked_through or date.min
    return min(checked, shanghai_today())


def revision_window(plan, constraints: PlanConstraints) -> None:
    """Adjustment window starts after the settled date; no stale plan dates."""

    if constraints.start_date <= _settled_through(plan):
        raise ApiError(
            422, "HISTORY_DATE_OVERLAP", "调整计划的开始日期必须在已结算日期之后"
        )


# ---------------------------------------------------------------------------
# RAG evidence (published chunks only; exact metadata snapshot)
# ---------------------------------------------------------------------------


class KnowledgeUnavailable(Exception):
    """Configured knowledge retrieval failed; never invent evidence."""

    def __init__(self, code: str, error: Exception | None = None):
        super().__init__(code)
        self.code = code
        self.error = error


def _citation_from_hit(hit: dict) -> dict:
    return {
        "chunk_id": hit["chunk_id"],
        "document_id": hit.get("document_id"),
        "source_key": hit.get("source_key"),
        "source_url": hit.get("source_url"),
        "version": hit.get("version"),
        "title": hit.get("title"),
        "start_offset": hit.get("start_offset"),
        "end_offset": hit.get("end_offset"),
        "body": hit.get("body") or "",
        "score": hit.get("score"),
        "embedding_model": hit.get("embedding_model"),
        "embedding_revision": hit.get("embedding_revision"),
    }


def _knowledge_texts(citations) -> list[str]:
    return [
        (item.get("body") or "")[:KNOWLEDGE_SNIPPET_CHARS] for item in citations
    ]


def knowledge_snapshot(
    db, settings, goal: str, *, retrieve_fn, embedder_factory
) -> tuple[list[dict], list[str], bool, str | None]:
    """Return ``(citations, knowledge_texts, missing_evidence, detail)``.

    * Unset threshold, disabled/unconfigured embedding or empty hits ->
      explicit missing-evidence notice (uncited draft is user-confirmable).
    * Configured embedding/retrieval failure raises
      :class:`KnowledgeUnavailable`; the job fails safely instead of claiming
      citations that were never retrieved.
    """

    top_k, min_score = rag_settings(settings)
    if min_score is None:
        return [], [], True, "threshold_unconfigured"
    try:
        embedder = embedder_factory()
    except Exception as error:  # noqa: BLE001 - configured provider problem
        raise KnowledgeUnavailable("embedder_failed", error) from None
    if embedder is None:
        return [], [], True, "embeddings_unconfigured"
    query = " ".join(goal.split())[:RAG_QUERY_CHARS]
    if not query:
        return [], [], True, "empty_query"
    try:
        hits = retrieve_fn(db, query, embedder, top_k=top_k, min_score=min_score)
    except Exception as error:  # noqa: BLE001 - configured retrieval failure
        raise KnowledgeUnavailable("retrieval_failed", error) from None
    citations: list[dict] = []
    for hit in hits or []:
        if not isinstance(hit, dict) or not hit.get("chunk_id"):
            raise KnowledgeUnavailable("retrieval_malformed")
        citations.append(_citation_from_hit(hit))
    if not citations:
        return [], [], True, "no_published_hits"
    return citations, _knowledge_texts(citations), False, None


# ---------------------------------------------------------------------------
# Enqueue (persists job rows only; no network, no retrieval)
# ---------------------------------------------------------------------------


def create_job(
    db,
    user,
    settings,
    *,
    kind,
    payload,
    plan=None,
    base_versions=None,
    feedback=None,
    budget,
):
    from app.models import PlanGenerationJob

    job = PlanGenerationJob(
        user_id=user.id,
        plan_id=plan.id if plan else None,
        kind=kind,
        request_key=payload.request_key,
        request_hash=body_digest(payload),
        state="pending",
        decision="pending",
        plan_name=payload.name,
        plan_goal=payload.goal,
        constraints=payload.constraints.model_dump(mode="json"),
        base_content_version=base_versions[0] if base_versions else 0,
        base_schedule_version=base_versions[1] if base_versions else 0,
        expected_content_version=base_versions[0] if base_versions else 0,
        expected_schedule_version=base_versions[1] if base_versions else 0,
        feedback_run_id=UUID(feedback["run_id"]) if feedback else None,
        feedback_source=feedback,
        prompt_version=PROMPT_VERSION,
        provider=_setting(settings, "llm_provider"),
        model=(_setting(settings, "llm_model", "") or "").strip() or None,
        business_date=budget["business_date"],
        output_tokens=budget["output_tokens"],
        reserved_tokens=budget["reserved"],
        reserved_calls=1,
    )
    db.add(job)
    return job


def reserve_draft_plan(db, user, name: str) -> PersonalPlan:
    """Reserve an empty ``draft`` plan at enqueue; no items/versions yet."""

    plan = PersonalPlan(
        user_id=user.id,
        name=name[:100],
        status="draft",
        content_version=0,
        schedule_version=0,
        delay_days=0,
    )
    db.add(plan)
    db.flush()
    return plan


def enqueue_reservation(db, user, settings, *, kind, payload, context_hint) -> dict:
    """Reserve from the *actual* bounded request body the provider will send.

    ``context_hint`` is a server-owned skeleton (goal/history/feedback/knowledge
    slots); the retrieval payload may still change at worker time, which is why
    the worker re-checks and tops up the durable reservation under lock before
    any paid network call.
    """

    from app import plan_generation_provider as provider

    body = json.dumps(
        {"constraints": payload.constraints.model_dump(mode="json"),
         "context": context_hint,
         "system_prompt": provider.SYSTEM_PROMPT,
         "goal": payload.goal},
        ensure_ascii=False,
        sort_keys=True,
    )
    input_tokens = estimated_input_tokens(body)
    return reserve_or_raise(
        db, user, settings, input_tokens=input_tokens, constraints=payload.constraints
    )


def generate(db, user, settings, payload: PlanGenerateInput) -> dict:
    lock_owner(db, user)
    previous = request_record(db, user, PLAN_GENERATE_OPERATION, payload)
    if previous is not None:
        return previous
    check_gates(db, user, settings, "plan")
    budget = enqueue_reservation(
        db,
        user,
        settings,
        kind="generate",
        payload=payload,
        context_hint={"goal": payload.goal},
    )
    plan = reserve_draft_plan(db, user, payload.name)
    job = create_job(
        db, user, settings, kind="generate", payload=payload, plan=plan, budget=budget
    )
    db.flush()
    result = {"job_id": job.id, "state": job.state, "plan_id": plan.id}
    request_record(db, user, PLAN_GENERATE_OPERATION, payload, result)
    return result


def adjust(db, user, settings, plan_id: UUID, payload: PlanAdjustInput) -> dict:
    lock_owner(db, user)
    operation = f"{PLAN_ADJUST_OPERATION}:{plan_id}"
    previous = request_record(db, user, operation, payload)
    if previous is not None:
        return previous
    plan = owned_plan(db, user, plan_id, lock=True)
    check_gates(db, user, settings, "adjust")
    if plan.status == "archived":
        raise ApiError(409, "PLAN_ARCHIVED", "计划已停用")
    if (plan.content_version, plan.schedule_version) != (
        payload.expected_content_version,
        payload.expected_schedule_version,
    ):
        raise ApiError(
            409, "PLAN_VERSION_CONFLICT", "计划内容或日程已变化，请刷新后重新生成草稿"
        )
    feedback = valid_source_feedback(db, user, payload.feedback_run_id)
    revision_window(plan, payload.constraints)
    budget = enqueue_reservation(
        db,
        user,
        settings,
        kind="adjust",
        payload=payload,
        context_hint={
            "goal": payload.goal,
            "feedback": feedback,
            "current_schedule": current_schedule(db, plan),
        },
    )
    job = create_job(
        db,
        user,
        settings,
        kind="adjust",
        payload=payload,
        plan=plan,
        base_versions=(plan.content_version, plan.schedule_version),
        feedback=feedback,
        budget=budget,
    )
    db.flush()
    result = {"job_id": job.id, "state": job.state, "plan_id": plan.id}
    request_record(db, user, operation, payload, result)
    return result


# ---------------------------------------------------------------------------
# Idempotence record (reuses personal_plan_requests)
# ---------------------------------------------------------------------------


def request_record(db, user, operation, payload, result=None):
    from app.personal_plans import request_record as legacy

    return legacy(db, user, operation, payload, result)


# ---------------------------------------------------------------------------
# Job views
# ---------------------------------------------------------------------------


def job_json(job, *, include_result=True) -> dict:
    body = {
        "id": job.id,
        "kind": job.kind,
        "state": job.state,
        "decision": job.decision,
        "plan_id": job.plan_id,
        "draft_version_id": job.draft_version_id,
        "missing_evidence": job.missing_evidence,
        "evidence_notice": job.evidence_notice,
        "retrieval_detail": job.retrieval_detail,
        "failure_code": job.failure_code,
        "failure_message": job.failure_message,
        "attempts": job.attempts,
        "prompt_version": job.prompt_version,
        "model": job.model,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "finished_at": job.finished_at,
        "decided_at": job.decided_at,
    }
    if include_result:
        body["result"] = job.result
        body["reason"] = job.reason
        body["before"] = job.before
        body["after"] = job.after
        body["citations"] = job.citations
        body["input_snapshot"] = {
            "constraints": job.constraints,
            "name": job.plan_name,
            "goal": job.plan_goal,
            "feedback": job.feedback_source,
            "base_content_version": job.base_content_version,
            "base_schedule_version": job.base_schedule_version,
            "context": _context_summary(job.context_snapshot),
        }
    return body


def _context_summary(context) -> dict | None:
    if not isinstance(context, dict):
        return None
    history = context.get("history") or []
    return {
        "prompt_version": context.get("prompt_version"),
        "history_count": len(history) if isinstance(history, list) else 0,
        "feedback": context.get("feedback"),
        "retrieved_chunk_ids": context.get("retrieved_chunk_ids") or [],
        "has_current_schedule": "current_schedule" in context,
    }


def suggestions_for_plan(db, plan) -> list[dict]:
    from app.models import PlanGenerationJob

    if plan is None:
        return []
    jobs = list(
        db.scalars(
            select(PlanGenerationJob)
            .where(
                PlanGenerationJob.plan_id == plan.id,
                PlanGenerationJob.user_id == plan.user_id,
                PlanGenerationJob.state.in_(SUGGESTION_STATES),
            )
            .order_by(PlanGenerationJob.created_at.desc(), PlanGenerationJob.id)
        )
    )
    return [
        job_json(job, include_result=job.state in ("ready", "rejected", "accepted"))
        for job in jobs
    ]


def pending_jobs_for_plan(db, plan):
    from app.models import PlanGenerationJob

    if plan is None:
        return []
    return list(
        db.scalars(
            select(PlanGenerationJob).where(
                PlanGenerationJob.plan_id == plan.id,
                PlanGenerationJob.user_id == plan.user_id,
                PlanGenerationJob.state.in_(
                    ("pending", "processing", "ready", "rejected")
                ),
            )
        )
    )


def plan_detail_json(db, plan) -> dict:
    """Legacy plan JSON plus generated suggestions/job IDs (later UI)."""

    from app.personal_plans import plan_json

    body = plan_json(db, plan)
    body["suggestions"] = suggestions_for_plan(db, plan)
    body["job_ids"] = [str(job.id) for job in pending_jobs_for_plan(db, plan)]
    return body


# ---------------------------------------------------------------------------
# Ingestion (worker only, inside savepoint)
# ---------------------------------------------------------------------------


def _nested_target(item) -> dict | None:
    """Convert flat task-A ``distance_m``/``duration_s`` to existing Target."""

    if item.kind != "train":
        return None
    target: dict = {}
    if item.distance_m is not None:
        target["distance_m"] = float(item.distance_m)
    if item.duration_s is not None:
        target["duration_s"] = int(item.duration_s)
    return target


def _output_mapping(validated) -> dict:
    return {
        "name": validated.name,
        "goal": validated.goal,
        "items": [
            {
                "date": item.date.isoformat(),
                "kind": item.kind,
                "target": None
                if item.kind == "rest"
                else {
                    "distance_m": item.distance_m,
                    "duration_s": item.duration_s,
                },
            }
            for item in validated.items
        ],
        "reason": validated.reason,
        "citations": list(validated.citations),
    }


def revalidate_output(validated, constraints, available_ids) -> None:
    """Independently revalidate a provider result (even an injected ``ok``)."""

    if validated is None:
        raise ApiError(409, "PLAN_OUTPUT_INVALID", "模型结果为空")
    try:
        checked = validate_generated_plan(
            _output_mapping(validated), constraints, available_ids
        )
    except Exception as error:  # noqa: BLE001 - any contract failure is controlled
        raise ApiError(409, "PLAN_OUTPUT_INVALID", "模型结果不符合约束") from error
    if checked != validated:
        raise ApiError(409, "PLAN_OUTPUT_INVALID", "模型结果不符合约束")


def validated_items(plan, validated, request_key: UUID) -> list[dict]:
    """Validate items through the existing ``Target`` / ``PlanDraftInput``.

    ``request_key`` is the ORIGINAL job request key: ``PlanDraftInput`` requires
    it (strict schema), so it is forwarded verbatim rather than synthesized.
    """

    from app.personal_schemas import PlanDraftInput

    entries = [
        {
            "date": item.date.isoformat(),
            "kind": item.kind,
            "target": _nested_target(item),
        }
        for item in validated.items
    ]
    if not entries:
        raise ValueError("generated plan has no items")
    draft = PlanDraftInput.model_validate(
        {
            "plan_id": plan.id if plan.content_version else None,
            "name": validated.name,
            "goal": validated.goal,
            "expected_content_version": plan.content_version,
            "expected_schedule_version": plan.schedule_version,
            "request_key": request_key,
            "items": entries,
        }
    )
    return [item.model_dump(mode="json") for item in draft.items]


def _draft_plan(db, user, job):
    plan = db.scalar(
        select(PersonalPlan)
        .where(PersonalPlan.id == job.plan_id, PersonalPlan.user_id == user.id)
        .with_for_update()
    )
    if plan is None:
        raise ApiError(404, "NOT_FOUND", "计划不存在")
    return plan


def ingest_job(db, job, user, validated, *, constraints, model_result: dict) -> None:
    """Persist a validated draft version (worker only, inside a savepoint).

    Completed historical items/executions/``delay_days`` and prior versions are
    preserved: only a pending-confirmation version row is created.
    """

    plan = _draft_plan(db, user, job)
    if plan.status == "archived":
        raise ApiError(409, "PLAN_ARCHIVED", "计划已停用")
    if (plan.content_version, plan.schedule_version) != (
        job.base_content_version,
        job.base_schedule_version,
    ):
        raise ApiError(409, "PLAN_VERSION_CONFLICT", "计划内容或日程已变化")
    if job.kind == "adjust":
        revision_window(plan, constraints)
    if not job.missing_evidence and not job.citations:
        raise ApiError(409, "PLAN_EVIDENCE_INVALID", "证据快照缺失")
    available = {
        str(citation.get("chunk_id")) for citation in (job.citations or [])
    }
    revalidate_output(validated, constraints, available)
    items = validated_items(plan, validated, job.request_key)
    number = (
        db.scalar(
            select(func.coalesce(func.max(PersonalPlanVersion.version), 0)).where(
                PersonalPlanVersion.plan_id == plan.id
            )
        )
        or 0
    ) + 1
    version = PersonalPlanVersion(
        plan_id=plan.id,
        version=number,
        name=validated.name,
        goal=validated.goal,
        source="ai_generated",
        items=items,
        based_content_version=plan.content_version,
        based_schedule_version=plan.schedule_version,
    )
    db.add(version)
    db.flush()
    before = current_schedule(db, plan) if job.kind == "adjust" else None
    job.draft_version_id = version.id
    job.result = {
        "version_id": str(version.id),
        "version": number,
        "name": validated.name,
        "goal": validated.goal,
        "items": items,
        "reason": validated.reason,
        "citations": list(validated.citations),
        "missing_evidence": validated.missing_evidence,
        "evidence_notice": validated.evidence_notice,
        "requires_user_confirmation": True,
    }
    # Sync top-level evidence flags with the *validated* draft: retrieval may
    # have hit published chunks while the model selected none, in which case
    # the draft carries an explicit no-evidence notice and no invented source.
    # ``job.citations`` stays the full retrieval snapshot; ``result.citations``
    # (above) lists only the sources the model actually used.
    job.missing_evidence = bool(validated.missing_evidence)
    job.evidence_notice = validated.evidence_notice if job.missing_evidence else None
    job.reason = validated.reason
    job.before = before
    job.after = {"name": validated.name, "goal": validated.goal, "items": items}
    job.state = "ready"
    usage = model_result.get("usage")
    job.known_usage = usage
    if isinstance(usage, dict):
        # Reconcile the durable reservation with reported actual usage so the
        # shared daily quota (legacy ``ModelUsage`` + E02 job rows) never
        # undercounts a call that cost more than its reservation. Unknown
        # usage (None/bool/negative) keeps the existing reservation untouched;
        # this only raises the counter and never triggers a re-bill.
        total = usage.get("total_tokens")
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            job.reserved_tokens = max(int(job.reserved_tokens or 0), total)
    job.model = model_result.get("model") or job.model
    job.prompt_version = model_result.get("prompt_version") or job.prompt_version
    job.updated_at = utcnow()
    db.flush()


# ---------------------------------------------------------------------------
# Decisions (explicit user only)
# ---------------------------------------------------------------------------


def _job_for(db, user, job_id: UUID, *, lock: bool = True):
    from app.models import PlanGenerationJob

    query = select(PlanGenerationJob).where(
        PlanGenerationJob.id == job_id, PlanGenerationJob.user_id == user.id
    )
    if lock:
        query = query.with_for_update()
    job = db.scalar(query)
    if job is None:
        raise ApiError(404, "NOT_FOUND", "任务不存在")
    return job


def _lock_decision_job(db, user, job_id: UUID):
    """Owner -> plan -> job lock order, matching the worker.

    The job is first read *without* a lock to learn its plan, then the plan is
    locked, then the job row is re-read ``FOR UPDATE`` (the owner lock is already
    held, so the plan id cannot change underneath us).
    """

    from app.models import PlanGenerationJob

    snapshot = db.scalar(
        select(PlanGenerationJob.plan_id).where(
            PlanGenerationJob.id == job_id, PlanGenerationJob.user_id == user.id
        )
    )
    if snapshot is None:
        raise ApiError(404, "NOT_FOUND", "任务不存在")
    plan = owned_plan(db, user, snapshot, lock=True) if snapshot else None
    job = _job_for(db, user, job_id)
    if job.plan_id != snapshot:  # defensive: owner lock should prevent this
        raise ApiError(409, "SUGGESTION_MOVED", "建议已变化，请刷新后重试")
    return job, plan


def _expect_all_versions(job, plan, content, schedule) -> None:
    """Base versions must match BOTH the explicit request and the job base."""

    if job.base_content_version != content or job.base_schedule_version != schedule:
        raise ApiError(
            409,
            "PLAN_VERSION_CONFLICT",
            "请求的基底版本与生成时的基底版本不一致",
        )
    if plan is None:
        if content or schedule:
            raise ApiError(
                409, "PLAN_VERSION_CONFLICT", "新旧计划须以零版本基底"
            )
        return
    if (plan.content_version, plan.schedule_version) != (content, schedule):
        raise ApiError(409, "PLAN_VERSION_CONFLICT", "计划内容或日程已变化")


def _update_plan_from_version(db, plan, version) -> None:
    plan.name, plan.content_version, plan.status = (
        version.name,
        version.version,
        "active",
    )
    plan.schedule_version += 1
    first_day = date.fromisoformat(str(version.items[0]["date"]))
    plan.checked_through = (
        first_day - timedelta(days=1) if first_day > date.min else None
    )
    for position, entry in enumerate(version.items):
        day = date.fromisoformat(str(entry["date"]))
        db.add(
            PersonalPlanItem(
                plan_id=plan.id,
                version_id=version.id,
                position=position,
                original_date=day,
                current_date=day,
                kind=entry["kind"],
                target=entry.get("target"),
            )
        )


def _generated_job(db, user, version):
    from app.models import PlanGenerationJob

    return db.scalar(
        select(PlanGenerationJob)
        .where(
            PlanGenerationJob.draft_version_id == version.id,
            PlanGenerationJob.user_id == user.id,
        )
        .with_for_update()
    )


def confirm_generated_draft(db, user, plan, version, *, content, schedule) -> None:
    """Confirm an ``ai_generated`` draft from a ``ready`` job only.

    Shared by the dedicated confirm/accept endpoints and the generic legacy
    ``/versions/{id}:confirm`` route, so a failed/rejected/not-ready generated
    draft cannot be confirmed manually (bypass prevention), and the accepted
    decision is synchronized on the job row.
    """

    if plan.status == "archived" or version.confirmed_at is not None:
        raise ApiError(409, "DRAFT_UNAVAILABLE", "该草稿已确认或计划已停用")
    if (plan.content_version, plan.schedule_version) != (content, schedule):
        raise ApiError(409, "PLAN_VERSION_CONFLICT", "计划内容或日程已变化")
    if (version.based_content_version, version.based_schedule_version) != (
        plan.content_version,
        plan.schedule_version,
    ):
        raise ApiError(409, "PLAN_VERSION_CONFLICT", "草稿已过期，请重新生成")
    job = _generated_job(db, user, version)
    if job is None or job.state != "ready" or job.decision != "pending":
        raise ApiError(409, "SUGGESTION_NOT_READY", "该建议不可确认")
    if (job.base_content_version, job.base_schedule_version) != (
        plan.content_version,
        plan.schedule_version,
    ):
        raise ApiError(409, "PLAN_VERSION_CONFLICT", "建议基底版本已过期")
    version.confirmed_at = utcnow()
    _update_plan_from_version(db, plan, version)
    job.state = "accepted"
    job.decision = "accepted"
    job.decided_at = utcnow()
    job.updated_at = utcnow()
    db.flush()


def accept_adjustment(db, user, job_id: UUID, payload: AdjustAcceptInput) -> dict:
    from app.personal_plans import plan_json

    lock_owner(db, user)
    operation = f"adjust_accept:{job_id}"
    previous = request_record(db, user, operation, payload)
    if previous is not None:
        return previous
    job, plan = _lock_decision_job(db, user, job_id)
    if job.draft_version_id is None or plan is None:
        raise ApiError(409, "SUGGESTION_NOT_READY", "该建议尚未生成")
    _expect_all_versions(
        job, plan, payload.expected_content_version, payload.expected_schedule_version
    )
    version = db.scalar(
        select(PersonalPlanVersion).where(
            PersonalPlanVersion.id == job.draft_version_id,
            PersonalPlanVersion.plan_id == plan.id,
        )
    )
    if version is None:
        raise ApiError(409, "SUGGESTION_NOT_READY", "该建议尚未生成")
    if job.state != "ready" or job.decision != "pending":
        raise ApiError(409, "SUGGESTION_DECIDED", "该建议已处理")
    confirm_generated_draft(
        db,
        user,
        plan,
        version,
        content=payload.expected_content_version,
        schedule=payload.expected_schedule_version,
    )
    result = plan_json(db, plan)
    request_record(db, user, operation, payload, result)
    return result


def _check_job_base(job, content, schedule) -> None:
    """Explicit request base must match the base persisted on the job row."""

    if job.base_content_version != content or job.base_schedule_version != schedule:
        raise ApiError(
            409,
            "PLAN_VERSION_CONFLICT",
            "请求的基底版本与生成时的基底版本不一致",
        )


def reject_adjustment(db, user, job_id: UUID, payload: RejectInput) -> dict:
    """Reject changes only the suggestion decision (plans/items untouched).

    Rejection never touches the plan, so a suggestion whose base has become
    stale (e.g. the automatic schedule shift bumped ``schedule_version``) stays
    dismissible: the payload is validated against the *job* base only, never
    against the current plan counters. Accept keeps the strict dual-version
    check in :func:`_expect_all_versions`.
    """

    lock_owner(db, user)
    operation = f"adjust_reject:{job_id}"
    previous = request_record(db, user, operation, payload)
    if previous is not None:
        return previous
    job, _plan = _lock_decision_job(db, user, job_id)
    _check_job_base(
        job, payload.expected_content_version, payload.expected_schedule_version
    )
    if job.state != "ready" or job.decision != "pending":
        raise ApiError(409, "SUGGESTION_DECIDED", "该建议已处理")
    job.state = "rejected"
    job.decision = "rejected"
    job.decided_at = utcnow()
    job.updated_at = utcnow()
    db.flush()
    result = job_json(job)
    request_record(db, user, operation, payload, result)
    return result


def confirm_initial(db, user, plan_id: UUID, payload: CleanConfirmInput) -> dict:
    from app.personal_plans import plan_json

    lock_owner(db, user)
    plan = owned_plan(db, user, plan_id, lock=True)
    operation = f"plan_generate_confirm:{plan_id}:{payload.draft_version_id}"
    previous = request_record(db, user, operation, payload)
    if previous is not None:
        return previous
    version = db.scalar(
        select(PersonalPlanVersion).where(
            PersonalPlanVersion.id == payload.draft_version_id,
            PersonalPlanVersion.plan_id == plan.id,
        )
    )
    if version is None:
        raise ApiError(404, "NOT_FOUND", "草稿不存在")
    confirm_generated_draft(
        db,
        user,
        plan,
        version,
        content=payload.expected_content_version,
        schedule=payload.expected_schedule_version,
    )
    result = plan_json(db, plan)
    request_record(db, user, operation, payload, result)
    return result


def job_view(db, user, job_id: UUID) -> dict:
    return job_json(_job_for(db, user, job_id, lock=False))


# ---------------------------------------------------------------------------
# Worker helpers (used by plan_generation_worker)
# ---------------------------------------------------------------------------


def lease_seconds(settings) -> int:
    raw = _setting(settings, "plan_generation_lease_seconds", DEFAULT_LEASE_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LEASE_SECONDS
    return max(MIN_LEASE_SECONDS, min(MAX_LEASE_SECONDS, value))


def worker_token() -> str:
    return os.urandom(16).hex()


def expires(seconds: int) -> datetime:
    return utcnow() + timedelta(seconds=seconds)


def lease_valid(job, token: str) -> bool:
    return (
        job is not None
        and job.state == "processing"
        and job.worker_token == token
        and job.lease_until is not None
        and job.lease_until > utcnow()
    )


def lock_user_plan_job(db, user_id: UUID, plan_id: UUID | None, job_id: UUID):
    """Consistent owner -> plan -> job lock order for worker finalization."""

    from app.models import PlanGenerationJob

    db.scalar(select(User).where(User.id == user_id).with_for_update())
    plan = None
    if plan_id is not None:
        plan = db.scalar(
            select(PersonalPlan)
            .where(PersonalPlan.id == plan_id, PersonalPlan.user_id == user_id)
            .with_for_update()
        )
    job = db.scalar(
        select(PlanGenerationJob)
        .where(PlanGenerationJob.id == job_id)
        .with_for_update()
    )
    return plan, job


def fail_guarded(db, job, token: str, code: str, message: str) -> bool:
    """Fail a job only while this worker still owns an unexpired claim."""

    if not lease_valid(job, token):
        return False
    job.state = "failed"
    job.failure_code = code[:100]
    job.failure_message = message[:200]
    job.finished_at = utcnow()
    job.updated_at = utcnow()
    job.worker_token = None
    job.lease_until = None
    db.flush()
    return True


__all__ = [
    "AdjustAcceptInput",
    "CleanConfirmInput",
    "JobDecisionInput",
    "KnowledgeUnavailable",
    "PROMPT_VERSION",
    "PlanAdjustInput",
    "PlanGenerateInput",
    "RejectInput",
    "SUGGESTION_STATES",
    "accept_adjustment",
    "adjust",
    "body_digest",
    "check_gates",
    "confirm_generated_draft",
    "confirm_initial",
    "current_schedule",
    "default_embedder_factory",
    "estimated_input_tokens",
    "expires",
    "fail_guarded",
    "generate",
    "history_snapshot",
    "ingest_job",
    "is_replay",
    "job_json",
    "job_view",
    "knowledge_snapshot",
    "lease_seconds",
    "lease_valid",
    "lock_owner",
    "lock_user_plan_job",
    "make_model_caller",
    "make_retrieve_fn",
    "max_output_tokens_for",
    "owned_plan",
    "plan_detail_json",
    "rag_settings",
    "real_llm_configured",
    "reject_adjustment",
    "reservation_fits",
    "reserve_draft_plan",
    "reserve_or_raise",
    "reserved_today",
    "revalidate_output",
    "revision_window",
    "shanghai_today",
    "suggestions_for_plan",
    "valid_source_feedback",
    "validated_items",
    "worker_token",
]
