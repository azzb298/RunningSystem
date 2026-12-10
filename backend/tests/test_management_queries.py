"""DEV-D04: management aggregates, task audience and invitations share one scope.

Real PostgreSQL regression: the run list, overview summary and student detail all
use the same authorized restriction; management marks are counted separately and
never change system validity; task audience filters student list and detail the
same way; invitation listing derives state and never leaks token hashes.
"""

from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.calculation import SHANGHAI
from app.models import (
    Course,
    CourseInvitation,
    CourseStudent,
    CourseTeacher,
    utcnow,
)
from tests.test_ab import staff_fixture
from tests.test_campus_publish import payload, publish
from tests.test_m2 import completed


def profile_id(api, token):
    response = api.request("GET", "/me/profile", token=token)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def add_course(engine, school_id, name):
    with Session(engine) as db, db.begin():
        course = Course(school_id=UUID(school_id), name=name, class_name="C1")
        db.add(course)
        db.flush()
        return str(course.id)


def link(engine, model, course_id, **fields):
    with Session(engine) as db, db.begin():
        db.add(model(course_id=UUID(course_id), **fields))
        db.flush()


def enroll(engine, course_id, user_id):
    link(
        engine,
        CourseStudent,
        course_id,
        user_id=UUID(user_id),
        joined_at=utcnow() - timedelta(days=1),
    )


def today():
    return utcnow().astimezone(SHANGHAI).date()


def prepare(api, engine):
    teacher_a = staff_fixture(engine, api.catalog["school_id"], "teacher", "d04-a")[1]
    teacher_b = staff_fixture(engine, api.catalog["school_id"], "teacher", "d04-b")[1]
    staff_id = _staff_id(engine, "d04-a")
    token_a, token_b = api.user("d04_a"), api.user("d04_b")
    student_a, student_b = profile_id(api, token_a), profile_id(api, token_b)
    course = add_course(engine, api.catalog["school_id"], "d04-course")
    link(engine, CourseTeacher, course, admin_id=UUID(staff_id))
    enroll(engine, course, student_a)
    return teacher_a, teacher_b, token_a, token_b, student_a, student_b, course


def _staff_id(engine, username):
    from sqlalchemy import select

    from app.models import Admin

    with Session(engine) as db:
        return str(db.scalar(select(Admin.id).where(Admin.username == username)))


def test_runs_overview_students_and_marks_share_scope(api, engine):
    teacher_a, teacher_b, token_a, token_b, student_a, student_b, course = prepare(
        api, engine
    )
    admin = api.admin()
    run_a, run_b = completed(api, token_a)["id"], completed(api, token_b)["id"]
    filters = {"course_id": course, "limit": 1}

    listed = api.request("GET", "/admin/runs", token=teacher_a, params=filters)
    assert listed.status_code == 200, listed.text
    assert [r["id"] for r in listed.json()["items"]] == [run_a]

    overview = api.request("GET", "/admin/overview", token=teacher_a, params=filters)
    assert overview.status_code == 200, overview.text
    summary = overview.json()["summary"]
    assert summary == listed.json()["summary"]
    assert summary["effective_count"] == 1
    assert summary["record_count"] == 1

    students = api.request(
        "GET", "/admin/students", token=teacher_a, params={"course_id": course}
    )
    assert students.status_code == 200, students.text
    assert [u["id"] for u in students.json()["items"]] == [student_a]
    detail = api.request(
        "GET", f"/admin/students/{student_b}", token=teacher_a, params=filters
    )
    assert detail.status_code == 404, detail.text

    # Unrelated teacher: empty without filters, rejected when naming the course.
    assert (
        api.request("GET", "/admin/runs", token=teacher_b).json()["items"] == []
    )
    denied = api.request("GET", "/admin/runs", token=teacher_b, params=filters)
    assert denied.status_code == 403, denied.text

    both = api.request("GET", "/admin/runs", token=admin)
    assert both.status_code == 200, both.text
    assert {r["id"] for r in both.json()["items"]} == {run_a, run_b}

    marked = api.request(
        "POST",
        f"/admin/runs/{run_a}/marks",
        token=teacher_a,
        json={
            "value": "invalid",
            "reason": "D04 复核",
            "expected_version": 0,
            "request_key": str(uuid4()),
        },
    )
    assert marked.status_code == 201, marked.text

    after = api.request("GET", "/admin/overview", token=teacher_a, params=filters)
    assert after.status_code == 200, after.text
    marked_summary = after.json()["summary"]
    assert marked_summary["effective_count"] == 1
    assert marked_summary["management_invalid"] == 1
    assert marked_summary["credited_count"] == summary["credited_count"]
    run = api.request("GET", f"/runs/{run_a}", token=token_a)
    assert run.status_code == 200, run.text
    assert run.json()["validity"]["status"] == "valid"
    points = api.request("GET", f"/runs/{run_a}/points?limit=100", token=token_a)
    assert points.status_code == 200, points.text

    filtered = api.request(
        "GET", "/admin/runs", token=teacher_a, params={**filters, "mark": "invalid"}
    )
    assert [r["id"] for r in filtered.json()["items"]] == [run_a]

    reversed_dates = api.request(
        "GET",
        "/admin/runs",
        token=teacher_a,
        params={**filters, "starts_on": "2026-02-02", "ends_on": "2026-02-01"},
    )
    assert reversed_dates.status_code == 422, reversed_dates.text

    cross = api.request(
        "GET",
        "/admin/runs",
        token=admin,
        params={"school_id": api.catalog["other_school_id"]},
    )
    assert cross.status_code == 403, cross.text


def test_task_audience_list_and_detail_agree(api, engine):
    _, _, _, token_b, student_a, student_b, course = prepare(api, engine)
    schooladmin = api.admin()
    body = payload(
        api,
        engine,
        scope={
            "audience": "courses",
            "course_ids": [course],
            "starts_on": today().isoformat(),
            "ends_on": (today() + timedelta(days=7)).isoformat(),
        },
    )
    created = publish(api, schooladmin, body)
    assert created.status_code == 201, created.text
    task_id = api.catalog["plan_id"]
    params = {"task_id": task_id}

    roster = api.request("GET", "/admin/students", token=schooladmin, params=params)
    assert roster.status_code == 200, roster.text
    assert [u["id"] for u in roster.json()["items"]] == [student_a]

    outsider = api.request(
        "GET", f"/admin/students/{student_b}", token=schooladmin, params=params
    )
    assert outsider.status_code == 404, outsider.text
    member = api.request(
        "GET", f"/admin/students/{student_a}", token=schooladmin, params=params
    )
    assert member.status_code == 200, member.text
    assert member.json()["id"] == student_a


def test_invitation_states_scope_and_secret_omission(api, engine):
    teacher_a, teacher_b, _, _, student_a, _, course = prepare(api, engine)
    now = utcnow()
    staff_id = _staff_id(engine, "d04-a")
    with Session(engine) as db, db.begin():
        rows = [
            (uuid4().hex, now + timedelta(days=3), None),
            (uuid4().hex, now + timedelta(days=3), UUID(student_a)),
            (uuid4().hex, now - timedelta(days=1), None),
        ]
        for token_hash, expires_at, consumed_by in rows:
            db.add(
                CourseInvitation(
                    course_id=UUID(course),
                    created_by=UUID(staff_id),
                    token_hash=token_hash,
                    expires_at=expires_at,
                    consumed_by=consumed_by,
                )
            )
        db.flush()
    hashes = {token_hash for token_hash, _, _ in rows}
    assert len(hashes) == len(rows)

    listed = api.request("GET", f"/admin/courses/{course}/invitations", token=teacher_a)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    items = body["items"]
    assert sorted(i["status"] for i in items) == ["accepted", "expired", "pending"]
    accepted = [i for i in items if i["status"] == "accepted"][0]
    assert accepted["student_id"] == student_a
    assert all(i["student_id"] is None for i in items if i["status"] != "accepted")
    for item in items:
        assert "token_hash" not in item
        assert "invitation_token" not in item
    for secret in hashes:
        assert secret not in listed.text

    denied = api.request("GET", f"/admin/courses/{course}/invitations", token=teacher_b)
    assert denied.status_code == 403, denied.text
