from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.calculation import SHANGHAI
from app.models import Course, CourseStudent, utcnow
from tests.test_ab import staff_fixture
from tests.test_campus_publish import payload, publish
from tests.test_m1_api import begin, finish, points_body, upload


def profile_id(api, token):
    response = api.request("GET", "/me/profile", token=token)
    assert response.status_code == 200, response.text
    return UUID(response.json()["id"])


def add_course(engine, school_id, name):
    with Session(engine) as db, db.begin():
        course = Course(school_id=UUID(school_id), name=name, class_name="C1")
        db.add(course)
        db.flush()
        return str(course.id)


def enroll(engine, course_id, user_id):
    with Session(engine) as db, db.begin():
        db.add(
            CourseStudent(
                course_id=UUID(course_id),
                user_id=user_id,
                joined_at=utcnow() - timedelta(days=1),
            )
        )


def tasks(api, token):
    response = api.request("GET", "/campus-plans", token=token)
    assert response.status_code == 200, response.text
    return [
        item
        for item in response.json()["items"]
        if item.get("id") == api.catalog["plan_id"]
    ]


def published_id(response):
    assert response.status_code == 201, response.text
    return response.json()["id"]


def start_request(api, token, plan_version_id):
    client_uuid = str(uuid4())
    response = api.request(
        "POST",
        "/runs",
        token=token,
        key="start:" + client_uuid,
        json={
            "client_uuid": client_uuid,
            "mode": "campus",
            "started_at": utcnow().isoformat(),
            "venue_id": api.catalog["venue_id"],
            "plan_version_id": plan_version_id,
        },
    )
    return response


def today():
    return utcnow().astimezone(SHANGHAI).date()


def test_course_audience_same_school_membership_and_teacher_denial(api, engine):
    admin, other = api.admin(), api.user("runner_b")
    teacher_token = staff_fixture(
        engine, api.catalog["school_id"], "teacher", "c01-teacher"
    )[1]
    other_id = profile_id(api, other)
    same = add_course(engine, api.catalog["school_id"], "same")
    foreign = add_course(engine, api.catalog["other_school_id"], "foreign")
    course_scope = {
        "audience": "courses",
        "course_ids": [same],
        "starts_on": today().isoformat(),
        "ends_on": (today() + timedelta(days=7)).isoformat(),
    }
    foreign_scope = {**course_scope, "course_ids": [foreign]}
    foreign_response = publish(api, admin, payload(api, engine, scope=foreign_scope))
    assert foreign_response.status_code == 403, foreign_response.text
    teacher_response = publish(
        api, teacher_token, payload(api, engine, scope=course_scope)
    )
    assert teacher_response.status_code == 403, teacher_response.text
    body = payload(api, engine, scope=course_scope)
    version_id = published_id(publish(api, admin, body))

    assert tasks(api, other) == []
    unenrolled_response = start_request(api, other, version_id)
    assert unenrolled_response.status_code == 403, unenrolled_response.text

    invalid = [
        {**course_scope, "course_ids": []},
        {**course_scope, "course_ids": [same, same]},
        {
            **course_scope,
            "starts_on": today().isoformat(),
            "ends_on": (today() - timedelta(days=1)).isoformat(),
        },
    ]
    for scope in invalid:
        response = publish(api, admin, payload(api, engine, scope=scope))
        assert response.status_code == 422, response.text

    enroll(engine, same, other_id)
    assert [t.get("id") for t in tasks(api, other)] == [api.catalog["plan_id"]]
    start_at = utcnow() - timedelta(seconds=40)
    run, _ = begin(
        api,
        other,
        mode="campus",
        start=start_at,
        venue_id=api.catalog["venue_id"],
        plan_version_id=version_id,
    )
    assert run["snapshot"]["task_scope"] == course_scope
    upload(api, other, run, points_body(start_at))
    result = finish(api, other, run, start_at + timedelta(seconds=40))
    assert result.status_code == 200, result.text
    assert result.json()["run"]["snapshot"]["task_scope"] == course_scope
    assert result.json()["run"]["decision"]["credited"] is True


def test_school_scope_dates_inclusive_and_snapshot_stable(api, engine):
    admin, token = api.admin(), api.user()
    future = payload(
        api,
        engine,
        scope={
            "audience": "school",
            "course_ids": [],
            "starts_on": (today() + timedelta(days=1)).isoformat(),
            "ends_on": (today() + timedelta(days=3)).isoformat(),
        },
    )
    future_response = publish(api, admin, future)
    future_id = published_id(future_response)
    assert tasks(api, token) == []
    future_denial = start_request(api, token, future_id)
    assert future_denial.status_code == 403, future_denial.text

    scope = {
        "audience": "school",
        "course_ids": [],
        "starts_on": today().isoformat(),
        "ends_on": today().isoformat(),
    }
    response = publish(
        api,
        admin,
        payload(
            api,
            engine,
            expected_version=future_response.json()["version"],
            scope=scope,
        ),
    )
    assert response.status_code == 201, response.text
    current_id = response.json()["id"]
    assert [t.get("id") for t in tasks(api, token)] == [api.catalog["plan_id"]]
    start_at = utcnow() - timedelta(seconds=40)
    run, _ = begin(
        api,
        token,
        mode="campus",
        start=start_at,
        venue_id=api.catalog["venue_id"],
        plan_version_id=current_id,
    )
    snapshot = run["snapshot"]
    assert snapshot["task_scope"] == scope

    newer = payload(
        api,
        engine,
        expected_version=response.json()["version"],
        rules={**snapshot["rules"], "target_runs": 12},
        scope={
            "audience": "school",
            "course_ids": [],
            "starts_on": (today() + timedelta(days=5)).isoformat(),
            "ends_on": (today() + timedelta(days=7)).isoformat(),
        },
    )
    newer_response = publish(api, admin, newer)
    assert newer_response.status_code == 201, newer_response.text
    newer_id = newer_response.json()["id"]
    assert newer_id != current_id
    current = api.request("GET", f"/runs/{run['id']}", token=token)
    assert current.status_code == 200, current.text
    assert current.json()["snapshot"] == snapshot

    upload(api, token, run, points_body(start_at))
    result = finish(api, token, run, start_at + timedelta(seconds=40))
    assert result.status_code == 200, result.text
    assert result.json()["run"]["snapshot"] == snapshot
    assert result.json()["run"]["decision"]["credited"] is True
