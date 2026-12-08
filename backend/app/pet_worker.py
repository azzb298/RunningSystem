"""Run with python -m app.pet_worker --once (or poll every 30 seconds)."""

import argparse
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import database_engine
from app.models import PetInstance, utcnow
from app.pets import ACTIVE, current_pet, lock_owner


def process_once(engine, settings):
    if not settings.pet_enabled:
        return 0
    with Session(engine) as db:
        users = list(
            db.scalars(
                select(PetInstance.user_id)
                .where(PetInstance.stage.in_(ACTIVE))
                .distinct()
            )
        )
    for user_id in users:
        with Session(engine) as db, db.begin():
            lock_owner(db, user_id)
            current_pet(db, user_id, utcnow())
    return len(users)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    if not settings.pet_enabled:
        print("Pet prototype disabled; no state changes.")
        return
    engine = database_engine(settings.database_url)
    try:
        while True:
            process_once(engine, settings)
            if args.once:
                break
            time.sleep(30)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
