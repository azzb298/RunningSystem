from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import select

from app.auth import DB, Manager, Staff, Student, school_scope
from app.calculation import SHANGHAI
from app.catalog import Limit, Offset, missing, page, venue_json, version_json
from app.errors import ApiError
from app.models import (
    AdminAudit,
    AdminSchool,
    CampusPlan,
    CampusPlanVersion,
    RunReview,
    RunSession,
    School,
    TrackPoint,
    Venue,
    utcnow,
)
from app.record_policy import is_effective
from app.runs import admin_run, point_json, run_json
from app.schemas import Schema

router = APIRouter(prefix="/api/v1")


@router.get("/admin/audits")
def audits(db: DB, admin: Manager, limit: Limit = 50, offset: Offset = 0):
    ids = [s.id for s in schools_for(db, admin)]
    return page(
        db,
        select(AdminAudit)
        .where(AdminAudit.school_id.in_(ids))
        .order_by(AdminAudit.created_at.desc(), AdminAudit.id),
        lambda a: {
            "id": a.id,
            "action": a.action,
            "admin_id": a.admin_id,
            "resource_id": a.resource_id,
            "reason": a.reason,
            "created_at": a.created_at,
        },
        limit,
        offset,
    )


@router.get("/me/overview")
def overview(db: DB, user: Student):
    now = utcnow().astimezone(SHANGHAI)
    today = now.date()
    week_start = today - timedelta(days=today.weekday())
    start = datetime.combine(today - timedelta(days=27), datetime.min.time(), SHANGHAI)
    rows = list(
        db.scalars(
            select(RunSession)
            .where(
                RunSession.user_id == user.id,
                RunSession.state == "completed",
                RunSession.started_at >= start,
            )
            .order_by(RunSession.started_at)
        )
    )
    days = {
        today - timedelta(days=i): {
            "date": str(today - timedelta(days=i)),
            "record_count": 0,
            "distance_m": 0.0,
            "moving_s": 0.0,
        }
        for i in range(28)
    }
    for run in rows:
        day = run.started_at.astimezone(SHANGHAI).date()
        if (
            day in days
            and is_effective(run)
            and run.snapshot.get("recording_source") != "replay"
        ):
            days[day]["record_count"] += 1
            days[day]["distance_m"] += run.statistics["effective_distance_m"]
            days[day]["moving_s"] += run.statistics["moving_s"]
    week = [v for d, v in days.items() if d >= week_start]
    count, distance = (
        sum(v["record_count"] for v in week),
        sum(v["distance_m"] for v in week),
    )
    return {
        "as_of": utcnow(),
        "timezone": "Asia/Shanghai",
        "scope": "仅统计本小程序有效前台记录，异常与开发回放不计入",
        "week": {
            "record_count": count,
            "distance_m": round(distance, 3),
            "moving_s": sum(v["moving_s"] for v in week),
        },
        "trend": [days[d] for d in sorted(days)],
        "insight": f"本周在本小程序完成了 {count} 次运动，可打开记录查看具体结果。"
        if count
        else "本周暂无已保存记录，不生成训练评分。",
    }


def schools_for(db, admin):
    if admin.role == "platform":
        return list(db.scalars(select(School).order_by(School.created_at)))
    return list(
        db.scalars(
            select(School)
            .join(AdminSchool, AdminSchool.school_id == School.id)
            .where(AdminSchool.admin_id == admin.id)
            .order_by(School.created_at)
        )
    )


@router.get("/admin/catalog")
def catalog(db: DB, admin: Staff):
    schools = schools_for(db, admin)
    ids = [s.id for s in schools]
    plans = list(
        db.scalars(
            select(CampusPlan)
            .where(CampusPlan.school_id.in_(ids))
            .order_by(CampusPlan.created_at)
        )
    )
    return {
        "username": admin.username,
        "role": admin.role,
        "schools": [
            {"id": str(s.id), "name": s.name, "is_demo": s.is_demo} for s in schools
        ],
        "venues": [
            venue_json(db, v)
            for v in db.scalars(
                select(Venue).where(Venue.school_id.in_(ids)).order_by(Venue.created_at)
            )
        ],
        "plans": [
            {
                "id": str(p.id),
                "school_id": str(p.school_id),
                "name": p.name,
                "versions": [
                    version_json(v)
                    for v in db.scalars(
                        select(CampusPlanVersion)
                        .where(CampusPlanVersion.plan_id == p.id)
                        .order_by(CampusPlanVersion.version.desc())
                    )
                ],
            }
            for p in plans
        ],
    }


@router.get("/admin/runs")
def run_list(
    db: DB,
    admin: Staff,
    school_id: UUID | None = None,
    needs_review: bool = False,
    limit: Limit = 50,
    offset: Offset = 0,
):
    from app.organization import scoped_runs

    query = scoped_runs(db, admin)
    if school_id:
        school_scope(db, admin, school_id)
        query = query.where(RunSession.school_id == school_id)
    if needs_review:
        query = query.where(RunSession.decision["status"].astext == "pending_review")
    return page(
        db,
        query.order_by(RunSession.started_at.desc(), RunSession.id),
        run_json,
        limit,
        offset,
    )


@router.get("/admin/runs/{run_id}/points")
def review_points(
    run_id: UUID, db: DB, admin: Staff, limit: Limit = 100, offset: Offset = 0
):
    admin_run(run_id, db, admin)
    return page(
        db,
        select(TrackPoint)
        .where(TrackPoint.session_id == run_id)
        .order_by(TrackPoint.seq),
        lambda p: {**point_json(p), "quality": p.quality},
        limit,
        offset,
    )


class ReviewInput(Schema):
    review_key: UUID
    action: str
    reason: str


def review_json(review):
    return {
        "id": review.id,
        "review_key": review.review_key,
        "action": review.action,
        "admin_id": review.admin_id,
        "reason": review.reason,
        "previous_decision": review.previous_decision,
        "new_decision": review.new_decision,
        "created_at": review.created_at,
    }


@router.get("/admin/runs/{run_id}/reviews")
def reviews(run_id: UUID, db: DB, admin: Staff):
    admin_run(run_id, db, admin)
    run = missing(db.get(RunSession, run_id))
    return {
        "original_decision": run.original_decision,
        "items": [
            review_json(r)
            for r in db.scalars(
                select(RunReview)
                .where(RunReview.session_id == run_id)
                .order_by(RunReview.created_at)
            )
        ],
    }


@router.post("/admin/runs/{run_id}/reviews")
def review(run_id: UUID, payload: ReviewInput, db: DB, admin: Staff):
    admin_run(run_id, db, admin)
    raise ApiError(
        410,
        "REVIEW_RETIRED",
        "人工改分接口已停用；旧审计保留。管理标记将在后续阶段独立接入，不改变系统结算。",
    )
