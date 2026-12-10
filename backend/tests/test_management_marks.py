"""DEV-D03: teacher/admin management marks are additive and never rewrite scores.

Real PostgreSQL regression: reversing a mark leaves the run settlement and the raw
points untouched, repeated requests are idempotent, stale versions conflict, the
legacy /reviews write entry point is gone, out-of-scope staff are rejected, and the
history table cannot be updated or deleted.
"""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ManagementMark
from tests.test_ab import staff_fixture
from tests.test_m2 import completed


def _marks(run_id):
    return f"/admin/runs/{run_id}/marks"


def _tests(run_id):
    return f"/admin/runs/{run_id}/reviews"


def _fingerprint(api, token, run_id):
    """Run JSON (with settlement extensions/snapshot) plus its raw points."""
    run = api.request("GET", f"/runs/{run_id}", token=token)
    assert run.status_code == 200, run.text
    points = api.request("GET", f"/runs/{run_id}/points?limit=100", token=token)
    assert points.status_code == 200, points.text
    body = points.json()
    raw = body["items"] if isinstance(body, dict) else body
    return run.json(), raw


def test_mark_reversal_is_idempotent_conflicts_and_never_changes_results(api, engine):
    token = api.user()
    admin = api.admin()
    run = completed(api, token)
    run_id = run["id"]
    path = _marks(run_id)
    before_run, before_points = _fingerprint(api, token, run_id)

    empty = api.request("GET", path, token=admin)
    assert empty.status_code == 200, empty.text
    empty_body = empty.json()
    assert empty_body["version"] == 0
    assert empty_body["items"] == []
    assert empty_body["current"] is None

    valid_key = str(uuid4())
    valid_payload = {
        "value": "valid",
        "reason": "轨迹人工复核通过",
        "expected_version": 0,
        "request_key": valid_key,
    }
    first = api.request("POST", path, token=admin, json=valid_payload)
    assert first.status_code == 201, first.text
    created = first.json()
    assert created["version"] == 1
    assert created["value"] == "valid"
    assert created["reason"] == valid_payload["reason"]
    assert created["author"]
    assert created["created_at"]

    replay = api.request("POST", path, token=admin, json=valid_payload)
    assert replay.status_code == 201, replay.text
    assert replay.json() == created

    conflict_key = str(uuid4())
    second_payload = {
        "value": "invalid",
        "reason": "轨迹人工复核不通过",
        "expected_version": 1,
        "request_key": conflict_key,
    }
    second = api.request("POST", path, token=admin, json=second_payload)
    assert second.status_code == 201, second.text
    reversed_mark = second.json()
    assert reversed_mark["version"] == 2
    assert reversed_mark["value"] == "invalid"
    assert reversed_mark["id"] != created["id"]

    # Same key, same payload => identical replay.
    assert (
        api.request("POST", path, token=admin, json=second_payload).json()
        == reversed_mark
    )

    # Same key with different content => 409, nothing new written.
    changed = {**second_payload, "value": "valid"}
    reused = api.request("POST", path, token=admin, json=changed)
    assert reused.status_code == 409, reused.text

    # Stale expected_version with a fresh key => 409.
    stale = api.request(
        "POST",
        path,
        token=admin,
        json={**second_payload, "request_key": str(uuid4()), "expected_version": 1},
    )
    assert stale.status_code == 409, stale.text

    current = api.request("GET", path, token=admin)
    assert current.status_code == 200, current.text
    current_body = current.json()
    assert current_body["version"] == 2
    assert current_body["current"]["value"] == "invalid"
    assert [m["version"] for m in current_body["items"]] == [2, 1]

    with Session(engine) as db:
        rows = db.execute(
            select(ManagementMark).where(ManagementMark.session_id == UUID(run_id))
        ).scalars().all()
        assert len(rows) == 2
        assert all(row.request_hash for row in rows)

    after_run, after_points = _fingerprint(api, token, run_id)
    assert after_run == before_run
    assert after_points == before_points

    legacy = api.request(
        "POST",
        _tests(run_id),
        token=admin,
        json={"review_key": str(uuid4()), "action": "accept", "reason": "旧入口"},
    )
    assert legacy.status_code == 410, legacy.text

    final_run, final_points = _fingerprint(api, token, run_id)
    assert final_run == before_run
    assert final_points == before_points


def test_concurrent_marks_with_distinct_keys_only_one_wins(api, engine):
    token = api.user()
    admin = api.admin()
    run_id = completed(api, token)["id"]
    path = _marks(run_id)

    payloads = [
        {
            "value": "valid",
            "reason": "并发标记甲",
            "expected_version": 0,
            "request_key": str(uuid4()),
        },
        {
            "value": "invalid",
            "reason": "并发标记乙",
            "expected_version": 0,
            "request_key": str(uuid4()),
        },
    ]

    def submit(payload):
        return api.request("POST", path, token=admin, json=payload)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = [r for r in pool.map(submit, payloads)]

    assert sorted(r.status_code for r in responses) == [201, 409], [
        (r.status_code, r.text) for r in responses
    ]

    with Session(engine) as db:
        count = db.execute(
            select(func.count())
            .select_from(ManagementMark)
            .where(ManagementMark.session_id == UUID(run_id))
        ).scalar_one()
        assert count == 1

    current = api.request("GET", path, token=admin)
    assert current.status_code == 200, current.text
    assert current.json()["version"] == 1


def test_marks_scope_blocks_teacher_and_other_school_admin(api, engine):
    student = api.user()
    run_id = completed(api, student)["id"]
    path = _marks(run_id)

    _, teacher = staff_fixture(
        engine, api.catalog["school_id"], "teacher", "marks-teacher"
    )
    _, foreign_admin = staff_fixture(
        engine,
        api.catalog["other_school_id"],
        "school_super",
        "marks-foreign-admin",
    )

    payload = {
        "value": "valid",
        "reason": "越权尝试",
        "expected_version": 0,
        "request_key": str(uuid4()),
    }
    for token in (teacher, foreign_admin):
        read = api.request("GET", path, token=token)
        assert read.status_code == 404, read.text
        write = api.request("POST", path, token=token, json=payload)
        assert write.status_code == 404, write.text

    admin = api.admin()
    assert api.request("GET", path, token=admin).status_code == 200
    assert api.request("GET", path, token=admin).json()["items"] == []


def test_management_marks_history_is_append_only(api, engine):
    token = api.user()
    admin = api.admin()
    run_id = completed(api, token)["id"]
    path = _marks(run_id)

    created = api.request(
        "POST",
        path,
        token=admin,
        json={
            "value": "invalid",
            "reason": "历史不可改",
            "expected_version": 0,
            "request_key": str(uuid4()),
        },
    )
    assert created.status_code == 201, created.text
    mark_id = UUID(created.json()["id"])

    def snapshot(db):
        return db.execute(
            select(
                ManagementMark.value, ManagementMark.reason, ManagementMark.version
            ).where(ManagementMark.id == mark_id)
        ).one()

    with Session(engine) as db, db.begin():
        original = snapshot(db)

    with Session(engine) as db:
        with pytest.raises(IntegrityError):
            with db.begin():
                db.execute(
                    text(
                        "UPDATE management_marks SET reason = :reason WHERE id = :id"
                    ),
                    {"reason": "被篡改", "id": mark_id},
                )

    with Session(engine) as db:
        with pytest.raises(IntegrityError):
            with db.begin():
                db.execute(
                    text("DELETE FROM management_marks WHERE id = :id"),
                    {"id": mark_id},
                )

    with Session(engine) as db, db.begin():
        assert snapshot(db) == original

    # The API view is also unchanged after the rejected mutations.
    current = api.request("GET", path, token=admin)
    assert current.status_code == 200, current.text
    body = current.json()
    assert body["version"] == 1
    assert body["items"] == [created.json()]
