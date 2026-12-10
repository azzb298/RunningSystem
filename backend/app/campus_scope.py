"""Published school/course eligibility evaluated at session start."""

from datetime import date
from uuid import UUID

from sqlalchemy import select

from app.errors import ApiError
from app.models import Course, CourseStudent


def check_scope(db, school_id, scope):
    if scope is None:
        return
    for course_id in scope.course_ids:
        course = db.get(Course, course_id)
        if course is None or course.school_id != school_id:
            raise ApiError(403, "TASK_COURSE_SCOPE_DENIED", "任务只能选择本校课程")


def eligible(db, user, version, day, at=None, check_dates=True):
    scope = version.scope
    if scope is None:  # Existing immutable publications retain their old scope.
        return True
    if check_dates and not date.fromisoformat(
        scope["starts_on"]
    ) <= day <= date.fromisoformat(scope["ends_on"]):
        return False
    if scope["audience"] == "school":
        return True
    query = (
        select(CourseStudent)
        .join(Course)
        .where(
            CourseStudent.user_id == user.id,
            CourseStudent.course_id.in_([UUID(v) for v in scope["course_ids"]]),
            Course.school_id == user.school_id,
        )
    )
    if at is not None:
        query = query.where(CourseStudent.joined_at <= at)
    return db.scalar(query) is not None
