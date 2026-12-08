"""Explicit optional mock-only bootstrap for the A-stage account UI."""

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import password_hash
from app.config import Settings
from app.db import database_engine
from app.models import Admin, AdminSchool, School


def main():
    config = Settings()
    if config.app_env == "production" or config.auth_mode != "mock":
        raise SystemExit("Organization demo seed requires non-production mock mode")
    root = Path(__file__).resolve().parents[2]
    password = (root / ".local/demo-admin-password").read_text().strip()
    with Session(database_engine(config.database_url)) as db, db.begin():
        school = db.scalar(
            select(School).where(
                School.name == "DEMO 虚构校园 A", School.is_demo.is_(True)
            )
        )
        if school is None:
            raise SystemExit("Run app.seed before organization demo seed")
        admin = db.scalar(select(Admin).where(Admin.username == "demo-super-a"))
        if admin is None:
            admin = Admin(
                username="demo-super-a",
                password_hash=password_hash(password),
                role="school_super",
            )
            db.add(admin)
            db.flush()
            db.add(AdminSchool(admin_id=admin.id, school_id=school.id))
    print("Demo school-super account ready: demo-super-a. Existing accounts unchanged.")
    print(
        "Password: ignored .local/demo-admin-password (not displayed)."
    )


if __name__ == "__main__":
    main()
