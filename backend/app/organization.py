"""A-stage organization foundation. School binding never follows run venue."""

import hashlib
import secrets
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select

from app.auth import DB, Manager, Staff, Student, password_hash, school_scope
from app.catalog import Limit, Offset, audit, missing, page
from app.errors import ApiError
from app.models import (
    Admin,
    AdminSchool,
    Course,
    CourseInvitation,
    CourseStudent,
    CourseTeacher,
    RunSession,
    School,
    User,
    utcnow,
)
from app.schemas import Schema

router = APIRouter(prefix="/api/v1")


def teacher_courses(admin):
    return select(CourseTeacher.course_id).where(CourseTeacher.admin_id == admin.id)


def scoped_runs(db, admin):
    if admin.role == "teacher":
        # Conservative scope: only records made after course enrollment, in the
        # same bound school. Changing venue does not change this ownership.
        return select(RunSession).where(
            select(CourseStudent.user_id)
            .join(Course, Course.id == CourseStudent.course_id)
            .join(User, User.id == CourseStudent.user_id)
            .where(
                CourseStudent.user_id == RunSession.user_id,
                CourseStudent.course_id.in_(teacher_courses(admin)),
                Course.school_id == RunSession.school_id,
                User.school_id == Course.school_id,
                RunSession.started_at >= CourseStudent.joined_at,
            )
            .exists()
        )
    if admin.role == "platform":
        return select(RunSession)
    return select(RunSession).where(
        RunSession.school_id.in_(
            select(AdminSchool.school_id).where(AdminSchool.admin_id == admin.id)
        )
    )


def course_scope(db, admin, course_id):
    course = missing(db.get(Course, course_id))
    if admin.role == "teacher":
        if db.get(CourseTeacher, (course_id, admin.id)) is None:
            raise ApiError(403, "COURSE_SCOPE_DENIED", "无权访问该课程／班级")
    else:
        school_scope(db, admin, course.school_id)
    return course


class AccountInput(Schema):
    school_id: UUID
    username: str = Field(min_length=3, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    password: str = Field(min_length=12, max_length=128)
    role: Literal["teacher", "school"]


@router.get("/admin/accounts")
def accounts(db: DB, admin: Manager, limit: Limit = 50, offset: Offset = 0):
    query = select(Admin)
    if admin.role != "platform":
        query = query.where(
            Admin.id.in_(
                select(AdminSchool.admin_id).where(
                    AdminSchool.school_id.in_(
                        select(AdminSchool.school_id).where(
                            AdminSchool.admin_id == admin.id
                        )
                    )
                )
            )
        )
    return page(
        db,
        query.order_by(Admin.created_at, Admin.id),
        lambda a: {"id": a.id, "username": a.username, "role": a.role},
        limit,
        offset,
    )


@router.post("/admin/accounts", status_code=201)
def create_account(payload: AccountInput, db: DB, admin: Manager):
    if admin.role not in ("school_super", "platform"):
        raise ApiError(403, "ACCOUNT_MANAGE_DENIED", "需要本校超级管理员权限")
    school_scope(db, admin, payload.school_id)
    missing(db.get(School, payload.school_id))
    row = Admin(
        username=payload.username,
        password_hash=password_hash(payload.password),
        role=payload.role,
    )
    db.add(row)
    db.flush()
    db.add(AdminSchool(admin_id=row.id, school_id=payload.school_id))
    audit(db, admin, payload.school_id, "account.create", row.id, "创建学校账号")
    return {"id": row.id, "username": row.username, "role": row.role}


class CourseInput(Schema):
    school_id: UUID
    name: str = Field(min_length=1, max_length=100, pattern=r".*\S.*")
    class_name: str = Field(min_length=1, max_length=100, pattern=r".*\S.*")
    teacher_id: UUID


@router.post("/admin/courses", status_code=201)
def create_course(payload: CourseInput, db: DB, admin: Manager):
    school_scope(db, admin, payload.school_id)
    teacher = missing(db.get(Admin, payload.teacher_id))
    if (
        teacher.role != "teacher"
        or db.get(AdminSchool, (teacher.id, payload.school_id)) is None
    ):
        raise ApiError(403, "TEACHER_SCOPE_DENIED", "教师必须属于该学校")
    row = Course(
        school_id=payload.school_id,
        name=payload.name.strip(),
        class_name=payload.class_name.strip(),
    )
    db.add(row)
    db.flush()
    db.add(CourseTeacher(course_id=row.id, admin_id=teacher.id))
    audit(db, admin, row.school_id, "course.create", row.id, "建立课程与班级")
    return course_json(row)


def course_json(row):
    return {
        "id": row.id,
        "school_id": row.school_id,
        "name": row.name,
        "class_name": row.class_name,
    }


@router.get("/admin/courses")
def courses(db: DB, admin: Staff, limit: Limit = 50, offset: Offset = 0):
    query = select(Course)
    if admin.role == "teacher":
        query = query.where(Course.id.in_(teacher_courses(admin)))
    elif admin.role != "platform":
        query = query.where(
            Course.school_id.in_(
                select(AdminSchool.school_id).where(AdminSchool.admin_id == admin.id)
            )
        )
    return page(
        db, query.order_by(Course.created_at, Course.id), course_json, limit, offset
    )


@router.post("/admin/courses/{course_id}/invitations", status_code=201)
def invite(course_id: UUID, db: DB, admin: Staff):
    course = course_scope(db, admin, course_id)
    raw = secrets.token_urlsafe(32)
    row = CourseInvitation(
        course_id=course_id,
        created_by=admin.id,
        token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        expires_at=utcnow() + timedelta(days=7),
    )
    db.add(row)
    db.flush()
    audit(db, admin, course.school_id, "invitation.create", row.id, "创建单人课程邀请")
    return {"invitation_token": raw, "expires_at": row.expires_at, "single_use": True}


class AcceptInvitation(Schema):
    invitation_token: str = Field(min_length=20, max_length=100)


@router.post("/me/course-invitations:accept")
def accept(payload: AcceptInvitation, db: DB, user: Student):
    # Same user lock order as starting a run / changing school.
    user = db.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    row = missing(
        db.scalar(
            select(CourseInvitation)
            .where(
                CourseInvitation.token_hash
                == hashlib.sha256(payload.invitation_token.encode()).hexdigest()
            )
            .with_for_update()
        )
    )
    course = missing(db.get(Course, row.course_id))
    if user.school_id != course.school_id:
        raise ApiError(
            403, "INVITATION_SCHOOL_MISMATCH", "课程与绑定学校不一致，不自动修改学校"
        )
    if row.consumed_by == user.id:
        return course_json(course)
    if row.consumed_by is not None or row.expires_at <= utcnow():
        raise ApiError(409, "INVITATION_UNAVAILABLE", "邀请已使用或过期")
    if db.get(CourseStudent, (course.id, user.id)) is None:
        db.add(CourseStudent(course_id=course.id, user_id=user.id))
    row.consumed_by = user.id
    return course_json(course)


@router.get("/me/courses")
def my_courses(db: DB, user: Student):
    rows = db.scalars(
        select(Course)
        .join(CourseStudent)
        .where(CourseStudent.user_id == user.id, Course.school_id == user.school_id)
        .order_by(Course.created_at, Course.id)
    )
    return {"items": [course_json(r) for r in rows]}
