"""Independent worker for persistent plan generation (DEV-E02).

Entry points::

    python -m app.plan_generation_worker --once     # claim/finish at most one
    python -m app.plan_generation_worker --loop     # poll until interrupted

Durability rules:

* The usage reservation is committed with the claim **before** any network
  call, and no owner/plan lock is held across the network call, so finishing
  an exercise stays responsive.
* Claim uses ``FOR UPDATE SKIP LOCKED`` + a lease token.
* An expired ``processing`` lease is marked ``failed`` (reason
  ``lease_expired``/interrupted) and is never re-called: the request may
  already have been billed, so a restart never re-bills.
* Finalization re-locks owner -> plan -> job and requires the same claim token
  *and* an unexpired lease, so another worker / cancel / expiry cannot be
  overwritten.
* Failures store only controlled codes/messages; never provider bodies,
  prompts or secrets.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from datetime import timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import plan_generation as pg
from app.config import Settings
from app.db import database_engine
from app.errors import ApiError
from app.models import PlanGenerationJob, User, utcnow
from app.plan_generation_schemas import EVIDENCE_NOTICE, PlanConstraints


@dataclasses.dataclass(frozen=True)
class Seams:
    model_caller: Callable
    retrieve_fn: Callable
    embedder_factory: Callable


def default_seams(settings) -> Seams:
    return Seams(
        model_caller=pg.make_model_caller(),
        retrieve_fn=pg.make_retrieve_fn(),
        embedder_factory=pg.default_embedder_factory(settings),
    )


def expire_stale(db, *, grace_seconds: int = 0) -> int:
    """Mark expired ``processing`` leases failed without re-calling."""

    now = utcnow() - timedelta(seconds=grace_seconds)
    rows = list(
        db.scalars(
            select(PlanGenerationJob)
            .where(
                PlanGenerationJob.state == "processing",
                PlanGenerationJob.lease_until.is_not(None),
                PlanGenerationJob.lease_until < now,
            )
            .with_for_update(skip_locked=True)
        )
    )
    for job in rows:
        job.state = "failed"
        job.failure_code = "lease_expired"
        job.failure_message = "任务执行中断，未自动重试以避免重复计费"
        job.finished_at = utcnow()
        job.updated_at = utcnow()
        job.worker_token = None
        job.lease_until = None
    db.flush()
    return len(rows)


def claim(db, settings, token: str):
    """Claim one pending job; commit claim + reservation before any network."""

    expire_stale(db)
    job = db.scalar(
        select(PlanGenerationJob)
        .where(PlanGenerationJob.state == "pending")
        .order_by(PlanGenerationJob.created_at, PlanGenerationJob.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if job is None:
        db.commit()
        return None
    job.state = "processing"
    job.attempts = (job.attempts or 0) + 1
    job.worker_token = token
    job.lease_until = pg.expires(pg.lease_seconds(settings))
    job.updated_at = utcnow()
    db.commit()
    return job.id


def _prepare_context(db, settings, job, user, seams: Seams):
    """Rebuild/revalidate server-owned context at worker time."""

    constraints = PlanConstraints.model_validate(job.constraints)
    # An old paid reservation cannot fund a new day's embedding query: fail
    # before retrieval/embedding is ever called.
    if job.business_date and job.business_date != pg.shanghai_today():
        raise ApiError(429, "PLAN_BUDGET_EXHAUSTED", "今日模型用量预算已过期")
    if constraints.start_date < pg.shanghai_today():
        raise ApiError(422, "STALE_WINDOW", "生成窗口已过期，请重新提交")
    history = pg.history_snapshot(db, user)
    feedback: dict | None = None
    if job.kind == "adjust":
        if job.feedback_run_id is None:
            raise ApiError(422, "FEEDBACK_REQUIRED", "缺少反馈来源")
        feedback = pg.valid_source_feedback(db, user, job.feedback_run_id)
    citations, knowledge, missing, detail = pg.knowledge_snapshot(
        db,
        settings,
        job.plan_goal,
        retrieve_fn=seams.retrieve_fn,
        embedder_factory=seams.embedder_factory,
    )
    schedule = None
    if job.kind == "adjust" and job.plan_id is not None:
        from app.models import PersonalPlan

        plan = db.get(PersonalPlan, job.plan_id)
        if plan is None:
            raise ApiError(404, "NOT_FOUND", "计划不存在")
        schedule = pg.current_schedule(db, plan)
    from app.plan_generation_provider import build_context

    history_lines = [
        f"{item['date']} 统计:" + json.dumps(item["statistics"], sort_keys=True)[:400]
        for item in history["runs"]
    ]
    # Preserve the selected run even when newer feedback fills the prompt.
    # Drop whole entries, never slice serialized JSON or mutate the audit snapshot.
    recent = list(history["feedback"])
    while True:
        feedback_text = json.dumps(
            {"source": feedback, "recent": recent}, separators=(",", ":")
        )
        if len(feedback_text) <= 1200:
            break
        if not recent:
            raise ValueError("Feedback source exceeds context budget")
        recent.pop()
    context = build_context(
        goal=job.plan_goal,
        history=history_lines,
        feedback=feedback_text,
        knowledge=knowledge,
        retrieved_chunk_ids=[str(c.get("chunk_id")) for c in citations],
    )
    if schedule is not None:
        context["current_schedule"] = schedule
    return constraints, context, citations, missing, detail, feedback, history


class _InputTooLarge(Exception):
    """The serialized request exceeds the provider's byte cap (no call made)."""


def _request_token_bound(settings, context, constraints, citation_ids) -> int:
    """Upper-bound prompt tokens of the *actual* serialized provider request.

    Uses the provider's own ``build_request`` (same system prompt, history and
    knowledge span plus the exact ``max_tokens``) when the configured
    ``model_caller`` is the real provider; injected test callers fall back to
    an equivalent bounded estimate over the same payload. Raises
    :class:`_InputTooLarge` when the request exceeds the byte cap.
    """

    from app import plan_generation_provider as provider

    # Provider's own full-span ``max_tokens`` (not just the allowed dates).
    output = pg.exact_output_tokens(constraints)
    try:
        url, headers, raw = provider.build_request(settings, context, constraints)
    except provider.ProviderError as error:
        if error.code == "input_too_large":
            raise _InputTooLarge() from None
        return _estimate_bound(context, constraints, citation_ids)
    except Exception:  # noqa: BLE001 - unconfigured provider: estimate only
        return _estimate_bound(context, constraints, citation_ids)
    # Upper bound for the already-paid embedding query (``plan_goal``), which
    # ``build_request`` never sends: one token per UTF-8 byte of the FULL goal
    # (the context copy is truncated by ``RAG_QUERY_CHARS``), so a later top-up
    # never shrinks that allowance.
    goal = context.get("goal") if isinstance(context, dict) else None
    goal_chars = len(goal) if isinstance(goal, str) else 0
    return len(raw) + output + max(goal_chars, pg.RAG_QUERY_CHARS) * 4 + 16



def _estimate_bound(context, constraints, citation_ids) -> int:
    payload = json.dumps(
        {
            "context": context,
            "citations": list(citation_ids),
            "constraints": (
                constraints.model_dump(mode="json")
                if hasattr(constraints, "model_dump")
                else constraints
            ),
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return pg.estimated_input_tokens(payload) + pg.exact_output_tokens(constraints)


def _top_up_reservation(db, settings, user_id, plan_id, job_id, token, needed) -> str:
    """Durably re-check/top up the reservation under owner->plan->job locks.

    Returns ``"ok"`` (reservation committed, safe to call the provider) or the
    actual safe terminal state (``failed``/``missing``/``lost``); the model is
    never reached unless ``"ok"``.
    """

    db.rollback()
    _, job = pg.lock_user_plan_job(db, user_id, plan_id, job_id)
    if job is None or not pg.lease_valid(job, token):
        db.rollback()
        return "lost"
    owner = db.get(User, user_id)
    if owner is None:
        db.rollback()
        return _guarded_fail(db, settings, job_id, token, "owner_missing", "用户不存在")
    try:
        with db.begin_nested():
            if not _claim_still_fundable(db, owner, settings, job, needed):
                raise ApiError(429, "PLAN_BUDGET_EXHAUSTED", "今日模型用量预算不足")
            reservation = pg.live_reservation(
                db, owner, settings, job, needed_tokens=needed
            )
            job.reserved_tokens = reservation["reserved"]
            job.business_date = reservation["business_date"]
            job.updated_at = utcnow()
    except ApiError as error:
        db.rollback()
        return _guarded_fail(
            db,
            settings,
            job_id,
            token,
            f"budget_{error.code.lower()}"[:100],
            "今日模型用量预算不足",
        )
    except Exception:  # noqa: BLE001 - never call the model without a budget
        db.rollback()
        return _guarded_fail(
            db, settings, job_id, token, "budget_unavailable", "预算校验失败"
        )
    db.commit()
    return "ok"


def _snapshot_payload(citations, *, per_citation=2000, limit=40000) -> list[dict]:
    """Bound the persisted citation snapshot (resource bound, not policy)."""

    rows, used = [], 0
    for citation in citations or []:
        entry = dict(citation)
        body = entry.get("body") or ""
        entry["body"] = body[:per_citation]
        size = len(json.dumps(entry, ensure_ascii=False, default=str).encode())
        if rows and used + size > limit:
            break
        rows.append(entry)
        used += size
    return rows


def _persist_snapshot(
    db,
    settings,
    user_id,
    plan_id,
    job_id,
    token: str,
    *,
    context,
    citations,
    missing,
    detail,
    feedback,
    history,
) -> str:
    """Commit the evidence/context snapshot under the live claim, or nothing.

    The retrieval/embedding call happens without any lock held, so the claim
    may have expired meanwhile. Owner -> plan -> job are re-locked and the
    worker token + lease are re-checked; a lost claim returns ``"lost"``
    without writing a single field (no lease reset, no metadata, no usage).
    """

    db.rollback()
    _, job = pg.lock_user_plan_job(db, user_id, plan_id, job_id)
    if job is None or not pg.lease_valid(job, token):
        db.rollback()
        return "lost"
    job.context_snapshot = context
    job.citations = _snapshot_payload(citations)
    job.knowledge_sources = [c.get("body") or "" for c in citations]
    job.missing_evidence = missing
    job.evidence_notice = EVIDENCE_NOTICE if missing else None
    job.retrieval_detail = detail
    job.feedback_source = feedback
    job.history_snapshot = history
    job.updated_at = utcnow()
    job.lease_until = pg.expires(pg.lease_seconds(settings))
    db.commit()
    db.expunge_all()
    return "ok"


def _claim_still_fundable(db, owner, settings, job, needed: int) -> bool:
    """Re-check the live claim/day/quota before any paid embedding query.

    ``_prepare_context`` may already have spent a paid embedding call before
    ``_top_up_reservation`` runs; a claim that expired meanwhile, a reservation
    from another business day, or a config that lowered the daily caps must
    refuse that spend instead of paying over quota. The caller holds the
    owner lock, so the daily counters cannot move underneath this check.
    """

    if job is None or job.state != "processing":
        return False
    if job.business_date is None or job.business_date != pg.shanghai_today():
        return False
    if job.reserved_calls is None or job.reserved_tokens is None:
        return False
    calls_cap, tokens_cap = pg._budget_caps(settings)
    return pg.reservation_fits(
        db,
        owner,
        settings,
        job,
        needed_tokens=max(int(needed), int(job.reserved_tokens or 0), 1),
        calls_cap=calls_cap,
        tokens_cap=tokens_cap,
    )


def _guarded_fail(db, settings, job_id, token: str, code: str, message: str) -> str:
    """Relock owner -> plan -> job and fail only if the claim is still live."""

    snapshot = db.execute(
        select(
            PlanGenerationJob.user_id, PlanGenerationJob.plan_id
        ).where(PlanGenerationJob.id == job_id)
    ).one_or_none()
    db.rollback()
    if snapshot is None:
        return "missing"
    _, job = pg.lock_user_plan_job(db, snapshot[0], snapshot[1], job_id)
    if job is None or not pg.fail_guarded(db, job, token, code, message):
        db.rollback()
        return "lost"
    db.commit()
    return "failed"


def process(db, settings, job_id, token: str, seams: Seams) -> str:
    """Process one claimed job. Returns the terminal state name."""

    job = db.scalar(select(PlanGenerationJob).where(PlanGenerationJob.id == job_id))
    if job is None:
        return "missing"
    if not pg.lease_valid(job, token):
        return "lost"
    user_id, plan_id = job.user_id, job.plan_id
    user = db.get(User, user_id)
    if user is None:
        return _guarded_fail(
            db, settings, job_id, token, "owner_missing", "用户不存在"
        )

    try:
        prepared = _prepare_context(db, settings, job, user, seams)
    except pg.KnowledgeUnavailable as error:
        return _guarded_fail(
            db, settings, job_id, token, f"knowledge_{error.code}", "知识证据不可用"
        )
    except ApiError as error:
        return _guarded_fail(
            db, settings, job_id, token, f"context_{error.code}", "生成上下文不可用"
        )
    except Exception:  # noqa: BLE001 - invalid record/config fails safely
        return _guarded_fail(
            db, settings, job_id, token, "context_invalid", "生成上下文不可用"
        )
    (
        constraints,
        context,
        citations,
        missing,
        detail,
        feedback,
        history,
    ) = prepared

    # Persist the exact evidence snapshot only while this worker still holds a
    # live claim: retrieval may have blocked long enough for another worker to
    # expire/fail the job, and a late result must never reset that state.
    applied = _persist_snapshot(
        db,
        settings,
        user_id,
        plan_id,
        job_id,
        token,
        context=context,
        citations=citations,
        missing=missing,
        detail=detail,
        feedback=feedback,
        history=history,
    )
    if applied != "ok":
        return applied
    db.rollback()

    # Task-A provider signature takes plain chunk-ID strings; the full citation
    # snapshot stays on the job row and in ``context``.
    citation_ids = [str(c.get("chunk_id")) for c in citations]
    needed = None
    try:
        needed = _request_token_bound(settings, context, constraints, citation_ids)
    except _InputTooLarge:
        return _guarded_fail(
            db, settings, job_id, token, "input_too_large", "生成请求超过大小上限"
        )
    topped = _top_up_reservation(db, settings, user_id, plan_id, job_id, token, needed)
    if topped != "ok":
        # Budget refusal (or a lost claim) never reaches the model; surface the
        # actual terminal state (``failed``/``missing``/``lost``) to callers.
        return topped
    try:
        outcome = seams.model_caller(settings, context, constraints, citation_ids)
    except Exception:  # noqa: BLE001 - never surface provider details
        outcome = None

    if outcome is None or getattr(outcome, "status", None) != "ok":
        status = "exception" if outcome is None else str(getattr(outcome, "status", ""))
        detail_code = getattr(outcome, "detail", None) or "unknown"
        code = f"provider_{status or 'unknown'}_{detail_code}"[:100]
        final = _guarded_fail(
            db, settings, job_id, token, code, "模型未能生成可用计划"
        )
        if final == "failed":
            usage = getattr(outcome, "usage", None) if outcome is not None else None
            if usage is not None:
                _record_usage(db, job_id, usage)
        return final

    usage = getattr(outcome, "usage", None)
    model_result = {
        "model": getattr(outcome, "model", None),
        "prompt_version": pg.PROMPT_VERSION,
        "attempts": getattr(outcome, "attempts", 1),
        "duration_ms": getattr(outcome, "duration_ms", 0),
        "usage": None
        if usage is None
        else {
            "prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None),
            "total_tokens": getattr(usage, "total_tokens", None),
        },
    }

    db.rollback()
    _, locked = pg.lock_user_plan_job(db, user_id, plan_id, job_id)
    if locked is None or not pg.lease_valid(locked, token):
        db.rollback()
        return "lost"
    owner = db.get(User, user_id)
    try:
        with db.begin_nested():
            pg.ingest_job(
                db, locked, owner, outcome.plan, constraints=constraints,
                model_result=model_result,
            )
    except ApiError as error:
        db.rollback()
        return _guarded_fail(
            db,
            settings,
            job_id,
            token,
            f"ingest_{error.code}",
            "生成结果无法落库",
        )
    except Exception:  # noqa: BLE001 - partial draft is rolled back
        db.rollback()
        return _guarded_fail(
            db, settings, job_id, token, "ingest_failed", "生成结果无法落库"
        )
    locked.worker_token = None
    locked.lease_until = None
    locked.finished_at = utcnow()
    locked.updated_at = utcnow()
    db.commit()
    return "ready"


def _record_usage(db, job_id, usage) -> None:
    """Reconcile actual usage upward on the persisted job row (no new spend)."""

    job = db.scalar(
        select(PlanGenerationJob).where(PlanGenerationJob.id == job_id)
    )
    if job is None:
        return
    actual = {
        "prompt_tokens": getattr(usage, "prompt_tokens", None),
        "completion_tokens": getattr(usage, "completion_tokens", None),
        "total_tokens": getattr(usage, "total_tokens", None),
    }
    job.known_usage = actual
    total = actual.get("total_tokens")
    if isinstance(total, int) and total > (job.reserved_tokens or 0):
        job.reserved_tokens = total
    db.commit()


def _enabled(settings) -> bool:
    from app.capabilities import capabilities

    return bool(capabilities(settings)["features"].get("plan_generation"))


def run_once(settings: Settings, seams: Seams, engine=None) -> str:
    if not _enabled(settings):
        return "disabled"
    engine = engine or database_engine(settings.database_url)
    token = pg.worker_token()
    with Session(engine) as db:
        job_id = claim(db, settings, token)
        if job_id is None:
            return "idle"
        return process(db, settings, job_id, token, seams)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="DEV-E02 plan generation worker")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true")
    group.add_argument("--loop", action="store_true")
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args(argv)
    settings = Settings()
    if not _enabled(settings):
        print("plan_generation_disabled", file=sys.stderr)
        return 0
    seams = default_seams(settings)
    try:
        while True:
            run_once(settings, seams)
            if args.once:
                return 0
            time.sleep(max(0.5, args.interval))
    except KeyboardInterrupt:  # pragma: no cover - operator signal
        return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
