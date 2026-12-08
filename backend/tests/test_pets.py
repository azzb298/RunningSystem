from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import pets
from app.config import Settings
from app.models import PetEvent, PetInstance, PetRunReward, RunSession, utcnow
from app.pet_worker import process_once
from tests.test_m1_api import begin, finish, points_body, upload


def enable(api, monkeypatch, probability=1):
    api.app.state.settings.pet_enabled = True
    api.app.state.settings.pet_drop_probability = probability
    monkeypatch.setattr(pets.secrets, "randbelow", lambda _: 0)
    return api.user()


def run_once(api, token, source=None, invalid=False):
    start = utcnow() - timedelta(seconds=40)
    extra = {"recording_source": source} if source else {}
    run, _ = begin(api, token, start=start, **extra)
    if not invalid:
        upload(api, token, run, points_body(start))
    response = finish(
        api, token, run, start + timedelta(seconds=40), last=0 if invalid else 5
    )
    assert response.status_code == 200, response.text
    return response.json()["run"], start


def state(api, token):
    response = api.request("GET", "/me/pet-state", token=token)
    assert response.status_code == 200, response.text
    return response.json()


def test_disabled_auth_and_production_guard(api):
    token = api.user()
    assert api.request("GET", "/me/pet-state", token=token).status_code == 409
    api.app.state.settings.pet_enabled = True
    assert api.request("GET", "/me/pet-state").status_code == 401
    assert api.request("GET", "/me/pet-state", token=api.admin()).status_code == 403
    assert state(api, token)["current"] is None
    with pytest.raises(ValidationError, match="development/test only"):
        Settings(_env_file=None, app_env="production", pet_enabled=True)


def test_drop_energy_and_concurrent_finish_are_idempotent(api, engine, monkeypatch):
    token = enable(api, monkeypatch)
    first, _ = run_once(api, token)
    assert first["extensions"]["pet_reward"]["kind"] == "egg"
    current = state(api, token)["current"]
    assert current["stage"] == "egg" and current["energy"] == 0
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    upload(api, token, run, points_body(start))

    def send(_):
        return finish(api, token, run, start + timedelta(seconds=40))

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(send, range(4)))
    assert all(r.status_code == 200 for r in responses)
    rewards = [r.json()["run"]["extensions"]["pet_reward"] for r in responses]
    assert all(r == rewards[0] for r in rewards)
    assert rewards[0]["kind"] == "energy" and rewards[0]["amount"] > 0
    assert state(api, token)["current"]["energy"] == rewards[0]["amount"]
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(PetRunReward)) == 2
        assert db.scalar(select(func.count()).select_from(PetEvent)) == 2


def test_no_drop_result_fixed_and_ownership(api, engine, monkeypatch):
    a = enable(api, monkeypatch, probability=0)
    run, start = run_once(api, a)
    assert run["extensions"]["pet_reward"]["kind"] == "none"
    api.app.state.settings.pet_drop_probability = 1
    again = finish(api, a, run, start + timedelta(seconds=40)).json()["run"]
    assert again == run
    assert state(api, a)["current"] is None
    run_once(api, a)
    b = api.user("runner_b")
    assert state(api, b)["current"] is None
    for path in ("/me/pet-collection", "/me/pet-events"):
        assert api.request("GET", path, token=b).json()["items"] == []
    assert api.request("GET", f"/runs/{run['id']}", token=b).status_code == 404
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(PetRunReward)) == 2


def test_invalid_and_replay_excluded(api, engine, monkeypatch):
    token = enable(api, monkeypatch)
    invalid, _ = run_once(api, token, invalid=True)
    assert invalid["extensions"]["pet_reward"]["kind"] == "excluded"
    # A replay may be completed for protocol testing, but earns nothing.
    replay, _ = run_once(api, token, source="replay")
    assert replay["extensions"]["pet_reward"]["kind"] == "excluded"
    assert state(api, token)["current"] is None
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(PetRunReward)) == 0


def test_stages_minimum_time_grace_archive_and_worker(api, engine, monkeypatch):
    token = enable(api, monkeypatch)
    run_once(api, token)
    now = utcnow()
    monkeypatch.setattr(pets, "utcnow", lambda: now)
    pet_id = UUID(state(api, token)["current"]["id"])

    def set_stage(stage, days, energy):
        with Session(engine) as db, db.begin():
            pet = db.get(PetInstance, pet_id)
            pet.stage, pet.stage_started_at, pet.energy = (
                stage,
                now - timedelta(days=days),
                energy,
            )

    set_stage("egg", 2, 999)
    assert state(api, token)["current"]["stage"] == "egg"
    set_stage("egg", 3, 999)
    assert state(api, token)["current"]["stage"] == "youth"
    assert state(api, token)["current"]["energy"] == 0
    set_stage("youth", 8, 0)
    assert state(api, token)["current"]["in_grace"]
    set_stage("youth", 8, 999)
    assert state(api, token)["current"]["stage"] == "adult"
    # Adult energy grants still work after hatching.
    result, _ = run_once(api, token)
    assert result["extensions"]["pet_reward"]["kind"] == "energy"
    set_stage("adult", 0, 999)
    process_once(engine, api.app.state.settings)
    collection = api.request("GET", "/me/pet-collection", token=token).json()
    assert len(collection["items"]) == 1
    assert collection["items"][0]["stage"] == "archived"
    assert state(api, token)["current"] is None
    process_once(engine, api.app.state.settings)
    assert (
        len(api.request("GET", "/me/pet-collection", token=token).json()["items"]) == 1
    )
    # Next cycle does not delete the collected card.
    run_once(api, token)
    assert (
        len(api.request("GET", "/me/pet-collection", token=token).json()["items"]) == 1
    )


@pytest.mark.parametrize("stage,days", [("egg", 9), ("youth", 10), ("adult", 18)])
def test_exact_expiry_wins_and_event_only_once(api, engine, monkeypatch, stage, days):
    token = enable(api, monkeypatch)
    run_once(api, token)
    now = utcnow()
    pet_id = UUID(state(api, token)["current"]["id"])
    with Session(engine) as db, db.begin():
        pet = db.get(PetInstance, pet_id)
        pet.stage, pet.energy = stage, 999
        pet.stage_started_at = now - timedelta(days=days)
    monkeypatch.setattr(pets, "utcnow", lambda: now)
    assert state(api, token)["current"] is None
    assert state(api, token)["current"] is None
    with Session(engine) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(PetEvent)
                .where(PetEvent.kind == "expired")
            )
            == 1
        )


def test_reward_failure_rolls_back_finish_and_can_retry(api, engine, monkeypatch):
    token = enable(api, monkeypatch)
    start = utcnow() - timedelta(seconds=40)
    run, _ = begin(api, token, start=start)
    upload(api, token, run, points_body(start))
    original = pets.emit

    def fail(*args, **kwargs):
        raise RuntimeError("injected failure")

    monkeypatch.setattr(pets, "emit", fail)
    with pytest.raises(RuntimeError, match="injected failure"):
        finish(api, token, run, start + timedelta(seconds=40))
    with Session(engine) as db:
        assert db.get(RunSession, UUID(run["id"])).state == "running"
        assert db.scalar(select(func.count()).select_from(PetRunReward)) == 0
        assert db.scalar(select(func.count()).select_from(PetInstance)) == 0
    monkeypatch.setattr(pets, "emit", original)
    assert finish(api, token, run, start + timedelta(seconds=40)).status_code == 200
    assert state(api, token)["current"]["stage"] == "egg"


def test_rule_snapshot_and_no_retroactive_reward(api, monkeypatch):
    token = api.user()
    old, start = run_once(api, token)
    enable(api, monkeypatch)
    assert finish(api, token, old, start + timedelta(seconds=40)).json()["run"] == old
    run_once(api, token)
    old_rules = state(api, token)["current"]["rules"]
    api.app.state.settings.pet_hatch_energy = 999
    current = state(api, token)
    assert current["current"]["rules"] == old_rules
    assert current["new_pet_rules"]["thresholds"]["egg"] == 999
    assert api.request("GET", "/capabilities").json()["features"]["pet"] is True
