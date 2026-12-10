import copy
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from app.auth import DB, Manager, Student, school_scope
from app.calculation import in_time_window
from app.errors import ApiError
from app.models import (
    AdminAudit,
    CampusPlan,
    CampusPlanVersion,
    RunSession,
    School,
    TaskCredit,
    UserPlan,
    UserProfile,
    Venue,
    VenueNotice,
    utcnow,
)
from app.schemas import (
    CampusPlanInput,
    NoticeInput,
    PlanInput,
    ProfilePatch,
    Rules,
    SchoolInput,
    VenueInput,
)

router = APIRouter(prefix="/api/v1")
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10000)]


def missing(value, message="资源不存在"):
    if value is None:
        raise ApiError(404, "NOT_FOUND", message)
    return value


def page(db, query, serializer, limit, offset):
    rows = list(db.scalars(query.limit(limit + 1).offset(offset)))
    return {
        "items": [serializer(r) for r in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def audit(db, admin, school, action, resource, reason):
    db.add(
        AdminAudit(
            admin_id=admin.id,
            school_id=school,
            action=action,
            resource_id=resource,
            reason=reason,
        )
    )


def version_json(version):
    return {
        "id": version.id,
        "plan_id": version.plan_id,
        "version": version.version,
        "rules": version.rules,
        "scope": version.scope,
        "published_at": version.created_at,
    }


def venue_snapshot(venue):
    return {
        "id": str(venue.id),
        "school_id": str(venue.school_id),
        "is_demo": venue.is_demo,
        "coordinate_system": venue.coordinate_system,
        "boundary": copy.deepcopy(venue.boundary),
        "lap_config": copy.deepcopy(venue.lap_config),
    }


def venue_json(db, venue):
    now = utcnow()
    notices = list(
        db.scalars(
            select(VenueNotice)
            .where(
                VenueNotice.venue_id == venue.id,
                VenueNotice.starts_at <= now,
                VenueNotice.ends_at > now,
            )
            .order_by(VenueNotice.starts_at)
        )
    )
    status = venue.opening_status
    if any(n.closes_venue for n in notices):
        status = "closed"
    elif status == "open":
        if not venue.opening_hours:
            status = "unknown"
        elif not in_time_window(now, now, venue.opening_hours, list(range(1, 8))):
            status = "closed"
    return {
        **venue_snapshot(venue),
        "name": venue.name,
        "entrance": venue.entrance,
        "opening_status": status,
        "opening_hours": venue.opening_hours,
        "external_access": venue.external_access,
        "verified": venue.verified,
        "source_note": venue.source_note,
        "notices": [
            {
                "id": n.id,
                "message": n.message,
                "closes_venue": n.closes_venue,
                "starts_at": n.starts_at,
                "ends_at": n.ends_at,
            }
            for n in notices
        ],
    }


@router.get("/schools")
def schools(db: DB, limit: Limit = 50, offset: Offset = 0):
    return page(
        db,
        select(School).order_by(School.created_at, School.id),
        lambda s: {"id": s.id, "name": s.name, "is_demo": s.is_demo},
        limit,
        offset,
    )


@router.post("/admin/schools", status_code=201)
def create_school(payload: SchoolInput, db: DB, admin: Manager):
    if admin.role != "platform":
        raise ApiError(403, "PLATFORM_ADMIN_REQUIRED", "需要平台管理员")
    school = School(**payload.model_dump())
    db.add(school)
    db.flush()
    audit(db, admin, school.id, "school.create", school.id, "创建学校目录")
    return {"id": school.id, "name": school.name, "is_demo": school.is_demo}


@router.get("/venues")
def venues(
    db: DB, school_id: UUID | None = None, limit: Limit = 50, offset: Offset = 0
):
    query = select(Venue).order_by(Venue.created_at, Venue.id)
    if school_id:
        query = query.where(Venue.school_id == school_id)
    return page(db, query, lambda v: venue_json(db, v), limit, offset)


@router.get("/venues/{venue_id}")
def venue_detail(venue_id: UUID, db: DB):
    return venue_json(db, missing(db.get(Venue, venue_id)))


@router.post("/admin/venues", status_code=201)
def create_venue(payload: VenueInput, db: DB, admin: Manager):
    school_scope(db, admin, payload.school_id)
    school = missing(db.get(School, payload.school_id))
    data = payload.model_dump(mode="json")
    data["school_id"] = payload.school_id
    venue = Venue(**data, is_demo=school.is_demo)
    db.add(venue)
    db.flush()
    audit(db, admin, school.id, "venue.create", venue.id, "创建场地")
    return venue_json(db, venue)


@router.put("/admin/venues/{venue_id}")
def replace_venue(venue_id: UUID, payload: VenueInput, db: DB, admin: Manager):
    venue = missing(db.get(Venue, venue_id))
    school_scope(db, admin, venue.school_id)
    if payload.school_id != venue.school_id:
        raise ApiError(409, "SCHOOL_IMMUTABLE", "场地所属学校不可通过编辑变更")
    for key, value in payload.model_dump(mode="json").items():
        if key != "school_id":
            setattr(venue, key, value)
    audit(db, admin, venue.school_id, "venue.replace", venue.id, "更新场地资料")
    db.flush()
    return venue_json(db, venue)


@router.post("/admin/venues/{venue_id}/notices", status_code=201)
def create_notice(venue_id: UUID, payload: NoticeInput, db: DB, admin: Manager):
    venue = missing(db.get(Venue, venue_id))
    school_scope(db, admin, venue.school_id)
    notice = VenueNotice(venue_id=venue.id, **payload.model_dump())
    db.add(notice)
    db.flush()
    audit(db, admin, venue.school_id, "venue.notice", notice.id, payload.message)
    return {"id": notice.id}


def profile_json(db, user):
    profile = missing(db.get(UserProfile, user.id))
    return {
        "id": user.id,
        "school_id": user.school_id,
        "height_cm": profile.height_cm,
        "weight_kg": profile.weight_kg,
        "goal": profile.goal,
        "experience": profile.experience,
        "source": profile.source,
        "updated_at": profile.updated_at,
    }


@router.get("/me/profile")
def get_profile(db: DB, user: Student):
    return profile_json(db, user)


@router.patch("/me/profile")
@router.post("/me/profile:update")
def update_profile(payload: ProfilePatch, db: DB, user: Student):
    from app.models import User

    user = db.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    profile = missing(db.get(UserProfile, user.id))
    values = payload.model_dump(exclude_unset=True)
    if "school_id" in values:
        if values["school_id"]:
            missing(db.get(School, values["school_id"]))
        if values["school_id"] != user.school_id and db.scalar(
            select(RunSession.id).where(
                RunSession.user_id == user.id,
                RunSession.state.in_(["running", "paused", "awaiting_upload"]),
            )
        ):
            raise ApiError(409, "ACTIVE_RUN", "活动会话期间不能更换学校")
        user.school_id = values.pop("school_id")
    for key, value in values.items():
        setattr(profile, key, value)
    profile.source, profile.updated_at = "self_reported", utcnow()
    db.flush()
    return profile_json(db, user)


def user_plan_json(plan):
    return {
        "id": plan.id,
        "name": plan.name,
        "target": plan.target,
        "active": plan.active,
    }


@router.get("/me/plans")
def user_plans(db: DB, user: Student, limit: Limit = 50, offset: Offset = 0):
    return page(
        db,
        select(UserPlan)
        .where(UserPlan.user_id == user.id, UserPlan.active.is_(True))
        .order_by(UserPlan.created_at, UserPlan.id),
        user_plan_json,
        limit,
        offset,
    )


@router.post("/me/plans", status_code=201)
def create_user_plan(payload: PlanInput, db: DB, user: Student):
    plan = UserPlan(
        user_id=user.id, name=payload.name, target=payload.target.model_dump()
    )
    db.add(plan)
    db.flush()
    return user_plan_json(plan)


def own_plan(db, user, plan_id):
    return missing(
        db.scalar(
            select(UserPlan).where(UserPlan.id == plan_id, UserPlan.user_id == user.id)
        )
    )


@router.put("/me/plans/{plan_id}")
def update_user_plan(plan_id: UUID, payload: PlanInput, db: DB, user: Student):
    plan = own_plan(db, user, plan_id)
    plan.name, plan.target = payload.name, payload.target.model_dump()
    return user_plan_json(plan)


@router.delete("/me/plans/{plan_id}", status_code=204)
def delete_user_plan(plan_id: UUID, db: DB, user: Student):
    own_plan(db, user, plan_id).active = False


@router.post("/admin/campus-plans", status_code=201)
def create_campus_plan(payload: CampusPlanInput, db: DB, admin: Manager):
    school_scope(db, admin, payload.school_id)
    missing(db.get(School, payload.school_id))
    plan = CampusPlan(**payload.model_dump())
    db.add(plan)
    db.flush()
    audit(db, admin, plan.school_id, "plan.create", plan.id, "创建校园计划")
    return {"id": plan.id, "name": plan.name, "school_id": plan.school_id}


@router.post("/admin/campus-plans/{plan_id}/versions", status_code=201)
def publish_version(
    plan_id: UUID, payload: Rules, request: Request, db: DB, admin: Manager
):
    if request.app.state.settings.release_stage == "core":
        raise ApiError(
            410, "PUBLISH_ENDPOINT_RETIRED", "请使用带版本和幂等键的发布接口"
        )
    plan = missing(
        db.scalar(select(CampusPlan).where(CampusPlan.id == plan_id).with_for_update())
    )
    school_scope(db, admin, plan.school_id)
    for venue_id in payload.recognized_venue_ids:
        venue = missing(db.get(Venue, venue_id), "认可场地不存在")
        if (
            payload.min_laps > 0 or payload.distance_basis == "laps"
        ) and venue.lap_config is None:
            raise ApiError(422, "LAP_CONFIG_REQUIRED", "计圈规则需要场地检查区域")
    number = (
        db.scalar(
            select(func.coalesce(func.max(CampusPlanVersion.version), 0)).where(
                CampusPlanVersion.plan_id == plan.id
            )
        )
        + 1
    )
    version = CampusPlanVersion(
        plan_id=plan.id,
        version=number,
        rules=payload.model_dump(mode="json"),
        published_by=admin.id,
    )
    db.add(version)
    db.flush()
    audit(db, admin, plan.school_id, "plan.publish", version.id, f"发布版本 {number}")
    return version_json(version)


@router.get("/campus-plans")
def campus_plans(db: DB, user: Student, limit: Limit = 50, offset: Offset = 0):
    from app.calculation import SHANGHAI
    from app.campus_scope import eligible

    now = utcnow()
    items = []
    for plan in db.scalars(
        select(CampusPlan)
        .where(CampusPlan.school_id == user.school_id, CampusPlan.active.is_(True))
        .order_by(CampusPlan.created_at, CampusPlan.id)
    ):
        version = db.scalar(
            select(CampusPlanVersion)
            .where(CampusPlanVersion.plan_id == plan.id)
            .order_by(CampusPlanVersion.version.desc())
            .limit(1)
        )
        if version and eligible(
            db, user, version, now.astimezone(SHANGHAI).date(), at=now
        ):
            items.append(
                {
                    "id": plan.id,
                    "name": plan.name,
                    "school_id": plan.school_id,
                    "latest_version": version_json(version),
                }
            )
    return {
        "items": items[offset : offset + limit],
        "next_offset": offset + limit if len(items) > offset + limit else None,
    }


@router.get("/me/task-progress")
def task_progress(db: DB, user: Student):
    credits = db.execute(
        select(
            TaskCredit.plan_id,
            func.count(TaskCredit.id),
            func.sum(TaskCredit.distance_m),
        )
        .where(TaskCredit.user_id == user.id, TaskCredit.active.is_(True))
        .group_by(TaskCredit.plan_id)
    ).all()
    totals = {row[0]: (row[1], float(row[2])) for row in credits}
    items = []
    for plan in db.scalars(
        select(CampusPlan)
        .where(CampusPlan.school_id == user.school_id, CampusPlan.active.is_(True))
        .order_by(CampusPlan.created_at, CampusPlan.id)
    ):
        version = db.scalar(
            select(CampusPlanVersion)
            .where(CampusPlanVersion.plan_id == plan.id)
            .order_by(CampusPlanVersion.version.desc())
            .limit(1)
        )
        from app.calculation import SHANGHAI
        from app.campus_scope import eligible

        if version is None or not eligible(
            db, user, version, utcnow().astimezone(SHANGHAI).date(), check_dates=False
        ):
            continue
        count, distance = totals.get(plan.id, (0, 0.0))
        items.append(
            {
                "plan_id": plan.id,
                "scope": version.scope,
                "plan_version_id": version.id,
                "credited_runs": count,
                "credited_distance_m": distance,
                "target_runs": version.rules["target_runs"],
                "target_distance_m": version.rules.get("target_distance_m"),
                "remaining_runs": max(0, version.rules["target_runs"] - count),
            }
        )
    return {"items": items, "timezone": "Asia/Shanghai"}
