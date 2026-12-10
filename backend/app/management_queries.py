"""One authorization/filter pipeline for management details and aggregates."""

from datetime import date, datetime, time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import Field, model_validator
from sqlalchemy import select

from app.auth import DB, Staff, school_scope
from app.calculation import SHANGHAI
from app.catalog import Limit, Offset, missing, page
from app.marks import latest, serialize
from app.models import (
    AdminSchool,
    CampusPlan,
    CampusPlanVersion,
    Course,
    CourseInvitation,
    CourseStudent,
    RunSession,
    User,
    utcnow,
)
from app.organization import course_scope, scoped_runs, teacher_courses
from app.record_policy import is_effective, validity_for
from app.runs import run_json
from app.schemas import Schema

router = APIRouter(prefix="/api/v1")


class Filters(Schema):
    school_id: UUID | None = None
    course_id: UUID | None = None
    class_name: str | None = Field(default=None, min_length=1, max_length=100)
    task_id: UUID | None = None
    student_id: UUID | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    validity: Literal["valid", "invalid", "unassessed"] | None = None
    mark: Literal["valid", "invalid", "none"] | None = None
    needs_review: bool = False
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=10000)

    @model_validator(mode="after")
    def ordered(self):
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValueError("结束日期不能早于开始日期")
        return self


FilterInput = Annotated[Filters, Query()]


def course_ids(db, admin, f):
    query = select(Course.id)
    if admin.role == "teacher":
        query = query.where(Course.id.in_(teacher_courses(admin)))
    elif admin.role != "platform":
        query = query.where(
            Course.school_id.in_(
                select(AdminSchool.school_id).where(AdminSchool.admin_id == admin.id)
            )
        )
    if f.school_id:
        query = query.where(Course.school_id == f.school_id)
    if f.course_id:
        query = query.where(Course.id == f.course_id)
    if f.class_name:
        query = query.where(Course.class_name == f.class_name)
    return query


def validate_scope(db, admin, f):
    if f.school_id:
        school_scope(db, admin, f.school_id)
    if f.course_id:
        course_scope(db, admin, f.course_id)
    if f.task_id:
        task = missing(db.get(CampusPlan, f.task_id))
        school_scope(db, admin, task.school_id)


def query_runs(db, admin, f):
    validate_scope(db, admin, f)
    query = scoped_runs(db, admin)
    if f.school_id:
        query = query.where(RunSession.school_id == f.school_id)
    if f.student_id:
        query = query.where(RunSession.user_id == f.student_id)
    if f.course_id or f.class_name:
        query = query.where(
            select(CourseStudent.user_id)
            .join(Course)
            .where(
                CourseStudent.user_id == RunSession.user_id,
                CourseStudent.course_id.in_(course_ids(db, admin, f)),
                Course.school_id == RunSession.school_id,
                CourseStudent.joined_at <= RunSession.started_at,
            )
            .exists()
        )
    if f.task_id:
        query = query.where(
            RunSession.plan_version_id.in_(
                select(CampusPlanVersion.id).where(
                    CampusPlanVersion.plan_id == f.task_id
                )
            )
        )
    if f.starts_on:
        query = query.where(
            RunSession.started_at >= datetime.combine(f.starts_on, time.min, SHANGHAI)
        )
    if f.ends_on:
        query = query.where(
            RunSession.started_at <= datetime.combine(f.ends_on, time.max, SHANGHAI)
        )
    if f.needs_review:
        query = query.where(RunSession.decision["status"].astext == "pending_review")
    return query


def filtered_rows(db, admin, f):
    # Shared system policy also handles historic rows without persisted validity.
    rows = db.scalars(
        query_runs(db, admin, f).order_by(RunSession.started_at.desc(), RunSession.id)
    )
    result = []
    for r in rows:
        mark = latest(db, r.id)
        if f.validity and validity_for(r)["status"] != f.validity:
            continue
        if f.mark and (mark.value if mark else "none") != f.mark:
            continue
        result.append((r, mark))
    return result


def totals(rows):
    valid = [
        r
        for r, m in rows
        if is_effective(r) and r.snapshot.get("recording_source") != "replay"
    ]
    return {
        "record_count": len(rows),
        "effective_count": len(valid),
        "invalid_count": sum(validity_for(r)["status"] == "invalid" for r, m in rows),
        "credited_count": sum(
            bool(r.decision and r.decision.get("credited")) for r, m in rows
        ),
        "credited_students": len(
            {r.user_id for r, m in rows if r.decision and r.decision.get("credited")}
        ),
        "distance_m": round(
            sum(r.statistics["effective_distance_m"] for r in valid), 3
        ),
        "management_valid": sum(m is not None and m.value == "valid" for r, m in rows),
        "management_invalid": sum(
            m is not None and m.value == "invalid" for r, m in rows
        ),
    }


@router.get("/admin/overview")
def overview(db: DB, admin: Staff, filters: FilterInput):
    return {
        "summary": totals(filtered_rows(db, admin, filters)),
        "timezone": "Asia/Shanghai",
        "filters": filters.model_dump(exclude={"limit", "offset"}),
        "scope": "仅当前授权记录；管理标记单列，不改变系统结果",
    }


def list_runs(db, admin, filters):
    rows = filtered_rows(db, admin, filters)
    selected = rows[filters.offset : filters.offset + filters.limit]
    return {
        "items": [
            {
                **run_json(r),
                "student_id": r.user_id,
                "school_id": r.school_id,
                "management_mark": serialize(db, m) if m else None,
            }
            for r, m in selected
        ],
        "next_offset": filters.offset + filters.limit
        if len(rows) > filters.offset + filters.limit
        else None,
        "summary": totals(rows),
    }


def students_query(db, admin, f):
    validate_scope(db, admin, f)
    query = select(User)
    if admin.role == "teacher":
        query = query.where(
            select(CourseStudent.user_id)
            .join(Course)
            .where(
                CourseStudent.user_id == User.id,
                CourseStudent.course_id.in_(teacher_courses(admin)),
                Course.school_id == User.school_id,
            )
            .exists()
        )
    elif admin.role != "platform":
        query = query.where(
            User.school_id.in_(
                select(AdminSchool.school_id).where(AdminSchool.admin_id == admin.id)
            )
        )
    if f.school_id:
        query = query.where(User.school_id == f.school_id)
    if f.student_id:
        query = query.where(User.id == f.student_id)
    if f.course_id or f.class_name:
        query = query.where(
            select(CourseStudent.user_id)
            .join(Course)
            .where(
                CourseStudent.user_id == User.id,
                CourseStudent.course_id.in_(course_ids(db, admin, f)),
                Course.school_id == User.school_id,
            )
            .exists()
        )
    if f.task_id:
        # Task eligibility (school + optional course audience) is applied here so
        # that list and detail endpoints share one authorization restriction.
        task = missing(db.get(CampusPlan, f.task_id))
        query = query.where(User.school_id == task.school_id)
        version = db.scalar(
            select(CampusPlanVersion)
            .where(CampusPlanVersion.plan_id == task.id)
            .order_by(CampusPlanVersion.version.desc())
            .limit(1)
        )
        if version and version.scope and version.scope["audience"] == "courses":
            query = query.where(
                User.id.in_(
                    select(CourseStudent.user_id).where(
                        CourseStudent.course_id.in_(
                            [UUID(v) for v in version.scope["course_ids"]]
                        )
                    )
                )
            )
    return query


@router.get("/admin/students")
def students(db: DB, admin: Staff, filters: FilterInput):
    query = students_query(db, admin, filters)
    rows = filtered_rows(db, admin, filters)
    by_user = {}
    for r, m in rows:
        by_user.setdefault(r.user_id, []).append((r, m))
    return page(
        db,
        query.order_by(User.created_at, User.id),
        lambda u: {
            "id": u.id,
            "school_id": u.school_id,
            "summary": totals(by_user.get(u.id, [])),
        },
        filters.limit,
        filters.offset,
    )


@router.get("/admin/students/{student_id}")
def student_detail(student_id: UUID, db: DB, admin: Staff, filters: FilterInput):
    f = filters.model_copy(update={"student_id": student_id})
    student = missing(
        db.scalar(students_query(db, admin, f).where(User.id == student_id))
    )
    return {"id": student.id, "school_id": student.school_id, **list_runs(db, admin, f)}


@router.get("/admin/courses/{course_id}/invitations")
def invitations(
    course_id: UUID, db: DB, admin: Staff, limit: Limit = 50, offset: Offset = 0
):
    course_scope(db, admin, course_id)
    now = utcnow()
    return page(
        db,
        select(CourseInvitation)
        .where(CourseInvitation.course_id == course_id)
        .order_by(CourseInvitation.created_at.desc(), CourseInvitation.id),
        lambda r: {
            "id": r.id,
            "created_at": r.created_at,
            "expires_at": r.expires_at,
            "status": "accepted"
            if r.consumed_by
            else "expired"
            if r.expires_at <= now
            else "pending",
            "student_id": r.consumed_by,
        },
        limit,
        offset,
    )
