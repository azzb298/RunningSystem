"""Independent management opinions; never rewrite running results."""

import hashlib
import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field, field_validator
from sqlalchemy import select

from app.auth import DB, Staff
from app.catalog import Limit, Offset, audit, missing, page
from app.errors import ApiError
from app.models import Admin, ManagementMark, RunSession
from app.organization import scoped_runs
from app.schemas import Schema

router = APIRouter(prefix="/api/v1")


class MarkInput(Schema):
    value: Literal["valid", "invalid"]
    reason: str = Field(min_length=1, max_length=500)
    expected_version: int = Field(strict=True, ge=0)
    request_key: UUID

    @field_validator("reason")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("请填写标记原因")
        return value.strip()


def serialize(db, row):
    return {
        "id": row.id,
        "version": row.version,
        "value": row.value,
        "reason": row.reason,
        "admin_id": row.admin_id,
        "author": db.get(Admin, row.admin_id).username,
        "created_at": row.created_at,
    }


def latest(db, run_id):
    return db.scalar(
        select(ManagementMark)
        .where(ManagementMark.session_id == run_id)
        .order_by(ManagementMark.version.desc())
        .limit(1)
    )


@router.get("/admin/runs/{run_id}/marks")
def history(run_id: UUID, db: DB, admin: Staff, limit: Limit = 50, offset: Offset = 0):
    missing(db.scalar(scoped_runs(db, admin).where(RunSession.id == run_id)))
    row = latest(db, run_id)
    result = page(
        db,
        select(ManagementMark)
        .where(ManagementMark.session_id == run_id)
        .order_by(ManagementMark.version.desc()),
        lambda r: serialize(db, r),
        limit,
        offset,
    )
    return {
        **result,
        "current": serialize(db, row) if row else None,
        "version": row.version if row else 0,
    }


@router.post("/admin/runs/{run_id}/marks", status_code=201)
def mark(run_id: UUID, payload: MarkInput, db: DB, admin: Staff):
    run = missing(
        db.scalar(
            scoped_runs(db, admin).where(RunSession.id == run_id).with_for_update()
        )
    )
    digest = hashlib.sha256(
        json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    prior = db.scalar(
        select(ManagementMark).where(
            ManagementMark.session_id == run_id,
            ManagementMark.request_key == payload.request_key,
        )
    )
    if prior:
        if prior.admin_id == admin.id and prior.request_hash == digest:
            return serialize(db, prior)
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "请求键已用于其他标记")
    current = latest(db, run_id)
    version = current.version if current else 0
    if payload.expected_version != version:
        raise ApiError(
            409, "MARK_VERSION_CONFLICT", "其他人员已更新标记，请查看最新记录后重试"
        )
    row = ManagementMark(
        session_id=run.id,
        version=version + 1,
        value=payload.value,
        reason=payload.reason,
        admin_id=admin.id,
        request_key=payload.request_key,
        request_hash=digest,
    )
    db.add(row)
    db.flush()
    audit(db, admin, run.school_id, "run.mark", run.id, payload.reason)
    return serialize(db, row)
