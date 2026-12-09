from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import issue_token, password_hash
from app.calculation import calculate
from app.models import (
    Admin,
    AdminSchool,
    CourseStudent,
    RunSession,
    TrackPoint,
    Venue,
    utcnow,
)
from app.record_policy import assess
from tests.conftest import migrate
from tests.test_calculation import START
from tests.test_m1_api import begin, finish, points_body, upload
from tests.test_m2 import completed


def test_default_stage_and_free_run_finish_idempotence(api):
    api.app.state.settings.release_stage = "free_run"
    token = api.user()
    caps = api.request("GET", "/capabilities").json()
    assert caps["run_modes"] == ["free"]
    assert not any(
        caps["features"][k] for k in ("pet", "assistant", "plans", "manual_review")
    )
    for path in ("/me/plans", "/fortune/today", "/me/task-progress"):
        assert (
            api.request("GET", path, token=token).json()["error"]["code"]
            == "MODULE_NOT_ENABLED"
        )
    r = api.request(
        "POST",
        "/runs",
        token=token,
        key="disabled-campus",
        json={
            "client_uuid": str(uuid4()),
            "mode": "campus",
            "started_at": utcnow().isoformat(),
            "venue_id": api.catalog["venue_id"],
            "plan_version_id": api.catalog["plan_version_id"],
        },
    )
    assert r.status_code == 409
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    data = points_body(start)
    upload(api, token, run, data[:-1])
    end = start + timedelta(seconds=40)
    pending = finish(api, token, run, end).json()["run"]
    assert (
        pending["state"] == "awaiting_upload"
        and pending["validity"]["status"] == "unassessed"
    )
    upload(api, token, run, data[-1:])
    result = finish(api, token, run, end).json()["run"]
    assert result["validity"]["status"] == "valid"
    assert result["extensions"]["personal_plan"] == {"status": "not_associated"}
    assert finish(api, token, run, end).json()["run"] == result
    assert (
        api.request("GET", "/me/overview", token=token).json()["week"]["record_count"]
        == 1
    )


def test_invalid_record_excluded_from_statistics_feedback_and_analysis(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    result = finish(api, token, run, start + timedelta(seconds=40), last=0).json()[
        "run"
    ]
    assert result["state"] == "completed"
    assert result["validity"]["status"] == "invalid"
    assert not result["extensions"]["eligible"]
    for method, suffix, kwargs in [
        ("POST", "feedback", {"json": {"feeling": "easy"}}),
        ("POST", "analysis", {}),
        ("GET", "analysis", {}),
    ]:
        response = api.request(
            method, f"/runs/{run['id']}/{suffix}", token=token, **kwargs
        )
        assert (
            response.status_code == 409
            and response.json()["error"]["code"] == "INVALID_RUN"
        )
    assert (
        api.request("GET", "/me/overview", token=token).json()["week"]["record_count"]
        == 0
    )
    assert (
        api.request("GET", "/me/runs", token=token).json()["items"][0]["id"]
        == run["id"]
    )


def test_month_boundary_pagination_ownership_and_replay_exclusion(api, engine):
    token = api.user()
    runs = [completed(api, token) for _ in range(5)]
    # A controlled database fixture tests calendar boundaries independent of clock.
    with Session(engine) as db, db.begin():
        for i, run in enumerate(runs):
            row = db.get(RunSession, UUID(run["id"]))
            row.started_at = datetime(
                2026, 11, 30, 15, 59, 59, tzinfo=timezone.utc
            ) + timedelta(seconds=i)
            if i == 2:
                row.validity = {"status": "invalid", "reasons": ["location_gap"]}
            if i == 3:
                row.snapshot = {**row.snapshot, "recording_source": "replay"}
    first = api.request("GET", "/me/runs?month=2026-12&limit=2", token=token).json()
    second = api.request(
        "GET", "/me/runs?month=2026-12&limit=2&offset=2", token=token
    ).json()
    assert len({r["id"] for r in first["items"] + second["items"]}) == 4
    assert first["summary"] == second["summary"]
    assert first["summary"]["valid_count"] == 2
    assert (
        first["summary"]["invalid_count"] == 1 and first["summary"]["replay_count"] == 1
    )
    assert first["summary"]["distance_m"] == pytest.approx(400, abs=0.1)
    assert second["next_offset"] is None
    assert (
        len(api.request("GET", "/me/runs?month=2026-11", token=token).json()["items"])
        == 1
    )
    assert (
        api.request("GET", "/me/runs?month=2026-10", token=token).json()["summary"][
            "valid_count"
        ]
        == 0
    )
    for month in ("2026-00", "2026-13", "0000-01", "2026-1", "9999-12"):
        assert (
            api.request("GET", "/me/runs?month=" + month, token=token).status_code
            == 422
        )
    other = api.user("other-owner")
    assert (
        api.request("GET", "/me/runs?month=2026-12", token=other).json()["items"] == []
    )


def test_cross_campus_free_run_keeps_bound_school(api, engine):
    token = api.user()
    with Session(engine) as db, db.begin():
        venue = db.get(Venue, UUID(api.catalog["venue_id"]))
        venue.school_id = UUID(api.catalog["other_school_id"])
        venue.external_access = "allowed"
    run, _ = begin(api, token, venue_id=api.catalog["venue_id"])
    assert run["snapshot"]["venue"]["school_id"] == api.catalog["other_school_id"]
    assert (
        api.request("GET", "/me/profile", token=token).json()["school_id"]
        == api.catalog["school_id"]
    )
    with Session(engine) as db:
        assert (
            str(db.get(RunSession, UUID(run["id"])).school_id)
            == api.catalog["school_id"]
        )


def test_isolated_jump_repair_preserves_raw_and_refuses_long_gap():
    points = [
        {
            "seq": i + 1,
            "latitude": i * 10 / 111195.08,
            "longitude": 0,
            "accuracy": 3,
            "collected_at": START + timedelta(seconds=i * 5),
        }
        for i in range(5)
    ]
    points[2]["longitude"] = 0.1
    stats = calculate(points, [], START, START + timedelta(seconds=20))
    assert assess(stats)["status"] == "valid"
    assert stats["effective_distance_m"] == pytest.approx(40, abs=0.1)
    assert [2, 4] in stats["processed_segments"]
    assert points[2]["longitude"] == 0.1
    assert stats["point_quality"]["3"] == ["isolated_jump_removed"]
    for p in points:
        p["collected_at"] = START + timedelta(seconds=(p["seq"] - 1) * 20)
    stats = calculate(points, [], START, START + timedelta(seconds=80))
    assert (
        assess(stats)["status"] == "invalid"
        and [2, 4] not in stats["processed_segments"]
    )


def staff_fixture(engine, school_id, role, name):
    with Session(engine) as db, db.begin():
        row = Admin(
            username=name,
            password_hash=password_hash("fixture-only-password"),
            role=role,
        )
        db.add(row)
        db.flush()
        db.add(AdminSchool(admin_id=row.id, school_id=UUID(school_id)))
        return str(row.id), issue_token(db, row, True)["access_token"]


def test_course_invitation_concurrency_and_teacher_scope(api, engine):
    _, supertoken = staff_fixture(
        engine, api.catalog["school_id"], "school_super", "super-a"
    )
    teacher_id, teacher = staff_fixture(
        engine, api.catalog["school_id"], "teacher", "teacher-a"
    )
    _, otherteacher = staff_fixture(
        engine, api.catalog["school_id"], "teacher", "teacher-b"
    )
    student = api.user()
    before = completed(api, student)
    course = api.request(
        "POST",
        "/admin/courses",
        token=supertoken,
        json={
            "school_id": api.catalog["school_id"],
            "name": "体育",
            "class_name": "一班",
            "teacher_id": teacher_id,
        },
    ).json()
    invitation = api.request(
        "POST", f"/admin/courses/{course['id']}/invitations", token=teacher
    ).json()
    payload = {"invitation_token": invitation["invitation_token"]}

    def consume(_):
        return api.request(
            "POST", "/me/course-invitations:accept", token=student, json=payload
        )

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert all(r.status_code == 200 for r in pool.map(consume, range(3)))
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(CourseStudent)) == 1
    assert (
        api.request("GET", "/admin/runs/" + before["id"], token=teacher).status_code
        == 404
    )
    run, _ = begin(api, student, start=utcnow())
    assert (
        api.request("GET", "/admin/runs/" + run["id"], token=teacher).status_code == 200
    )
    assert (
        api.request("GET", "/admin/runs/" + run["id"], token=otherteacher).status_code
        == 404
    )
    assert api.request("GET", "/admin/runs", token=otherteacher).json()["items"] == []
    assert (
        api.request(
            "POST", f"/admin/courses/{course['id']}/invitations", token=otherteacher
        ).status_code
        == 403
    )
    assert (
        api.request(
            "POST",
            "/admin/accounts",
            token=teacher,
            json={
                "school_id": api.catalog["school_id"],
                "username": "escalated",
                "password": "fixture-password",
                "role": "school",
            },
        ).status_code
        == 403
    )
    other = api.user("another-student")
    assert (
        api.request(
            "POST", "/me/course-invitations:accept", token=other, json=payload
        ).status_code
        == 409
    )
    api.request(
        "PATCH",
        "/me/profile",
        token=other,
        json={"school_id": api.catalog["other_school_id"]},
    )
    assert (
        api.request(
            "POST", "/me/course-invitations:accept", token=other, json=payload
        ).status_code
        == 403
    )


def test_populated_upgrade_preserves_points_original_decision_and_credits(api, engine):
    token = api.user()
    run = completed(api, token, True)
    with Session(engine) as db:
        count = db.scalar(select(func.count()).select_from(TrackPoint))
    migrate(engine, "bdffa9fe3d03", downgrade=True)
    migrate(engine)
    restored = api.request("GET", "/runs/" + run["id"], token=token).json()
    assert restored["decision"] == run["decision"]
    assert restored["validity"]["source"] == "legacy_statistics"
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(TrackPoint)) == count
        assert db.get(RunSession, UUID(run["id"])).original_decision == run["decision"]


def test_account_creation_is_school_scoped_and_invites_expire(api, engine):
    from app.models import CourseInvitation

    _, supertoken = staff_fixture(
        engine, api.catalog["school_id"], "school_super", "super-a"
    )
    body = {
        "school_id": api.catalog["school_id"],
        "username": "teacher-new",
        "password": "fixture-password-only",
        "role": "teacher",
    }
    assert (
        api.request("POST", "/admin/accounts", token=api.admin(), json=body).status_code
        == 403
    )
    assert (
        api.request(
            "POST",
            "/admin/accounts",
            token=supertoken,
            json={**body, "school_id": api.catalog["other_school_id"]},
        ).status_code
        == 403
    )
    teacher = api.request("POST", "/admin/accounts", token=supertoken, json=body)
    assert teacher.status_code == 201
    assert "password" not in teacher.text
    listed = api.request("GET", "/admin/accounts", token=supertoken).json()["items"]
    assert teacher.json()["id"] in [a["id"] for a in listed]
    course = api.request(
        "POST",
        "/admin/courses",
        token=supertoken,
        json={
            "school_id": api.catalog["school_id"],
            "name": "课程",
            "class_name": "班级",
            "teacher_id": teacher.json()["id"],
        },
    ).json()
    invite = api.request(
        "POST", f"/admin/courses/{course['id']}/invitations", token=supertoken
    ).json()
    with Session(engine) as db, db.begin():
        row = db.scalar(
            select(CourseInvitation).where(
                CourseInvitation.course_id == UUID(course["id"])
            )
        )
        row.expires_at = utcnow() - timedelta(seconds=1)
    assert (
        api.request(
            "POST",
            "/me/course-invitations:accept",
            token=api.user(),
            json={"invitation_token": invite["invitation_token"]},
        ).status_code
        == 409
    )


def test_free_stage_does_not_process_old_ai_jobs_and_invalid_never_calls_model(
    api, engine, monkeypatch
):
    from app import worker
    from app.models import AnalysisJob

    token = api.user()
    run = completed(api, token)
    job = api.request("POST", f"/runs/{run['id']}/analysis", token=token).json()
    monkeypatch.setattr(
        worker, "resolve", lambda *_: pytest.fail("must not call model")
    )
    api.app.state.settings.release_stage = "free_run"
    assert not worker.process_one(engine, api.app.state.settings)
    with Session(engine) as db, db.begin():
        assert db.get(AnalysisJob, UUID(job["job_id"])).state == "pending"
        db.get(RunSession, UUID(run["id"])).validity = {
            "status": "invalid",
            "reasons": ["location_gap"],
        }
    api.app.state.settings.release_stage = "legacy"
    assert worker.process_one(engine, api.app.state.settings)
    with Session(engine) as db:
        assert db.get(AnalysisJob, UUID(job["job_id"])).state == "invalid_record"
