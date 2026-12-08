from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import auth, runs
from app.models import (
    FortuneDraw,
    RunSession,
    TaskCredit,
    TrackPoint,
    User,
    Venue,
    VenuePresence,
    utcnow,
)
from tests.conftest import migrate
from tests.test_calculation import square_points


def begin(api, token, mode="free", start=None, **extra):
    data = {
        "client_uuid": str(uuid4()),
        "mode": mode,
        "started_at": (start or utcnow() - timedelta(seconds=40)).isoformat(),
        **extra,
    }
    response = api.request(
        "POST", "/runs", token=token, key="begin:" + data["client_uuid"], json=data
    )
    assert response.status_code == 201, response.text
    return response.json(), data


def points_body(start):
    points, _ = square_points(start)
    return [{**p, "collected_at": p["collected_at"].isoformat()} for p in points]


def upload(api, token, run, data):
    response = api.request(
        "POST", f"/runs/{run['id']}/points:batch", token=token, json={"points": data}
    )
    assert response.status_code == 200, response.text
    return response


def finish(api, token, run, end, last=5, event_last=0, key="finish:original"):
    return api.request(
        "POST",
        f"/runs/{run['id']}/finish",
        token=token,
        key=key,
        json={
            "ended_at": end.isoformat(),
            "last_point_seq": last,
            "last_event_seq": event_last,
        },
    )


def test_optional_profile_plan_ownership_and_validation(api):
    a, b = api.user(), api.user("runner_b")
    profile = api.request("GET", "/me/profile", token=a).json()
    assert profile["weight_kg"] is None and profile["height_cm"] is None
    assert (
        api.request("PATCH", "/me/profile", token=a, json={"weight_kg": 0}).status_code
        == 422
    )
    assert (
        api.request(
            "PATCH", "/me/profile", token=a, json={"weight_kg": None}
        ).status_code
        == 200
    )
    plan = api.request(
        "POST",
        "/me/plans",
        token=a,
        json={"name": "自定", "target": {"distance_m": 1000}},
    )
    assert plan.status_code == 201
    assert (
        api.request(
            "PUT",
            "/me/plans/" + plan.json()["id"],
            token=b,
            json={"name": "越权", "target": {"duration_s": 600}},
        ).status_code
        == 404
    )
    assert (
        api.request(
            "POST", "/me/plans", token=a, json={"name": "空", "target": {}}
        ).status_code
        == 422
    )


def test_token_revocation_and_admin_school_scope(api):
    token, admin = api.user(), api.admin()
    assert api.request("GET", "/me/profile").status_code == 401
    assert (
        api.request(
            "POST",
            "/admin/campus-plans",
            token=token,
            json={"school_id": api.catalog["school_id"], "name": "越权"},
        ).status_code
        == 403
    )
    assert (
        api.request(
            "POST",
            "/admin/campus-plans",
            token=admin,
            json={"school_id": api.catalog["other_school_id"], "name": "跨校"},
        ).status_code
        == 403
    )
    assert api.request("POST", "/auth/logout", token=token).status_code == 204
    assert api.request("GET", "/me/profile", token=token).status_code == 401


def test_begin_concurrency_idempotency_and_payload_conflict(api, engine):
    token = api.user()
    data = {
        "client_uuid": str(uuid4()),
        "mode": "free",
        "started_at": utcnow().isoformat(),
    }

    def create(_):
        return api.request(
            "POST", "/runs", token=token, key="same-begin-key", json=data
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(create, range(4)))
    assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
    changed = {**data, "client_uuid": str(uuid4())}
    assert (
        api.request(
            "POST", "/runs", token=token, key="same-begin-key", json=changed
        ).status_code
        == 409
    )
    assert (
        api.request(
            "POST", "/runs", token=token, key="another-key", json=changed
        ).status_code
        == 409
    )
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(RunSession)) == 1


def test_missing_tail_out_of_order_duplicates_and_terminal_rejection(api, engine):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    points = points_body(start)
    upload(api, token, run, [points[2], points[0], points[1], points[0]])
    pending = finish(api, token, run, start + timedelta(seconds=40))
    assert pending.status_code == 200, pending.text
    assert pending.json()["run"]["state"] == "awaiting_upload"
    assert pending.json()["missing_points"]["ranges"] == [[4, 5]]
    assert pending.json()["run"]["statistics"] is None
    upload(api, token, run, [points[4], points[3]])
    result = finish(api, token, run, start + timedelta(seconds=40))
    assert result.json()["run"]["statistics"]["effective_distance_m"] == pytest.approx(
        200, abs=0.1
    )
    assert result.json()["run"]["state"] == "completed"
    assert (
        finish(api, token, run, start + timedelta(seconds=40)).json() == result.json()
    )
    assert (
        api.request(
            "POST",
            f"/runs/{run['id']}/points:batch",
            token=token,
            json={"points": [points[0]]},
        ).status_code
        == 409
    )
    assert finish(api, token, run, start + timedelta(seconds=39)).status_code == 409
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(TrackPoint)) == 5


def test_duplicate_sequence_conflict_rolls_back_whole_batch(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    points = points_body(start)
    upload(api, token, run, points[:1])
    different = {**points[0], "accuracy": 10}
    response = api.request(
        "POST",
        f"/runs/{run['id']}/points:batch",
        token=token,
        json={"points": [points[1], different]},
    )
    assert response.status_code == 409
    assert (
        len(
            api.request("GET", f"/runs/{run['id']}/points", token=token).json()["items"]
        )
        == 1
    )


def test_invalid_transitions_are_rejected_and_events_can_arrive_out_of_order(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)

    def event(seq, offset, kind):
        return {
            "seq": seq,
            "event_id": str(uuid4()),
            "kind": kind,
            "occurred_at": (start + timedelta(seconds=offset)).isoformat(),
        }

    path = f"/runs/{run['id']}/events:batch"
    assert (
        api.request(
            "POST", path, token=token, json={"events": [event(1, 10, "resume")]}
        ).status_code
        == 409
    )
    resume = event(2, 30, "resume")
    assert (
        api.request("POST", path, token=token, json={"events": [resume]}).status_code
        == 200
    )
    pause = event(1, 10, "pause")
    assert (
        api.request("POST", path, token=token, json={"events": [pause]}).json()["state"]
        == "running"
    )
    assert (
        api.request("POST", path, token=token, json={"events": [resume]}).status_code
        == 200
    )


def test_other_user_and_other_school_admin_cannot_access_run(api, engine):
    a, b, admin = api.user(), api.user("runner_b"), api.admin()
    run, _ = begin(api, a)
    assert api.request("GET", "/runs/" + run["id"], token=b).status_code == 404
    with Session(engine) as db, db.begin():
        db.get(RunSession, UUID(run["id"])).school_id = UUID(
            api.catalog["other_school_id"]
        )
    assert (
        api.request("GET", "/admin/runs/" + run["id"], token=admin).status_code == 404
    )


def test_rule_snapshot_is_immutable_and_concurrent_finish_credits_once(api, engine):
    token, admin = api.user(), api.admin()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(
        api,
        token,
        mode="campus",
        start=start,
        venue_id=api.catalog["venue_id"],
        plan_version_id=api.catalog["plan_version_id"],
    )
    old_rules = run["snapshot"]["rules"]
    publish = api.request(
        "POST",
        f"/admin/campus-plans/{api.catalog['plan_id']}/versions",
        token=admin,
        json={**old_rules, "min_distance_m": 1000},
    )
    assert publish.status_code == 201, publish.text
    upload(api, token, run, points_body(start))
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(
                lambda _: finish(api, token, run, start + timedelta(seconds=40)),
                range(3),
            )
        )
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert all(r.json()["run"]["decision"]["credited"] for r in results)
    assert all(
        r.json()["run"]["snapshot"]["rules"]["min_distance_m"] == 100 for r in results
    )
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(TaskCredit)) == 1
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE campus_plan_versions SET version=99 WHERE id=:id"),
                {"id": api.catalog["plan_version_id"]},
            )
    progress = api.request("GET", "/me/task-progress", token=token).json()
    assert progress["items"][0]["credited_runs"] == 1


def test_daily_limit_is_serialized_across_same_day_runs(api, monkeypatch):
    token = api.user()
    base = utcnow()
    clock = {"now": base}
    monkeypatch.setattr(runs, "utcnow", lambda: clock["now"])
    for index in range(2):
        start = base + timedelta(seconds=index * 80)
        clock["now"] = start
        run, _ = begin(
            api,
            token,
            mode="campus",
            start=start,
            venue_id=api.catalog["venue_id"],
            plan_version_id=api.catalog["plan_version_id"],
        )
        clock["now"] = start + timedelta(seconds=40)
        upload(api, token, run, points_body(start))
        result = finish(api, token, run, clock["now"]).json()["run"]["decision"]
        assert result["credited"] is (index == 0)
        if index:
            assert "daily_limit_reached" in result["reasons"]


def test_heat_requires_actual_recent_location_and_old_upload_does_not_revive(
    api, monkeypatch
):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start, venue_id=api.catalog["venue_id"])
    path = f"/venues/{api.catalog['venue_id']}/heat"
    assert api.request("GET", path).json()["active_sample_count"] == 0
    points = points_body(start)
    upload(api, token, run, points[:1])
    assert api.request("GET", path).json()["active_sample_count"] == 1
    later = utcnow() + timedelta(seconds=200)
    monkeypatch.setattr(runs, "utcnow", lambda: later)
    stale = api.request("GET", path).json()
    assert stale["active_sample_count"] == 0 and stale["sample_status"] == "expired"
    upload(api, token, run, points)
    assert api.request("GET", path).json()["active_sample_count"] == 0
    finish(api, token, run, start + timedelta(seconds=40))
    assert api.request("GET", path).json()["relative_level"] is None


def test_pause_end_and_leaving_venue_remove_presence(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start, venue_id=api.catalog["venue_id"])
    points = points_body(start)
    upload(api, token, run, points[:1])
    path = f"/venues/{api.catalog['venue_id']}/heat"
    event = {
        "seq": 1,
        "event_id": str(uuid4()),
        "kind": "pause",
        "occurred_at": (start + timedelta(seconds=5)).isoformat(),
    }
    assert (
        api.request(
            "POST",
            f"/runs/{run['id']}/events:batch",
            token=token,
            json={"events": [event]},
        ).json()["state"]
        == "paused"
    )
    assert api.request("GET", path).json()["active_sample_count"] == 0


def test_database_uniqueness_constraints_and_upgrade_preserves_rows(api, engine):
    token = api.user()
    with Session(engine) as db, db.begin():
        user = db.scalar(select(User))
        user_id = user.id
        day = utcnow().date()
        db.add(FortuneDraw(user_id=user_id, business_date=day))
    with Session(engine) as db:
        db.add(FortuneDraw(user_id=user_id, business_date=day))
        with pytest.raises(IntegrityError):
            db.flush()
    # Upgrade existing v1 data to v2; this downgrade only removes the v2 trigger.
    migrate(engine, "c578a565dd96", downgrade=True)
    migrate(engine)
    assert api.request("GET", "/me/profile", token=token).status_code == 200


def test_venue_closed_unknown_and_unselected_do_not_create_heat(api, engine):
    token = api.user()
    with Session(engine) as db, db.begin():
        db.get(Venue, UUID(api.catalog["venue_id"])).opening_status = "unknown"
    response = api.request(
        "POST",
        "/runs",
        token=token,
        key="unknown-venue-key",
        json={
            "client_uuid": str(uuid4()),
            "mode": "free",
            "started_at": utcnow().isoformat(),
            "venue_id": api.catalog["venue_id"],
        },
    )
    assert response.status_code == 409
    run, _ = begin(api, token)
    upload(api, token, run, points_body(utcnow() - timedelta(seconds=40))[1:])
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(VenuePresence)) == 0


def test_heat_resume_needs_a_new_point_and_outside_point_removes_sample(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start, venue_id=api.catalog["venue_id"])
    points = points_body(start)
    upload(api, token, run, points[:1])
    path = f"/venues/{api.catalog['venue_id']}/heat"
    event_path = f"/runs/{run['id']}/events:batch"
    events = [
        {
            "seq": i,
            "event_id": str(uuid4()),
            "kind": kind,
            "occurred_at": (start + timedelta(seconds=offset)).isoformat(),
        }
        for i, offset, kind in [(1, 2, "pause"), (2, 5, "resume")]
    ]
    assert (
        api.request(
            "POST", event_path, token=token, json={"events": events}
        ).status_code
        == 200
    )
    assert api.request("GET", path).json()["active_sample_count"] == 0
    upload(api, token, run, points[1:2])
    assert api.request("GET", path).json()["active_sample_count"] == 1
    upload(api, token, run, [{**points[2], "latitude": 31}])
    assert api.request("GET", path).json()["active_sample_count"] == 0


def test_forged_summary_naive_time_and_oversized_batches_are_rejected(api):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    response = api.request(
        "POST",
        f"/runs/{run['id']}/finish",
        token=token,
        key="forged-summary",
        json={
            "ended_at": utcnow().isoformat(),
            "last_point_seq": 0,
            "last_event_seq": 0,
            "distance_m": 10000,
            "credited": True,
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert (
        response.headers.get("X-Request-ID") == response.json()["error"]["request_id"]
    )
    point = points_body(start)[0]
    assert (
        api.request(
            "POST",
            f"/runs/{run['id']}/points:batch",
            token=token,
            json={"points": [point] * 501},
        ).status_code
        == 422
    )
    assert (
        api.request(
            "POST",
            "/runs",
            token=token,
            key="naive-time-key",
            json={
                "client_uuid": str(uuid4()),
                "mode": "free",
                "started_at": "2026-11-26T02:00:00",
            },
        ).status_code
        == 422
    )


def test_mock_endpoint_rejected_at_runtime_and_wechat_adapter_is_distinct(
    api, monkeypatch
):
    api.app.state.settings.auth_mode = "wechat"
    assert (
        api.request(
            "POST", "/auth/mock", json={"mock_subject": "forbidden"}
        ).status_code
        == 403
    )
    response = api.request("POST", "/auth/wechat", json={"code": "test-code"})
    assert response.status_code == 503
    monkeypatch.setattr(
        auth, "exchange_wechat_code", lambda *_: "wechat:fixture-subject-hash"
    )
    response = api.request("POST", "/auth/wechat", json={"code": "test-code"})
    assert response.status_code == 200 and response.json()["mock"] is False


def test_unknown_token_and_school_selection_cannot_grant_privileges(api):
    assert api.request("GET", "/me/profile", token="invented-token").status_code == 401
    token = api.user()
    run, _ = begin(api, token)
    assert (
        api.request(
            "PATCH",
            "/me/profile",
            token=token,
            json={"school_id": api.catalog["other_school_id"]},
        ).status_code
        == 409
    )
    assert (
        api.request("GET", "/admin/runs/" + run["id"], token=token).status_code == 403
    )


def test_database_partial_index_and_point_unique_constraint(api, engine):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    upload(api, token, run, points_body(start)[:1])
    with Session(engine) as db:
        original = db.get(RunSession, UUID(run["id"]))
        db.add(
            RunSession(
                user_id=original.user_id,
                client_uuid=uuid4(),
                start_fingerprint="x" * 64,
                mode="free",
                snapshot={},
                state="paused",
                started_at=start,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
    with Session(engine) as db:
        db.add(
            TrackPoint(
                session_id=UUID(run["id"]),
                seq=1,
                collected_at=start,
                latitude=30,
                longitude=120,
                accuracy=3,
                payload_hash="x" * 64,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()


def test_database_single_credit_constraint(api, engine):
    token = api.user()
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(
        api,
        token,
        mode="campus",
        start=start,
        venue_id=api.catalog["venue_id"],
        plan_version_id=api.catalog["plan_version_id"],
    )
    upload(api, token, run, points_body(start))
    assert finish(api, token, run, start + timedelta(seconds=40)).json()["run"][
        "decision"
    ]["credited"]
    with Session(engine) as db:
        credit = db.scalar(select(TaskCredit))
        db.add(
            TaskCredit(
                session_id=credit.session_id,
                user_id=credit.user_id,
                plan_id=credit.plan_id,
                business_date=credit.business_date,
                distance_m=credit.distance_m,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
