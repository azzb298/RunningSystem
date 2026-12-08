"""Explicit, repeatable fictional demo catalog; never runs on app startup."""

import json
import math
import os
import secrets
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import password_hash
from app.config import Settings
from app.db import database_engine
from app.models import Admin, AdminSchool, CampusPlan, CampusPlanVersion, School, Venue
from app.schemas import Rules, VenueInput


def demo_venue_input(school_id):
    # Synthetic square: 50m sides near an arbitrary GCJ02 coordinate, no real school.
    def location(x, y):
        return {
            "latitude": 30 + y / 111195.08,
            "longitude": 120 + x / (111195.08 * math.cos(math.radians(30))),
        }

    return VenueInput(
        school_id=school_id,
        name="DEMO 虚构操场（非真实开放信息）",
        entrance=location(0, 0),
        boundary=[
            location(-100, -100),
            location(100, -100),
            location(100, 100),
            location(-100, 100),
        ],
        opening_status="open",
        opening_hours=[{"start_minute": 0, "end_minute": 1440}],
        external_access="allowed",
        source_note="仅开发演示，未获真实学校授权",
        verified=False,
        lap_config={
            "checkpoints": [
                {**location(x, y), "radius_m": 7}
                for x, y in [(0, 0), (50, 0), (50, 50), (0, 50)]
            ],
            "direction": "forward",
            "debounce_seconds": 2,
        },
    )


def seed(db, password):
    school = db.scalar(select(School).where(School.name == "DEMO 虚构校园 A"))
    if school is not None:
        venue = db.scalar(select(Venue).where(Venue.school_id == school.id))
        plan = db.scalar(select(CampusPlan).where(CampusPlan.school_id == school.id))
        version = db.scalar(
            select(CampusPlanVersion)
            .where(CampusPlanVersion.plan_id == plan.id)
            .order_by(CampusPlanVersion.version.desc())
        )
        return {
            "school_id": str(school.id),
            "venue_id": str(venue.id),
            "plan_id": str(plan.id),
            "plan_version_id": str(version.id),
            "is_demo": True,
        }
    school = School(name="DEMO 虚构校园 A", is_demo=True)
    other = School(name="DEMO 虚构校园 B", is_demo=True)
    admin = Admin(
        username="demo-school-a", password_hash=password_hash(password), role="school"
    )
    db.add_all([school, other, admin])
    db.flush()
    db.add(AdminSchool(admin_id=admin.id, school_id=school.id))
    payload = demo_venue_input(school.id).model_dump(mode="json")
    payload["school_id"] = school.id
    venue = Venue(**payload, is_demo=True)
    db.add(venue)
    plan = CampusPlan(school_id=school.id, name="DEMO 200 米回放计划")
    db.add(plan)
    db.flush()
    rules = Rules(
        recognized_venue_ids=[venue.id],
        min_distance_m=100,
        min_laps=1,
        time_windows=[{"start_minute": 0, "end_minute": 1440}],
        target_runs=10,
    )
    version = CampusPlanVersion(
        plan_id=plan.id,
        version=1,
        rules=rules.model_dump(mode="json"),
        published_by=admin.id,
    )
    db.add(version)
    db.flush()
    return {
        "school_id": str(school.id),
        "other_school_id": str(other.id),
        "venue_id": str(venue.id),
        "plan_id": str(plan.id),
        "plan_version_id": str(version.id),
        "is_demo": True,
    }


def main():
    settings = Settings()
    if settings.app_env == "production" or settings.auth_mode != "mock":
        raise SystemExit("Demo seed is restricted to non-production mock environments")
    local = Path(__file__).resolve().parents[2] / ".local"
    local.mkdir(mode=0o700, exist_ok=True)
    password_file = local / "demo-admin-password"
    if password_file.exists():
        password = password_file.read_text().strip()
    else:
        password = secrets.token_urlsafe(24)
        with open(password_file, "x", opener=lambda p, f: os.open(p, f, 0o600)) as file:
            file.write(password + "\n")
    with Session(database_engine(settings.database_url)) as db, db.begin():
        catalog = seed(db, password)
    (local / "demo-catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2)
    )
    print(
        "Demo catalog ready. Password: ignored .local/demo-admin-password "
        "(contents not displayed)."
    )


if __name__ == "__main__":
    main()
