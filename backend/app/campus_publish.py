"""Campus plan publication: immutable rule versions with idempotent request keys.

Based on kb/chunks.jsonl chunk-tasks-dev-c01-01 (versions are immutable, only
authorized staff publish), chunk-architecture-6-01 (publishing uses an
idempotency key; same key with different content is 409) and
chunk-ab-dev-a03-01 (teachers cannot gain write access via publishing).
"""

import hashlib
import json
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import func, select

from app.auth import DB, Manager, school_scope
from app.campus_scope import check_scope
from app.catalog import audit, missing, version_json
from app.errors import ApiError
from app.models import CampusPlan, CampusPlanVersion, Venue
from app.schemas import Rules, Schema
from app.task_scope_schemas import TaskScope

router = APIRouter(prefix="/api/v1")


class PublishInput(Schema):
    scope: TaskScope | None = None
    rules: Rules
    expected_version: int = Field(strict=True, ge=0)
    request_key: str = Field(
        min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$"
    )


def request_hash(rules, expected_version, scope=None):
    body = {
        "rules": rules.model_dump(mode="json"),
        "expected_version": expected_version,
    }
    if scope is not None:
        body["scope"] = scope.model_dump(mode="json")
    canonical = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def existing_version(db, plan_id, request_key):
    return db.scalar(
        select(CampusPlanVersion).where(
            CampusPlanVersion.plan_id == plan_id,
            CampusPlanVersion.request_key == request_key,
        )
    )


def check_venues(db, rules):
    for venue_id in rules.recognized_venue_ids:
        venue = missing(db.get(Venue, venue_id), "认可场地不存在")
        if (
            rules.min_laps > 0 or rules.distance_basis == "laps"
        ) and venue.lap_config is None:
            raise ApiError(422, "LAP_CONFIG_REQUIRED", "计圈规则需要场地检查区域")


@router.post("/admin/campus-plans/{plan_id}/versions:publish", status_code=201)
def publish_plan_version(
    plan_id: UUID, payload: PublishInput, request: Request, db: DB, admin: Manager
):
    plan = missing(
        db.scalar(select(CampusPlan).where(CampusPlan.id == plan_id).with_for_update())
    )
    school_scope(db, admin, plan.school_id)
    content_hash = request_hash(payload.rules, payload.expected_version, payload.scope)
    previous = existing_version(db, plan.id, payload.request_key)
    if previous is not None:
        if previous.published_by == admin.id and previous.request_hash == content_hash:
            return version_json(previous)
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "同一幂等键已用于不同内容")
    if not plan.active:
        raise ApiError(409, "PLAN_INACTIVE", "校园任务已停用")
    latest = db.scalar(
        select(func.coalesce(func.max(CampusPlanVersion.version), 0)).where(
            CampusPlanVersion.plan_id == plan.id
        )
    )
    if latest != payload.expected_version:
        raise ApiError(409, "VERSION_CONFLICT", "任务版本已变化，请刷新后重试")
    if request.app.state.settings.release_stage == "core" and payload.scope is None:
        raise ApiError(422, "TASK_SCOPE_REQUIRED", "请配置任务范围与起止日期")
    check_scope(db, plan.school_id, payload.scope)
    check_venues(db, payload.rules)
    version = CampusPlanVersion(
        plan_id=plan.id,
        version=latest + 1,
        rules=payload.rules.model_dump(mode="json"),
        published_by=admin.id,
        scope=payload.scope.model_dump(mode="json") if payload.scope else None,
        request_key=payload.request_key,
        request_hash=content_hash,
    )
    db.add(version)
    db.flush()
    audit(
        db,
        admin,
        plan.school_id,
        "plan.publish",
        version.id,
        f"发布版本 {version.version}",
    )
    return version_json(version)
