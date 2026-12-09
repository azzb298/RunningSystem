"""Day-ordered idempotent schedule shifts. User -> plan is the shared lock order."""

from datetime import timedelta

from sqlalchemy import select

from app.calculation import SHANGHAI
from app.models import PersonalPlan, PlanShiftEvent, User, utcnow
from app.personal_plans import current_items
from app.personal_settlement import day_runs
from app.record_policy import is_effective


def process_plan(db, plan_id, now=None, max_days=366):
    now = now or utcnow()
    info = db.get(PersonalPlan, plan_id)
    if info is None:
        return {"processed": 0}
    db.scalar(select(User).where(User.id == info.user_id).with_for_update())
    plan = db.scalar(
        select(PersonalPlan)
        .where(PersonalPlan.id == plan_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if plan.status != "active":
        return {"processed": 0}
    items = current_items(db, plan)
    if not items:
        return {"processed": 0}
    day = (
        plan.checked_through + timedelta(days=1)
        if plan.checked_through
        else min(i.current_date for i in items)
    )
    until = now.astimezone(SHANGHAI).date() - timedelta(days=1)
    count = 0
    while day <= until and count < max_days:
        prior = db.scalar(
            select(PlanShiftEvent).where(
                PlanShiftEvent.plan_id == plan.id, PlanShiftEvent.business_date == day
            )
        )
        if prior:
            plan.checked_through = day
            day += timedelta(days=1)
            count += 1
            continue
        due = [
            i
            for i in items
            if i.kind == "train"
            and i.current_date == day
            and i.completed_run_id is None
        ]
        rows = day_runs(db, plan.user_id, day) if due else []
        if any(
            r.state in ("running", "paused", "awaiting_upload")
            and r.snapshot.get("recording_source") != "replay"
            for r in rows
        ):
            return {"processed": count, "deferred": str(day)}
        effective = any(
            is_effective(r) and r.snapshot.get("recording_source") != "replay"
            for r in rows
        )
        affected = []
        before = plan.schedule_version
        if due and not effective:
            for item in items:
                if item.current_date >= day and item.completed_run_id is None:
                    affected.append(
                        {
                            "id": str(item.id),
                            "before": str(item.current_date),
                            "after": str(item.current_date + timedelta(days=1)),
                        }
                    )
                    item.current_date += timedelta(days=1)
            plan.schedule_version += 1
            plan.delay_days += 1
        db.add(
            PlanShiftEvent(
                plan_id=plan.id,
                business_date=day,
                result={
                    "kind": "shifted"
                    if affected
                    else "activity"
                    if effective
                    else "no_due_training",
                    "affected": affected,
                    "before_version": before,
                    "after_version": plan.schedule_version,
                },
            )
        )
        plan.checked_through = day
        day += timedelta(days=1)
        count += 1
    return {"processed": count, "more": day <= until, "delay_days": plan.delay_days}


def run_once(engine, now=None):
    from sqlalchemy.orm import Session

    with Session(engine) as db:
        ids = list(
            db.scalars(select(PersonalPlan.id).where(PersonalPlan.status == "active"))
        )
    for plan_id in ids:
        with Session(engine) as db, db.begin():
            process_plan(db, plan_id, now)


def main():
    import argparse
    import time

    from app.config import Settings
    from app.db import database_engine

    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    config = Settings()
    if config.release_stage != "core":
        raise SystemExit("Schedule worker requires RELEASE_STAGE=core")
    engine = database_engine(config.database_url)
    try:
        while True:
            run_once(engine)
            if args.once:
                break
            time.sleep(60)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
