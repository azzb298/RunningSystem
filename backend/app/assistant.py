import copy
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import select

from app.assistant_service import advice_for, resolve
from app.auth import DB, Student
from app.calculation import SHANGHAI, in_time_window
from app.catalog import missing, venue_json
from app.errors import ApiError
from app.models import (
    AnalysisJob,
    AssistantAdvice,
    CampusPlan,
    CampusPlanVersion,
    FortuneDraw,
    ModelUsage,
    RunFeedback,
    RunSession,
    UserPlan,
    UserProfile,
    UserSettings,
    Venue,
    utcnow,
)
from app.record_policy import is_effective, is_eligible
from app.runs import heat, lock_user, own_run
from app.schemas import Schema

router = APIRouter(prefix="/api/v1")


class PreRun(Schema):
    mode: Literal["free", "custom", "campus"] = "free"
    venue_id: UUID | None = None
    user_plan_id: UUID | None = None
    plan_version_id: UUID | None = None
    self_assessment: Literal["normal", "tired", "unwell"] = "normal"


class Feedback(Schema):
    feeling: Literal["easy", "moderate", "hard"]


class Preferences(Schema):
    voice_enabled: bool = True
    pace_reminders: bool = True
    voice_volume: float = Field(default=0.7, ge=0, le=1)


def profile_version(profile):
    return profile.updated_at.isoformat() if profile else None


def prerun_context(db, user, payload):
    profile = db.get(UserProfile, user.id)
    rules, version_id, target = None, None, {"distance_m": 1000, "duration_s": None}
    if payload.mode == "campus":
        version = (
            missing(db.get(CampusPlanVersion, payload.plan_version_id))
            if payload.plan_version_id
            else None
        )
        if version is None:
            raise ApiError(422, "PLAN_REQUIRED", "请先选择校园计划")
        plan = missing(db.get(CampusPlan, version.plan_id))
        if plan.school_id != user.school_id or not plan.active:
            raise ApiError(403, "PLAN_SCOPE_DENIED", "不能获取其他学校的计划建议")
        latest = db.scalar(
            select(CampusPlanVersion.id)
            .where(CampusPlanVersion.plan_id == plan.id)
            .order_by(CampusPlanVersion.version.desc())
            .limit(1)
        )
        if latest != version.id:
            raise ApiError(409, "PLAN_VERSION_STALE", "校园计划已更新，请重新选择")
        rules, version_id = version.rules, str(version.id)
        target = {
            "distance_m": rules["min_distance_m"],
            "duration_s": None,
            "min_pace_s_per_km": rules["min_pace_s_per_km"],
            "max_pace_s_per_km": rules["max_pace_s_per_km"],
        }
    elif payload.mode == "custom":
        plan = missing(
            db.scalar(
                select(UserPlan).where(
                    UserPlan.id == payload.user_plan_id,
                    UserPlan.user_id == user.id,
                    UserPlan.active.is_(True),
                )
            )
        )
        target = copy.deepcopy(plan.target)
    now = utcnow()
    candidates = []
    for venue in db.scalars(select(Venue).order_by(Venue.id).limit(200)):
        info = venue_json(db, venue)
        if info["opening_status"] != "open" or (
            venue.school_id != user.school_id and venue.external_access != "allowed"
        ):
            continue
        if rules and (
            str(venue.id) not in rules["recognized_venue_ids"]
            or not in_time_window(
                now, now, rules["time_windows"], rules["days_of_week"]
            )
        ):
            continue
        sample = heat(venue.id, db)
        candidates.append(
            {
                "id": str(venue.id),
                "headline": "按已选规则从容开始" if rules else "从可完成的目标开始",
                "body": "保持前台记录；建议可供参考，校园硬规则不会由模型修改。",
                "venue_id": str(venue.id),
                "venue_name": venue.name,
                "is_demo": venue.is_demo,
                "mode": payload.mode,
                "target": target,
                "sample_status": sample["sample_status"],
                "heat_count": sample["active_sample_count"],
                "relative_level": None,
            }
        )
    candidates.sort(key=lambda c: c["venue_id"] != str(payload.venue_id))
    recent = list(
        db.scalars(
            select(RunSession)
            .where(RunSession.user_id == user.id, RunSession.state == "completed")
            .order_by(RunSession.started_at.desc())
            .limit(5)
        )
    )
    usable = [
        r
        for r in recent
        if is_effective(r)
        and r.snapshot.get("recording_source", "foreground") == "foreground"
    ]
    if payload.mode == "free":
        distances = sorted(r.statistics["effective_distance_m"] for r in usable)
        metres = distances[len(distances) // 2] if distances else 1000
        habit = (
            profile
            and profile.goal
            and any(word in profile.goal for word in ("习惯", "新手", "入门"))
        )
        if habit or (profile and profile.experience == "beginner"):
            metres = min(metres, 1000)
        target = {
            "distance_m": round(max(100, min(5000, metres)) / 100) * 100,
            "duration_s": None,
        }
        for candidate in candidates:
            candidate["target"] = target
    facts = {
        "rules": "校园计划按已发布版本执行。"
        if rules
        else "当前目标是自定建议，可由你采用或调整。",
        "history": f"仅参考本小程序最近 {len(recent)} 次已保存记录。"
        if recent
        else "暂无已保存历史，不推断过去的训练表现。",
        "sample": "场地热度为小程序样本，缺少基线时暂无法判断总人流。",
        "personalization": (
            "自由目标参考近期无质量异常的前台记录中位距离，限制在 100 至 5000 米；"
            "入门或养成习惯目标最多建议 1000 米，仍需本人确认。"
            if usable and payload.mode == "free"
            else "历史不足时只提供保守起点；资料可跳过，目标需要本人确认。"
        ),
    }
    if payload.self_assessment != "normal":
        facts["feeling"] = (
            "你自评疲劳或不适，建议先休息或自行调整安排，不催促完成任务。"
        )
        candidates = [
            {
                "id": "rest",
                "headline": "先照顾今天的状态",
                "body": "可以休息或暂停安排，目标和校园判定不会被助手自动改写。",
                "venue_id": None,
                "mode": payload.mode,
                "target": None,
            }
        ]
    if not candidates:
        candidates = [
            {
                "id": "unavailable",
                "headline": "暂没有符合条件的场地",
                "body": "请重新选择开放且允许进入的场地；不推测未知开放条件。",
                "venue_id": None,
                "mode": payload.mode,
                "target": None,
            }
        ]
    return {
        "choices": candidates[:10],
        "facts": facts,
        "evidence": {
            "record_ids": [str(r.id) for r in recent],
            "profile_version": profile_version(profile),
            "plan_version_id": version_id,
            "missing_data": ["现场热度基线", "心率"],
            "freshness_bucket": int(now.timestamp()) // 30,
        },
    }


@router.post("/assistant/pre-run")
def pre_run(payload: PreRun, db: DB, user: Student, request: Request):
    context = prerun_context(db, user, payload)
    advice = advice_for(db, user, "pre_run", context, utcnow() + timedelta(seconds=30))
    return resolve(db, request.app.state.settings, advice)


def analysis_context(db, user, run):
    stats = run.statistics
    if run.state != "completed" or stats is None:
        raise ApiError(409, "RESULT_NOT_READY", "先完成运动记录和数据补传，再请求分析")
    if not is_effective(run):
        raise ApiError(409, "INVALID_RUN", "异常记录仅供历史查询，不参与反馈或分析")
    profile = db.get(UserProfile, user.id)
    feedback = db.scalar(select(RunFeedback).where(RunFeedback.session_id == run.id))
    history = list(
        db.scalars(
            select(RunSession)
            .where(
                RunSession.user_id == user.id,
                RunSession.state == "completed",
                RunSession.id != run.id,
                RunSession.venue_id == run.venue_id,
            )
            .order_by(RunSession.started_at.desc())
            .limit(20)
        )
    )
    comparable = [
        r
        for r in history
        if is_effective(r)
        and r.snapshot.get("recording_source", "foreground")
        == run.snapshot.get("recording_source", "foreground")
        and abs(r.statistics["effective_distance_m"] - stats["effective_distance_m"])
        <= max(1, stats["effective_distance_m"] * 0.2)
    ]
    facts = {
        "record": (
            f"本次有效距离 {stats['effective_distance_m']:.1f} 米，"
            f"运动时间 {stats['moving_s']:.1f} 秒。"
        ),
        "quality": "存在定位或轨迹质量标记，优先检查记录完整性。"
        if stats["quality_flags"]
        else "本次已按当前候选参数完成数据检查，参数仍待现场校准。",
    }
    if comparable:
        difference = round(
            stats["effective_distance_m"]
            - comparable[0].statistics["effective_distance_m"],
            1,
        )
        facts["comparison"] = (
            f"与最近一条同场地、相近距离记录相比，距离相差 {difference} 米；"
            "不推断生理能力变化。"
        )
    else:
        facts["comparison"] = "缺少同场地相近距离的可比历史，不生成变化评分。"
    if feedback:
        facts["feeling"] = (
            "体感来自你本次自评："
            + {"easy": "轻松", "moderate": "适中", "hard": "吃力"}[feedback.feeling]
        )
    choices = [
        {
            "id": "quality" if stats["quality_flags"] else "steady",
            "headline": "先检查记录完整性"
            if stats["quality_flags"]
            else "把这次记录作为下一次参考",
            "body": (
                "下次优先保持前台与稳定记录，按自己的体感调整；不根据缺失心率作诊断。"
            ),
        }
    ]
    return {
        "choices": choices,
        "facts": facts,
        "evidence": {
            "record_ids": [str(run.id)] + [str(r.id) for r in comparable[:3]],
            "profile_version": profile_version(profile),
            "feedback_version": feedback.created_at.isoformat() if feedback else None,
            "statistics_version": stats["algorithm_version"],
            "decision": run.decision,
            "missing_data": ["心率"],
        },
    }


@router.post("/runs/{run_id}/feedback")
def feedback(run_id: UUID, payload: Feedback, db: DB, user: Student, request: Request):
    lock_user(db, user)
    run = own_run(db, user, run_id)
    if run.state != "completed":
        raise ApiError(409, "RESULT_NOT_READY", "记录结束后再填写体感")
    # The legacy M2 demo explicitly exercises feedback on synthetic replay.
    legacy = request.app.state.settings.release_stage == "legacy"
    if not (is_effective(run) if legacy else is_eligible(run)):
        raise ApiError(409, "INVALID_RUN", "仅有效的正式运动记录可提交反馈")
    item = db.scalar(select(RunFeedback).where(RunFeedback.session_id == run.id))
    if item is None:
        item = RunFeedback(session_id=run.id, feeling=payload.feeling)
        db.add(item)
    elif item.feeling != payload.feeling:
        item.feeling, item.created_at = payload.feeling, utcnow()
    db.flush()
    return {"feeling": item.feeling, "updated_at": item.created_at}


@router.post("/runs/{run_id}/analysis", status_code=202)
def request_analysis(run_id: UUID, db: DB, user: Student):
    lock_user(db, user)
    run = own_run(db, user, run_id)
    context = analysis_context(db, user, run)
    advice = advice_for(db, user, "post_run", context, utcnow() + timedelta(days=365))
    job = db.scalar(
        select(AnalysisJob).where(
            AnalysisJob.session_id == run.id,
            AnalysisJob.input_hash == advice.input_hash,
        )
    )
    if job is None:
        job = AnalysisJob(
            session_id=run.id, input_hash=advice.input_hash, advice_id=advice.id
        )
        db.add(job)
        db.flush()
    return {
        "job_id": job.id,
        "state": job.state,
        "input_hash": advice.input_hash,
        "result": job.result,
    }


@router.get("/runs/{run_id}/analysis")
def get_analysis(run_id: UUID, db: DB, user: Student):
    run = own_run(db, user, run_id)
    context = analysis_context(db, user, run)
    from app.assistant_service import PROMPT_VERSION
    from app.runs import fingerprint

    digest = fingerprint(
        {"prompt_version": PROMPT_VERSION, "kind": "post_run", "context": context}
    )
    job = db.scalar(
        select(AnalysisJob).where(
            AnalysisJob.session_id == run.id, AnalysisJob.input_hash == digest
        )
    )
    return {
        "job_id": job.id if job else None,
        "state": job.state if job else "not_requested",
        "input_hash": digest,
        "result": job.result if job else None,
    }


FORTUNES = [
    "慢慢来，也是在向前",
    "把今天的一小步留给自己",
    "稳稳地跑，轻轻地笑",
    "留一点余力给明天",
]


@router.post("/fortune/draw")
def draw(db: DB, user: Student, request: Request):
    lock_user(db, user)
    day = utcnow().astimezone(SHANGHAI).date()
    item = db.scalar(
        select(FortuneDraw).where(
            FortuneDraw.user_id == user.id, FortuneDraw.business_date == day
        )
    )
    if item is None:
        item = FortuneDraw(user_id=user.id, business_date=day)
        db.add(item)
        db.flush()
    if item.state == "ready":
        return {
            "business_date": day,
            "result": item.result,
            "training_advice_separate": True,
        }
    if item.advice_id is None:
        context = {
            "choices": [
                {
                    "id": f"card{i}",
                    "headline": line,
                    "body": "每日趣味签，不决定训练参数或校园成绩。",
                }
                for i, line in enumerate(FORTUNES)
            ],
            "facts": {"fun": "签文只用于轻松鼓励，与训练建议分开展示。"},
            "evidence": {"business_date": str(day)},
        }
        advice = advice_for(
            db,
            user,
            "fortune",
            context,
            datetime.combine(
                day + timedelta(days=1), datetime.min.time(), SHANGHAI
            ).astimezone(timezone.utc),
        )
        item.advice_id = advice.id
        db.flush()
    advice = db.get(AssistantAdvice, item.advice_id)
    result = resolve(db, request.app.state.settings, advice)
    db.refresh(item)
    if result["status"] != "processing":
        item.result, item.state = result, "ready"
    return {"business_date": day, "result": result, "training_advice_separate": True}


@router.get("/fortune/today")
def today(db: DB, user: Student):
    day = utcnow().astimezone(SHANGHAI).date()
    item = db.scalar(
        select(FortuneDraw).where(
            FortuneDraw.user_id == user.id, FortuneDraw.business_date == day
        )
    )
    return {
        "business_date": day,
        "result": item.result if item else None,
        "training_advice_separate": True,
    }


@router.get("/assistant/usage")
def usage(db: DB, user: Student):
    day = utcnow().astimezone(SHANGHAI).date()
    rows = list(
        db.scalars(
            select(ModelUsage).where(
                ModelUsage.user_id == user.id, ModelUsage.business_date == day
            )
        )
    )
    return {
        "business_date": day,
        "calls": len(rows),
        "reserved_tokens": sum(r.reserved_tokens for r in rows),
        "reported_tokens": sum(r.used_tokens for r in rows),
        "includes_mock": any(r.provider == "mock" for r in rows),
    }


@router.get("/me/settings")
def settings_get(db: DB, user: Student):
    item = db.get(UserSettings, user.id)
    return item.preferences if item else Preferences().model_dump()


@router.post("/me/settings")
def settings_set(payload: Preferences, db: DB, user: Student):
    lock_user(db, user)
    item = db.get(UserSettings, user.id)
    if item is None:
        db.add(UserSettings(user_id=user.id, preferences=payload.model_dump()))
    else:
        item.preferences = payload.model_dump()
    return payload.model_dump()
