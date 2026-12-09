"""Personal goal association and settlement; callers hold the user's lock."""

import copy
from datetime import datetime, time, timedelta
from uuid import UUID

from sqlalchemy import select

from app.calculation import SHANGHAI
from app.catalog import missing
from app.errors import ApiError
from app.models import (
    PersonalPlan,
    PersonalPlanItem,
    PersonalPlanVersion,
    PlanExecution,
    RunSession,
    utcnow,
)
from app.personal_targets import target_result
from app.record_policy import is_effective


def attach(db, user, payload, snapshot):
    if payload.personal_plan_item_id is None:
        return
    if abs((utcnow() - payload.started_at).total_seconds()) > 60:
        raise ApiError(
            409, "PERSONAL_ONLINE_START_REQUIRED", "关联日程需在线确认后开跑"
        )
    item = missing(db.get(PersonalPlanItem, payload.personal_plan_item_id))
    plan = missing(
        db.scalar(
            select(PersonalPlan)
            .where(PersonalPlan.id == item.plan_id, PersonalPlan.user_id == user.id)
            .with_for_update()
        )
    )
    version = db.get(PersonalPlanVersion, item.version_id)
    if (
        plan.status != "active"
        or plan.content_version != version.version
        or plan.schedule_version != payload.personal_schedule_version
    ):
        raise ApiError(409, "PLAN_VERSION_CONFLICT", "个人日程已变化，请刷新后开跑")
    day = payload.started_at.astimezone(SHANGHAI).date()
    if (
        item.kind != "train"
        or item.current_date != day
        or item.completed_run_id is not None
    ):
        raise ApiError(409, "PLAN_ITEM_UNAVAILABLE", "只能关联当天尚未完成的训练项")
    snapshot["personal_plan"] = {
        "plan_id": str(plan.id),
        "item_id": str(item.id),
        "content_version": version.version,
        "schedule_version": plan.schedule_version,
        "date": str(day),
        "target": copy.deepcopy(item.target),
    }
    if payload.mode == "custom":
        snapshot["target"] = copy.deepcopy(item.target)


def settle(db, user, run):
    linked = run.snapshot.get("personal_plan")
    if not linked:
        return
    if run.personal_result is not None:
        return
    plan = db.scalar(
        select(PersonalPlan)
        .where(
            PersonalPlan.id == UUID(linked["plan_id"]), PersonalPlan.user_id == user.id
        )
        .with_for_update()
    )
    item = db.get(PersonalPlanItem, UUID(linked["item_id"]))
    eligible = is_effective(run) and run.snapshot.get("recording_source") != "replay"
    result = {
        "status": "excluded",
        "plan_id": linked["plan_id"],
        "item_id": linked["item_id"],
        "reasons": ["invalid_or_replay"],
        "current_version": plan.content_version == linked["content_version"],
    }
    if eligible:
        judged = target_result(linked["target"], run.statistics)
        if item.completed_run_id is not None and item.completed_run_id != run.id:
            judged = {"completed": False, "reasons": ["item_already_completed"]}
        result.update(
            status="completed" if judged["completed"] else "not_completed",
            reasons=judged["reasons"],
        )
        if judged["completed"]:
            item.completed_run_id = run.id
    run.personal_result = result
    db.add(PlanExecution(plan_item_id=item.id, run_id=run.id, result=result))


def day_runs(db, user_id, day):
    start = datetime.combine(day, time.min, SHANGHAI)
    return list(
        db.scalars(
            select(RunSession).where(
                RunSession.user_id == user_id,
                RunSession.started_at >= start,
                RunSession.started_at < start + timedelta(days=1),
            )
        )
    )
