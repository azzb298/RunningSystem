"""Lease-based persistent analysis worker; restart never blindly re-bills inputs."""

import argparse
import time
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.assistant_service import resolve
from app.config import Settings
from app.db import database_engine
from app.models import AnalysisJob, AssistantAdvice, RunSession, utcnow
from app.record_policy import is_effective


def process_one(engine, settings):
    if settings.release_stage == "free_run":
        return False
    with Session(engine, expire_on_commit=False) as db:
        job = db.scalar(
            select(AnalysisJob)
            .where(
                or_(
                    AnalysisJob.state == "pending",
                    (AnalysisJob.state == "processing")
                    & (AnalysisJob.lease_until < utcnow()),
                )
            )
            .order_by(AnalysisJob.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return False
        run = db.get(RunSession, job.session_id)
        if run is None or not is_effective(run):
            job.state, job.result = "invalid_record", None
            db.commit()
            return True
        job.state, job.lease_until = (
            "processing",
            utcnow() + timedelta(seconds=settings.llm_timeout_seconds + 10),
        )
        job.attempts += 1
        db.commit()
        advice = db.get(AssistantAdvice, job.advice_id) if job.advice_id else None
        if advice is None:
            # M1 only reserved the job table. A legacy row without its input
            # cannot be reconstructed or sent to a provider by guessing.
            job.state, job.result = "input_unavailable", None
            db.commit()
            return True
        try:
            result = resolve(db, settings, advice)
            job = db.get(AnalysisJob, job.id)
            job.result = result if result["status"] != "processing" else None
            job.state = "ready" if job.result else "processing"
            db.commit()
        except Exception:
            db.rollback()
            # Leave the committed lease for recovery. No prompts or raw provider
            # error are logged; the durable reservation prevents another charge.
        return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    if settings.release_stage == "free_run":
        print("Free-run release: assistant worker is disabled; existing jobs retained.")
        return
    engine = database_engine(settings.database_url)
    while True:
        processed = process_one(engine, settings)
        if args.once:
            break
        if not processed:
            time.sleep(2)


if __name__ == "__main__":
    main()
