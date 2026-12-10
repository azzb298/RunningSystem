import copy
import hashlib
import json
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from sqlalchemy import delete, select

from app.auth import DB, Staff, Student
from app.calculation import (
    ALGORITHM_VERSION,
    MAX_ACCURACY_M,
    MAX_SPEED_MPS,
    SHANGHAI,
    calculate,
    decide,
    event_state,
    haversine,
    inside,
)
from app.catalog import Limit, Offset, missing, page, venue_json, venue_snapshot
from app.errors import ApiError
from app.models import (
    CampusPlan,
    CampusPlanVersion,
    Idempotency,
    RunEvent,
    RunSession,
    TaskCredit,
    TrackPoint,
    User,
    UserPlan,
    UserProfile,
    Venue,
    VenuePresence,
    utcnow,
)
from app.parameters import HEAT_REFRESH_S, PRESENCE_WINDOW_S
from app.record_policy import assess, is_effective, settlement_extensions, validity_for
from app.schemas import (
    EventsBatch,
    FinishOutput,
    HeatOutput,
    PointsBatch,
    ReasonInput,
    RunFinish,
    RunOutput,
    RunStart,
)

router = APIRouter(prefix="/api/v1")
IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=8,
        max_length=100,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    ),
]
ACTIVE = ("running", "paused", "awaiting_upload")


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


def lock_user(db, user):
    return db.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def own_run(db, user, run_id):
    return missing(
        db.scalar(
            select(RunSession)
            .where(RunSession.id == run_id, RunSession.user_id == user.id)
            .with_for_update()
        )
    )


def run_json(run):
    return {
        "id": run.id,
        "client_uuid": run.client_uuid,
        "mode": run.mode,
        "state": run.state,
        "started_at": run.started_at,
        "ended_at": run.ended_at,
        "venue_id": run.venue_id,
        "plan_version_id": run.plan_version_id,
        "snapshot": run.snapshot,
        "statistics": run.statistics,
        "decision": run.decision,
        "validity": validity_for(run),
        "extensions": settlement_extensions(run),
    }


def idempotency(db, user, operation, key, payload_hash, session_id=None):
    row = db.scalar(
        select(Idempotency).where(
            Idempotency.user_id == user.id,
            Idempotency.operation == operation,
            Idempotency.key == key,
        )
    )
    if row:
        if row.payload_hash != payload_hash:
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "同一幂等键不能提交不同内容")
        return row
    if session_id:
        db.add(
            Idempotency(
                user_id=user.id,
                operation=operation,
                key=key,
                payload_hash=payload_hash,
                session_id=session_id,
            )
        )
    return None


@router.post("/runs", status_code=201, response_model=RunOutput)
def start_run(
    payload: RunStart, db: DB, user: Student, key: IdempotencyKey, request: Request
):
    user = lock_user(db, user)
    body = payload.model_dump(mode="json")
    digest = fingerprint(body)
    prior = idempotency(db, user, "begin", key, digest)
    if prior:
        return run_json(missing(db.get(RunSession, prior.session_id)))
    existing = db.scalar(
        select(RunSession).where(RunSession.client_uuid == payload.client_uuid)
    )
    if existing:
        if existing.user_id != user.id or existing.start_fingerprint != digest:
            raise ApiError(409, "CLIENT_UUID_CONFLICT", "客户端会话标识已用于其他内容")
        idempotency(db, user, "begin", key, digest, existing.id)
        return run_json(existing)
    if db.scalar(
        select(RunSession.id).where(
            RunSession.user_id == user.id, RunSession.state.in_(ACTIVE)
        )
    ):
        raise ApiError(409, "ACTIVE_RUN", "已有活动或待补传会话，请先恢复或放弃")
    if (
        request.app.state.settings.release_stage == "free_run"
        and payload.mode != "free"
    ):
        raise ApiError(409, "MODULE_NOT_ENABLED", "当前版本仅开放自由跑")
    now = utcnow()
    if not now - timedelta(days=7) <= payload.started_at <= now + timedelta(seconds=30):
        raise ApiError(422, "INVALID_START_TIME", "开始时间超出开发回放支持范围")
    snapshot = {
        "algorithm_version": ALGORITHM_VERSION,
        "rules": None,
        "target": None,
        "venue": None,
        "weight_kg": db.get(UserProfile, user.id).weight_kg,
        "recording_source": payload.recording_source,
    }
    venue = db.get(Venue, payload.venue_id) if payload.venue_id else None
    if payload.recording_source == "replay" and (
        request.app.state.settings.app_env == "production"
        or request.app.state.settings.auth_mode != "mock"
        or (venue is not None and not venue.is_demo)
    ):
        raise ApiError(403, "REPLAY_DISABLED", "模拟回放仅用于开发身份与演示场地")
    if payload.venue_id:
        missing(venue)
        if venue_json(db, venue)["opening_status"] != "open":
            raise ApiError(409, "VENUE_NOT_OPEN", "所选场地关闭或开放状态尚未确认")
        if user.school_id != venue.school_id and venue.external_access != "allowed":
            raise ApiError(
                403, "VENUE_ACCESS_UNCONFIRMED", "外校使用条件未确认或不允许进入"
            )
        snapshot["venue"] = venue_snapshot(venue)
    if payload.mode == "campus":
        if abs((now - payload.started_at).total_seconds()) > 60:
            raise ApiError(
                409, "CAMPUS_ONLINE_START_REQUIRED", "校园计划需在线创建会话"
            )
        version = missing(db.get(CampusPlanVersion, payload.plan_version_id))
        plan = missing(db.get(CampusPlan, version.plan_id))
        latest = db.scalar(
            select(CampusPlanVersion.id)
            .where(CampusPlanVersion.plan_id == plan.id)
            .order_by(CampusPlanVersion.version.desc())
            .limit(1)
        )
        if (
            user.school_id is None
            or user.school_id != plan.school_id
            or not plan.active
        ):
            raise ApiError(403, "PLAN_SCOPE_DENIED", "校园计划不属于当前学校或已停用")
        if latest != version.id:
            raise ApiError(409, "PLAN_VERSION_STALE", "请使用最新发布的计划版本开跑")
        if str(payload.venue_id) not in version.rules["recognized_venue_ids"]:
            raise ApiError(409, "VENUE_NOT_RECOGNIZED", "当前计划不认可所选场地")
        from app.campus_scope import eligible

        if not eligible(
            db,
            user,
            version,
            payload.started_at.astimezone(SHANGHAI).date(),
            at=payload.started_at,
        ):
            raise ApiError(403, "TASK_SCOPE_DENIED", "不在任务课程范围或有效日期内")
        snapshot["task_scope"] = copy.deepcopy(version.scope)
        snapshot["rules"] = copy.deepcopy(version.rules)
    elif payload.mode == "custom" and payload.user_plan_id is not None:
        plan = missing(
            db.scalar(
                select(UserPlan).where(
                    UserPlan.id == payload.user_plan_id,
                    UserPlan.user_id == user.id,
                    UserPlan.active.is_(True),
                )
            )
        )
        snapshot["target"] = (
            payload.cached_target.model_dump()
            if payload.cached_target
            else copy.deepcopy(plan.target)
        )
    from app.personal_settlement import attach

    attach(db, user, payload, snapshot)
    run = RunSession(
        user_id=user.id,
        client_uuid=payload.client_uuid,
        start_fingerprint=digest,
        school_id=user.school_id,
        venue_id=payload.venue_id,
        plan_version_id=payload.plan_version_id,
        mode=payload.mode,
        started_at=payload.started_at,
        snapshot=snapshot,
    )
    db.add(run)
    db.flush()
    idempotency(db, user, "begin", key, digest, run.id)
    return run_json(run)


@router.get("/runs/active")
def active_run(db: DB, user: Student):
    run = db.scalar(
        select(RunSession).where(
            RunSession.user_id == user.id, RunSession.state.in_(ACTIVE)
        )
    )
    return {"run": run_json(run) if run else None}


@router.post("/runs:cancel-start", response_model=RunOutput)
def cancel_start(payload: RunStart, db: DB, user: Student):
    """Create a tombstone so a delayed start retry cannot resurrect an abort."""
    lock_user(db, user)
    digest = fingerprint(payload.model_dump(mode="json"))
    run = db.scalar(
        select(RunSession).where(RunSession.client_uuid == payload.client_uuid)
    )
    if run:
        if run.user_id != user.id or run.start_fingerprint != digest:
            raise ApiError(409, "CLIENT_UUID_CONFLICT", "客户端会话标识不匹配")
        if run.state == "abandoned":
            return run_json(run)
        check_mutable(run)
        run.state, run.ended_at = "abandoned", utcnow()
    else:
        run = RunSession(
            user_id=user.id,
            school_id=user.school_id,
            client_uuid=payload.client_uuid,
            start_fingerprint=digest,
            mode=payload.mode,
            started_at=payload.started_at,
            ended_at=utcnow(),
            snapshot={
                "cancelled_before_start": True,
                "recording_source": payload.recording_source,
            },
            state="abandoned",
        )
        db.add(run)
    run.decision = {
        "status": "not_completed",
        "reasons": ["abandoned"],
        "credited": False,
    }
    # This abort may refer to an old local record; do not clear another run's
    # presence when there is no matching remote session.
    presence = db.get(VenuePresence, user.id)
    if presence and presence.session_id == run.id:
        db.delete(presence)
    db.flush()
    return run_json(run)


@router.get("/runs/{run_id}", response_model=RunOutput)
def run_detail(run_id: UUID, db: DB, user: Student):
    return run_json(own_run(db, user, run_id))


def month_bounds(month):
    try:
        start = datetime.strptime(month, "%Y-%m").replace(tzinfo=SHANGHAI)
        end = (
            start.replace(year=start.year + 1, month=1)
            if start.month == 12
            else start.replace(month=start.month + 1)
        )
    except ValueError:
        raise ApiError(
            422, "INVALID_MONTH", "月份格式为 YYYY-MM，年份范围 0001 至 9998"
        ) from None
    return start, end


@router.get("/me/runs")
def history(
    db: DB,
    user: Student,
    limit: Limit = 50,
    offset: Offset = 0,
    month: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$")] = None,
):
    query = select(RunSession).where(RunSession.user_id == user.id)
    if month:
        start, end = month_bounds(month)
        query = query.where(RunSession.started_at >= start, RunSession.started_at < end)
    result = page(
        db,
        query.order_by(RunSession.started_at.desc(), RunSession.id),
        run_json,
        limit,
        offset,
    )
    if month:
        rows = list(db.scalars(query))
        valid = [
            r
            for r in rows
            if is_effective(r) and r.snapshot.get("recording_source") != "replay"
        ]
        result.update(
            month=month,
            timezone="Asia/Shanghai",
            date_basis="started_at",
            summary={
                "valid_count": len(valid),
                "invalid_count": sum(
                    validity_for(r)["status"] == "invalid" for r in rows
                ),
                "replay_count": sum(
                    r.snapshot.get("recording_source") == "replay" for r in rows
                ),
                "distance_m": round(
                    sum(r.statistics["effective_distance_m"] for r in valid), 3
                ),
                "moving_s": round(sum(r.statistics["moving_s"] for r in valid), 3),
            },
        )
    return result


def point_json(p):
    return {
        "seq": p.seq,
        "collected_at": p.collected_at,
        "latitude": p.latitude,
        "longitude": p.longitude,
        "accuracy": p.accuracy,
        "speed_mps": p.speed_mps,
    }


def event_json(e):
    return {
        "seq": e.seq,
        "event_id": str(e.event_id),
        "occurred_at": e.occurred_at,
        "kind": e.kind,
    }


def load_points(db, run):
    return list(
        db.scalars(
            select(TrackPoint)
            .where(TrackPoint.session_id == run.id)
            .order_by(TrackPoint.seq)
        )
    )


def load_events(db, run):
    return list(
        db.scalars(
            select(RunEvent).where(RunEvent.session_id == run.id).order_by(RunEvent.seq)
        )
    )


def check_mutable(run):
    if run.state not in ACTIVE:
        raise ApiError(409, "RUN_TERMINAL", "终态会话禁止追加数据")


def check_sample_time(run, when):
    upper = min(utcnow() + timedelta(seconds=30), run.started_at + timedelta(hours=6))
    if run.finish_request:
        from app.calculation import instant

        upper = min(upper, instant(run.finish_request["ended_at"]))
    if not run.started_at <= when <= upper:
        raise ApiError(422, "SAMPLE_TIME_OUT_OF_BOUNDS", "采样时间不在本会话允许范围内")


def clear_presence(db, user_id):
    db.execute(delete(VenuePresence).where(VenuePresence.user_id == user_id))


def update_presence(db, run):
    points = list(
        db.scalars(
            select(TrackPoint)
            .where(TrackPoint.session_id == run.id)
            .order_by(TrackPoint.seq.desc())
            .limit(2)
        )
    )
    events = load_events(db, run)
    paused, hidden = event_state([event_json(e) for e in events], run.started_at)
    has_event_holes = [e.seq for e in events] != list(range(1, len(events) + 1))
    eligible = (
        run.state == "running"
        and not paused
        and not hidden
        and not has_event_holes
        and run.venue_id is not None
        and bool(points)
    )
    if eligible:
        latest = points[0]
        age = (utcnow() - latest.collected_at).total_seconds()
        venue = missing(db.get(Venue, run.venue_id))
        eligible = (
            -5 <= age <= PRESENCE_WINDOW_S
            and latest.accuracy <= MAX_ACCURACY_M
            and inside(point_json(latest), venue.boundary)
        )
        resumed_at = max(
            (e.occurred_at for e in events if e.kind in ("resume", "show")),
            default=None,
        )
        if resumed_at is not None and latest.collected_at < resumed_at:
            eligible = False
        if eligible and len(points) > 1:
            older = points[1]
            dt = (latest.collected_at - older.collected_at).total_seconds()
            eligible = (
                0 < dt <= 15
                and haversine(point_json(older), point_json(latest)) / dt
                <= MAX_SPEED_MPS
            )
    if not eligible:
        clear_presence(db, run.user_id)
        return
    presence = db.get(VenuePresence, run.user_id)
    if presence is None:
        presence = VenuePresence(
            user_id=run.user_id,
            session_id=run.id,
            venue_id=run.venue_id,
            seq=latest.seq,
            seen_at=latest.collected_at,
        )
        db.add(presence)
    else:
        presence.session_id, presence.venue_id = run.id, run.venue_id
        presence.seq, presence.seen_at = latest.seq, latest.collected_at


def missing_sequences(sequences, maximum):
    ranges, cursor = [], 1
    for seq in sorted(sequences):
        if seq > cursor:
            ranges.append([cursor, seq - 1])
        cursor = seq + 1
    if cursor <= maximum:
        ranges.append([cursor, maximum])
    return {
        "ranges": ranges[:100],
        "missing_count": sum(b - a + 1 for a, b in ranges),
        "truncated": len(ranges) > 100,
    }


@router.post("/runs/{run_id}/points:batch")
def upload_points(run_id: UUID, payload: PointsBatch, db: DB, user: Student):
    lock_user(db, user)
    run = own_run(db, user, run_id)
    check_mutable(run)
    for point in payload.points:
        check_sample_time(run, point.collected_at)
        if run.finish_request and point.seq > run.finish_request["last_point_seq"]:
            raise ApiError(409, "SEQ_AFTER_FINISH", "点序号超过结束时声明的尾序号")
        digest = fingerprint(point.model_dump(mode="json"))
        prior = db.scalar(
            select(TrackPoint).where(
                TrackPoint.session_id == run.id, TrackPoint.seq == point.seq
            )
        )
        if prior:
            if prior.payload_hash != digest:
                raise ApiError(409, "SEQ_CONFLICT", "相同点序号内容不同")
        else:
            db.add(
                TrackPoint(session_id=run.id, payload_hash=digest, **point.model_dump())
            )
            db.flush()
    update_presence(db, run)
    return {
        "accepted_seqs": sorted({p.seq for p in payload.points}),
        "state": run.state,
    }


@router.post("/runs/{run_id}/events:batch")
def upload_events(run_id: UUID, payload: EventsBatch, db: DB, user: Student):
    lock_user(db, user)
    run = own_run(db, user, run_id)
    check_mutable(run)
    for event in payload.events:
        check_sample_time(run, event.occurred_at)
        if event.seq > 1000 or (
            run.finish_request and event.seq > run.finish_request["last_event_seq"]
        ):
            raise ApiError(409, "SEQ_AFTER_FINISH", "事件序号超过允许范围")
        digest = fingerprint(event.model_dump(mode="json"))
        prior = db.scalar(
            select(RunEvent).where(
                RunEvent.session_id == run.id, RunEvent.seq == event.seq
            )
        )
        if prior:
            if prior.payload_hash != digest:
                raise ApiError(409, "SEQ_CONFLICT", "相同事件序号内容不同")
        else:
            db.add(
                RunEvent(session_id=run.id, payload_hash=digest, **event.model_dump())
            )
            db.flush()
    try:
        paused, _ = event_state(
            [event_json(e) for e in load_events(db, run)], run.started_at
        )
    except ValueError as error:
        raise ApiError(409, "INVALID_TRANSITION", str(error)) from None
    if run.state != "awaiting_upload":
        run.state = "paused" if paused else "running"
    update_presence(db, run)
    return {
        "accepted_seqs": sorted({e.seq for e in payload.events}),
        "state": run.state,
    }


@router.post("/runs/{run_id}/finish", response_model=FinishOutput)
def finish_run(
    run_id: UUID,
    payload: RunFinish,
    db: DB,
    user: Student,
    key: IdempotencyKey,
    request: Request,
):
    lock_user(db, user)
    run = own_run(db, user, run_id)
    body = payload.model_dump(mode="json")
    digest = fingerprint(body)
    idempotency(db, user, f"finish:{run.id}", key, digest)
    if run.finish_request and run.finish_request != body:
        raise ApiError(409, "FINISH_CONFLICT", "结束声明不可更改，请补齐原声明的数据")
    if run.state == "completed":
        return {
            "run": run_json(run),
            "missing_points": missing_sequences([], 0),
            "missing_events": missing_sequences([], 0),
        }
    check_mutable(run)
    if (
        not run.started_at
        <= payload.ended_at
        <= min(utcnow() + timedelta(seconds=30), run.started_at + timedelta(hours=6))
    ):
        raise ApiError(422, "INVALID_END_TIME", "结束时间不在允许范围内")
    if payload.last_event_seq > 1000:
        raise ApiError(422, "EVENT_LIMIT", "单会话最多 1000 个事件")
    points, events = load_points(db, run), load_events(db, run)
    if any(
        p.seq > payload.last_point_seq or p.collected_at > payload.ended_at
        for p in points
    ) or any(
        e.seq > payload.last_event_seq or e.occurred_at > payload.ended_at
        for e in events
    ):
        raise ApiError(409, "FINISH_BEFORE_DATA", "结束声明早于已收到的数据")
    run.finish_request = body
    idempotency(db, user, f"finish:{run.id}", key, digest, run.id)
    missing_points = missing_sequences([p.seq for p in points], payload.last_point_seq)
    missing_events = missing_sequences([e.seq for e in events], payload.last_event_seq)
    clear_presence(db, user.id)
    if missing_points["missing_count"] or missing_events["missing_count"]:
        run.state = "awaiting_upload"
        return {
            "run": run_json(run),
            "missing_points": missing_points,
            "missing_events": missing_events,
        }
    event_data, point_data = (
        [event_json(e) for e in events],
        [point_json(p) for p in points],
    )
    venue = run.snapshot.get("venue")
    try:
        stats = calculate(
            point_data,
            event_data,
            run.started_at,
            payload.ended_at,
            venue.get("lap_config") if venue else None,
            run.snapshot.get("weight_kg"),
        )
    except ValueError as error:
        raise ApiError(409, "INVALID_TRANSITION", str(error)) from None
    run.statistics, run.ended_at, run.state = stats, payload.ended_at, "completed"
    run.validity = assess(stats)
    for point in points:
        point.quality = stats["point_quality"].get(str(point.seq), [])
    if run.mode == "campus":
        rules = run.snapshot["rules"]
        decision = decide(
            rules,
            stats,
            run.started_at,
            payload.ended_at,
            run.venue_id,
            point_data,
            venue["boundary"] if venue else None,
        )
        version = db.get(CampusPlanVersion, run.plan_version_id)
        day = run.started_at.astimezone(SHANGHAI).date()
        credits_today = list(
            db.scalars(
                select(TaskCredit).where(
                    TaskCredit.user_id == user.id,
                    TaskCredit.plan_id == version.plan_id,
                    TaskCredit.business_date == day,
                    TaskCredit.active.is_(True),
                )
            )
        )
        if (
            decision["status"] == "completed"
            and len(credits_today) >= rules["daily_limit"]
        ):
            decision["status"] = "not_completed"
            decision["reasons"].append("daily_limit_reached")
        if not is_effective(run) or run.snapshot.get("recording_source") == "replay":
            decision["status"] = "not_completed"
            decision["reasons"].append("system_invalid_or_replay")
        if decision["status"] == "completed":
            db.add(
                TaskCredit(
                    session_id=run.id,
                    user_id=user.id,
                    plan_id=version.plan_id,
                    business_date=day,
                    distance_m=decision["distance_m"],
                )
            )
            decision["credited"] = True
        run.decision = decision
        run.original_decision = copy.deepcopy(decision)
    from app.personal_settlement import settle

    settle(db, user, run)
    from app.pets import settle_reward

    settle_reward(db, user, run, request.app.state.settings)
    return {
        "run": run_json(run),
        "missing_points": missing_points,
        "missing_events": missing_events,
    }


@router.post("/runs/{run_id}/abandon", response_model=RunOutput)
def abandon(run_id: UUID, payload: ReasonInput, db: DB, user: Student):
    lock_user(db, user)
    run = own_run(db, user, run_id)
    if run.state == "abandoned":
        return run_json(run)
    check_mutable(run)
    run.state, run.ended_at = "abandoned", utcnow()
    run.decision = {
        "status": "not_completed",
        "reasons": ["abandoned"],
        "credited": False,
    }
    clear_presence(db, user.id)
    return run_json(run)


@router.get("/runs/{run_id}/points")
def get_points(
    run_id: UUID, db: DB, user: Student, limit: Limit = 100, offset: Offset = 0
):
    run = own_run(db, user, run_id)
    return page(
        db,
        select(TrackPoint)
        .where(TrackPoint.session_id == run.id)
        .order_by(TrackPoint.seq),
        lambda p: {**point_json(p), "quality": p.quality},
        limit,
        offset,
    )


@router.get("/admin/runs/{run_id}")
def admin_run(run_id: UUID, db: DB, admin: Staff):
    from app.organization import scoped_runs

    run = missing(db.scalar(scoped_runs(db, admin).where(RunSession.id == run_id)))
    return run_json(run)


@router.get("/venues/{venue_id}/heat", response_model=HeatOutput)
def heat(venue_id: UUID, db: DB):
    venue = missing(db.get(Venue, venue_id))
    now = utcnow()
    rows = list(
        db.scalars(
            select(VenuePresence)
            .join(RunSession, RunSession.id == VenuePresence.session_id)
            .where(VenuePresence.venue_id == venue_id, RunSession.state == "running")
        )
    )
    fresh = [
        p for p in rows if -5 <= (now - p.seen_at).total_seconds() <= PRESENCE_WINDOW_S
    ]
    return {
        "venue_id": venue_id,
        "is_demo": venue.is_demo,
        "active_sample_count": len(fresh),
        "as_of": now,
        "newest_sample_at": max((p.seen_at for p in rows), default=None),
        "freshness": "fresh" if fresh else "stale" if rows else "unknown",
        "sample_status": "insufficient"
        if fresh
        else "expired"
        if rows
        else "no_samples",
        "relative_level": None,
        "baseline_version": None,
        "window_seconds": PRESENCE_WINDOW_S,
        "suggested_refresh_seconds": HEAT_REFRESH_S,
        "algorithm_version": ALGORITHM_VERSION,
        "calibrated": False,
        "notice": (
            "仅本小程序近期活跃样本；样本不足，暂无法判断场地人流，0 样本不代表无人。"
        ),
    }
