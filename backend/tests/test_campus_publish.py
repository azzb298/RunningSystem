from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import campus_publish
from app.auth import issue_token
from app.errors import ApiError
from app.models import Admin, AdminAudit, AdminSchool, CampusPlan, CampusPlanVersion
from tests.conftest import migrate


def payload(api, engine, **changes):
    with Session(engine) as db:
        version = db.get(CampusPlanVersion, UUID(api.catalog["plan_version_id"]))
        body = {
            "rules": dict(version.rules),
            "expected_version": version.version,
            "request_key": str(uuid4()),
        }
    return {**body, **changes}


def publish(api, token, body):
    return api.request(
        "POST",
        f"/admin/campus-plans/{api.catalog['plan_id']}/versions:publish",
        token=token,
        json=body,
    )


def counts(engine):
    with Session(engine) as db:
        return (
            db.scalar(select(func.count()).select_from(CampusPlanVersion)),
            db.scalar(
                select(func.count())
                .select_from(AdminAudit)
                .where(AdminAudit.action == "plan.publish")
            ),
        )


def test_retry_returns_original_even_after_new_version_or_deactivation(api, engine):
    token, body = api.admin(), payload(api, engine)
    before = counts(engine)
    first = publish(api, token, body)
    assert first.status_code == 201, first.text
    assert publish(api, token, body).json() == first.json()
    assert counts(engine) == (before[0] + 1, before[1] + 1)
    newer = {
        **body,
        "request_key": str(uuid4()),
        "expected_version": first.json()["version"],
    }
    assert publish(api, token, newer).status_code == 201
    with Session(engine) as db, db.begin():
        db.get(CampusPlan, UUID(api.catalog["plan_id"])).active = False
    assert publish(api, token, body).json() == first.json()
    response = publish(
        api,
        token,
        {
            **newer,
            "request_key": str(uuid4()),
            "expected_version": first.json()["version"] + 1,
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PLAN_INACTIVE"
    assert counts(engine) == (before[0] + 2, before[1] + 2)


def test_conflicting_content_and_stale_version_do_not_write(api, engine):
    token, body = api.admin(), payload(api, engine)
    assert publish(api, token, body).status_code == 201
    before = counts(engine)
    changed = {**body, "rules": {**body["rules"], "target_runs": 12}}
    response = publish(api, token, changed)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    response = publish(api, token, {**body, "request_key": str(uuid4())})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"
    assert counts(engine) == before


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_publication_serializes(api, engine, same_key):
    token, body = api.admin(), payload(api, engine)
    before = counts(engine)
    bodies = [body, body if same_key else {**body, "request_key": str(uuid4())}]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda b: publish(api, token, b), bodies))
    assert sorted(r.status_code for r in results) == (
        [201, 201] if same_key else [201, 409]
    )
    if same_key:
        assert results[0].json() == results[1].json()
    assert counts(engine) == (before[0] + 1, before[1] + 1)


@pytest.mark.parametrize("kind", ["student", "teacher", "other_school"])
def test_permissions_block_publication(api, engine, kind):
    token, body = api.admin(), payload(api, engine)
    if kind == "student":
        token = api.user()
    else:
        with Session(engine) as db, db.begin():
            if kind == "teacher":
                db.scalar(
                    select(Admin).where(Admin.username == "demo-school-a")
                ).role = "teacher"
            else:
                db.get(CampusPlan, UUID(api.catalog["plan_id"])).school_id = UUID(
                    api.catalog["other_school_id"]
                )
    before = counts(engine)
    assert publish(api, token, body).status_code == 403
    assert counts(engine) == before


def test_key_cannot_be_replayed_by_another_authorized_admin(api, engine):
    token, body = api.admin(), payload(api, engine)
    assert publish(api, token, body).status_code == 201
    with Session(engine) as db, db.begin():
        other = Admin(
            username="second-publisher", password_hash="unused-test-hash", role="school"
        )
        db.add(other)
        db.flush()
        db.add(AdminSchool(admin_id=other.id, school_id=UUID(api.catalog["school_id"])))
        other_token = issue_token(db, other, is_admin=True)["access_token"]
    before = counts(engine)
    response = publish(api, other_token, body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert counts(engine) == before


@pytest.mark.parametrize(
    "change",
    [
        {"expected_version": True},
        {"expected_version": -1},
        {"request_key": "bad key!"},
        {"rules": {}},
    ],
)
def test_invalid_input_is_rejected(api, engine, change):
    token, body = api.admin(), payload(api, engine, **change)
    before = counts(engine)
    assert publish(api, token, body).status_code == 422
    assert counts(engine) == before


def test_missing_venue_and_lap_configuration_do_not_write(api, engine):
    from app.models import Venue

    token, body = api.admin(), payload(api, engine)
    before = counts(engine)
    unknown = {
        **body,
        "rules": {**body["rules"], "recognized_venue_ids": [str(uuid4())]},
    }
    assert publish(api, token, unknown).status_code == 404
    with Session(engine) as db, db.begin():
        db.get(Venue, UUID(api.catalog["venue_id"])).lap_config = None
    body["rules"]["min_laps"] = 1
    response = publish(api, token, body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "LAP_CONFIG_REQUIRED"
    assert counts(engine) == before


def test_audit_failure_rolls_back_version_and_allows_retry(api, engine, monkeypatch):
    token, body = api.admin(), payload(api, engine)
    before = counts(engine)
    original = campus_publish.audit

    def fail(*args):
        raise ApiError(503, "TEST_AUDIT_FAILURE", "test failure")

    monkeypatch.setattr(campus_publish, "audit", fail)
    assert publish(api, token, body).status_code == 503
    assert counts(engine) == before
    monkeypatch.setattr(campus_publish, "audit", original)
    assert publish(api, token, body).status_code == 201
    assert counts(engine) == (before[0] + 1, before[1] + 1)


def test_migration_preserves_old_versions_and_immutability(api, engine):
    body = payload(api, engine)
    migrate(engine, "pet_prototype", downgrade=True)
    migrate(engine)
    with Session(engine) as db:
        old = db.get(CampusPlanVersion, UUID(api.catalog["plan_version_id"]))
        assert old.rules == body["rules"]
        assert old.request_key is None and old.request_hash is None
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE campus_plan_versions SET version=99 WHERE id=:id"),
                {"id": old.id},
            )
    assert publish(api, api.admin(), body).status_code == 201


def test_free_run_stage_does_not_enable_task_publication(api, engine):
    api.app.state.settings.release_stage = "free_run"
    before = counts(engine)
    assert publish(api, api.admin(), payload(api, engine)).status_code == 409
    assert counts(engine) == before
