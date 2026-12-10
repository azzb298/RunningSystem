"""Append-only task drafts, explicitly published via the version endpoint."""

import hashlib
import json
from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import func, select

from app.auth import DB, Manager, school_scope
from app.campus_publish import check_venues
from app.campus_scope import check_scope
from app.catalog import Limit, Offset, audit, missing, page
from app.errors import ApiError
from app.models import CampusPlan, CampusPlanVersion, CampusTaskDraft
from app.task_scope_schemas import CampusDraftInput

router = APIRouter(prefix="/api/v1")


def draft_json(draft):
    return {
        "id": draft.id,
        "plan_id": draft.plan_id,
        "created_by": draft.created_by,
        "created_at": draft.created_at,
        **draft.payload,
    }


@router.get("/admin/campus-plans/{plan_id}/drafts")
def drafts(
    plan_id: UUID, db: DB, admin: Manager, limit: Limit = 50, offset: Offset = 0
):
    plan = missing(db.get(CampusPlan, plan_id))
    school_scope(db, admin, plan.school_id)
    return page(
        db,
        select(CampusTaskDraft)
        .where(CampusTaskDraft.plan_id == plan_id)
        .order_by(CampusTaskDraft.created_at.desc(), CampusTaskDraft.id),
        draft_json,
        limit,
        offset,
    )


@router.post("/admin/campus-plans/{plan_id}/drafts", status_code=201)
def save_draft(plan_id: UUID, payload: CampusDraftInput, db: DB, admin: Manager):
    plan = missing(
        db.scalar(select(CampusPlan).where(CampusPlan.id == plan_id).with_for_update())
    )
    school_scope(db, admin, plan.school_id)
    body = payload.model_dump(mode="json")
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    prior = db.scalar(
        select(CampusTaskDraft).where(
            CampusTaskDraft.plan_id == plan_id,
            CampusTaskDraft.request_key == payload.request_key,
        )
    )
    if prior:
        if prior.request_hash == digest and prior.created_by == admin.id:
            return draft_json(prior)
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "草稿请求键已用于其他内容")
    latest = db.scalar(
        select(func.coalesce(func.max(CampusPlanVersion.version), 0)).where(
            CampusPlanVersion.plan_id == plan_id
        )
    )
    if not plan.active or latest != payload.expected_version:
        raise ApiError(409, "VERSION_CONFLICT", "任务版本已变化或停用，请刷新")
    check_scope(db, plan.school_id, payload.scope)
    check_venues(db, payload.rules)
    row = CampusTaskDraft(
        plan_id=plan.id,
        created_by=admin.id,
        request_key=payload.request_key,
        request_hash=digest,
        payload=body,
    )
    db.add(row)
    db.flush()
    audit(db, admin, plan.school_id, "plan.draft", row.id, "保存任务草稿，不发布")
    return draft_json(row)
