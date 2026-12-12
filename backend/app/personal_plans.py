"""Versioned manual plan drafts. Confirmation is a user action, never an AI write."""

import hashlib
import json
from datetime import date, timedelta
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select

from app.auth import DB, Student
from app.catalog import Limit, Offset, missing, page
from app.errors import ApiError
from app.models import (
    PersonalPlan,
    PersonalPlanItem,
    PersonalPlanRequest,
    PersonalPlanVersion,
    User,
    utcnow,
)
from app.personal_schemas import PlanConfirmInput, PlanDraftInput

router = APIRouter(prefix="/api/v1")


def lock_owner(db, user):
    db.scalar(select(User).where(User.id == user.id).with_for_update())


def owned(db, user, plan_id, lock=False):
    query = select(PersonalPlan).where(
        PersonalPlan.id == plan_id, PersonalPlan.user_id == user.id
    )
    return missing(db.scalar(query.with_for_update() if lock else query))


def request_record(db, user, operation, payload, result=None):
    digest = hashlib.sha256(
        json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    previous = db.scalar(
        select(PersonalPlanRequest).where(
            PersonalPlanRequest.user_id == user.id,
            PersonalPlanRequest.operation == operation,
            PersonalPlanRequest.request_key == payload.request_key,
        )
    )
    if previous:
        if previous.body_hash != digest:
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "同一请求编号不能更改内容")
        return previous.result
    if result is not None:
        db.add(
            PersonalPlanRequest(
                user_id=user.id,
                operation=operation,
                request_key=payload.request_key,
                body_hash=digest,
                result=jsonable_encoder(result),
            )
        )
    return None


def current_items(db, plan):
    return list(
        db.scalars(
            select(PersonalPlanItem)
            .join(PersonalPlanVersion)
            .where(
                PersonalPlanItem.plan_id == plan.id,
                PersonalPlanVersion.version == plan.content_version,
            )
            .order_by(PersonalPlanItem.current_date, PersonalPlanItem.position)
        )
    )


def item_json(item):
    return {
        "id": item.id,
        "original_date": item.original_date,
        "date": item.current_date,
        "kind": item.kind,
        "target": item.target,
        "completed_run_id": item.completed_run_id,
    }


def version_json(row):
    return {
        "id": row.id,
        "version": row.version,
        "name": row.name,
        "goal": row.goal,
        "source": row.source,
        "items": row.items,
        "confirmed_at": row.confirmed_at,
        "based_content_version": row.based_content_version,
        "based_schedule_version": row.based_schedule_version,
    }


def plan_json(db, plan):
    versions = list(
        db.scalars(
            select(PersonalPlanVersion)
            .where(PersonalPlanVersion.plan_id == plan.id)
            .order_by(PersonalPlanVersion.version.desc())
        )
    )
    # Local import avoids a module cycle with plan_generation.
    from app.plan_generation import pending_jobs_for_plan, suggestions_for_plan

    return {
        "id": plan.id,
        "name": plan.name,
        "status": plan.status,
        "content_version": plan.content_version,
        "schedule_version": plan.schedule_version,
        "delay_days": plan.delay_days,
        "items": [item_json(i) for i in current_items(db, plan)],
        "versions": [version_json(v) for v in versions],
        "suggestions": suggestions_for_plan(db, plan),
        "job_ids": [str(job.id) for job in pending_jobs_for_plan(db, plan)],
    }


def expect_versions(plan, content, schedule):
    if (plan.content_version, plan.schedule_version) != (content, schedule):
        raise ApiError(
            409, "PLAN_VERSION_CONFLICT", "计划内容或日程已变化，请刷新后重新生成草稿"
        )


@router.get("/me/personal-plans")
def plans(db: DB, user: Student, limit: Limit = 50, offset: Offset = 0):
    return page(
        db,
        select(PersonalPlan)
        .where(PersonalPlan.user_id == user.id)
        .order_by(PersonalPlan.created_at.desc(), PersonalPlan.id),
        lambda p: plan_json(db, p),
        limit,
        offset,
    )


@router.get("/me/personal-plans/{plan_id}")
def detail(plan_id: UUID, db: DB, user: Student):
    return plan_json(db, owned(db, user, plan_id))


@router.post("/me/personal-plans/drafts", status_code=201)
def draft(payload: PlanDraftInput, db: DB, user: Student):
    lock_owner(db, user)
    prior = request_record(db, user, "draft", payload)
    if prior is not None:
        return prior
    if payload.plan_id:
        plan = owned(db, user, payload.plan_id, lock=True)
        if plan.status == "archived":
            raise ApiError(409, "PLAN_ARCHIVED", "计划已停用")
        expect_versions(
            plan, payload.expected_content_version, payload.expected_schedule_version
        )
    else:
        if payload.expected_content_version or payload.expected_schedule_version:
            raise ApiError(409, "PLAN_VERSION_CONFLICT", "新计划版本须为零")
        plan = PersonalPlan(user_id=user.id, name=payload.name)
        db.add(plan)
        db.flush()
    number = (
        db.scalar(
            select(func.coalesce(func.max(PersonalPlanVersion.version), 0)).where(
                PersonalPlanVersion.plan_id == plan.id
            )
        )
        + 1
    )
    version = PersonalPlanVersion(
        plan_id=plan.id,
        version=number,
        name=payload.name,
        goal=payload.goal,
        items=[i.model_dump(mode="json") for i in payload.items],
        based_content_version=plan.content_version,
        based_schedule_version=plan.schedule_version,
    )
    db.add(version)
    db.flush()
    result = {"plan_id": plan.id, "draft": version_json(version)}
    request_record(db, user, "draft", payload, result)
    return result


@router.post("/me/personal-plans/{plan_id}/versions/{version_id}:confirm")
def confirm(
    plan_id: UUID,
    version_id: UUID,
    payload: PlanConfirmInput,
    request: Request,
    db: DB,
    user: Student,
):
    lock_owner(db, user)
    plan = owned(db, user, plan_id, lock=True)
    operation = f"confirm:{plan_id}:{version_id}"
    previous = request_record(db, user, operation, payload)
    if previous is not None:
        return previous
    version = missing(
        db.scalar(
            select(PersonalPlanVersion).where(
                PersonalPlanVersion.id == version_id,
                PersonalPlanVersion.plan_id == plan.id,
            )
        )
    )
    expect_versions(
        plan, payload.expected_content_version, payload.expected_schedule_version
    )
    if version.source == "ai_generated":
        # Generated drafts go through the job-aware service so a rejected /
        # failed / not-ready suggestion cannot be confirmed manually.
        from app.capabilities import capabilities
        from app.plan_generation import confirm_generated_draft

        # Generated drafts stay behind the plan-generation capability; the
        # manual branch below is unaffected when the feature is off.
        if not capabilities(request.app.state.settings)["features"].get(
            "plan_generation"
        ):
            raise ApiError(409, "MODULE_NOT_ENABLED", "计划生成尚未开放")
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
    if plan.status == "archived" or version.confirmed_at is not None:
        raise ApiError(409, "DRAFT_UNAVAILABLE", "该草稿已确认或计划已停用")
    if (version.based_content_version, version.based_schedule_version) != (
        plan.content_version,
        plan.schedule_version,
    ):
        raise ApiError(
            409, "PLAN_VERSION_CONFLICT", "草稿已过期，请基于当前日程重新创建"
        )
    version.confirmed_at = utcnow()
    plan.name, plan.content_version, plan.status = (
        version.name,
        version.version,
        "active",
    )
    plan.schedule_version += 1
    # Keep cumulative delay and the history of completed older versions.
    first_day = date.fromisoformat(version.items[0]["date"])
    plan.checked_through = (
        first_day - timedelta(days=1) if first_day > date.min else None
    )
    for position, entry in enumerate(version.items):
        day = date.fromisoformat(entry["date"])
        db.add(
            PersonalPlanItem(
                plan_id=plan.id,
                version_id=version.id,
                position=position,
                original_date=day,
                current_date=day,
                kind=entry["kind"],
                target=entry["target"],
            )
        )
    db.flush()
    result = plan_json(db, plan)
    request_record(db, user, operation, payload, result)
    return result


@router.get("/me/personal-plan-items")
def today_items(db: DB, user: Student, limit: Limit = 100, offset: Offset = 0):
    from app.calculation import SHANGHAI

    today = utcnow().astimezone(SHANGHAI).date()
    query = (
        select(PersonalPlanItem)
        .join(PersonalPlan)
        .join(
            PersonalPlanVersion, PersonalPlanVersion.id == PersonalPlanItem.version_id
        )
        .where(
            PersonalPlan.user_id == user.id,
            PersonalPlan.status == "active",
            PersonalPlanVersion.version == PersonalPlan.content_version,
            PersonalPlanItem.current_date == today,
            PersonalPlanItem.kind == "train",
            PersonalPlanItem.completed_run_id.is_(None),
        )
    )

    def serialize(item):
        plan = db.get(PersonalPlan, item.plan_id)
        return {
            **item_json(item),
            "name": plan.name,
            "plan_id": plan.id,
            "personal_plan_item_id": item.id,
            "schedule_version": plan.schedule_version,
        }

    return page(
        db,
        query.order_by(PersonalPlanItem.created_at, PersonalPlanItem.id),
        serialize,
        limit,
        offset,
    )
