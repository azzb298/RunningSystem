"""Opt-in development prototype. Rewards share the finish transaction/user lock."""

import hashlib
import json
import secrets
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal

from fastapi import APIRouter, Request
from sqlalchemy import select

from app.auth import DB, Student
from app.catalog import Limit, Offset, page
from app.errors import ApiError
from app.models import PetEvent, PetInstance, PetRunReward, User, utcnow
from app.record_policy import is_effective

router = APIRouter(prefix="/api/v1")
ACTIVE = ("egg", "youth", "adult")


def rules_for(settings):
    rules = {
        "prototype": True,
        "drop_probability": settings.pet_drop_probability,
        "energy_per_km": settings.pet_energy_per_km,
        "thresholds": {
            "egg": settings.pet_hatch_energy,
            "youth": settings.pet_youth_energy,
            "adult": settings.pet_archive_energy,
        },
        "day_seconds": 86400,
        "minimum_days": {"egg": 3, "youth": 3, "adult": 0},
        "deadline_days": {"egg": 9, "youth": 7, "adult": 15},
        "grace_days": {"egg": 0, "youth": 3, "adult": 3},
        "grace_allows_growth": True,
        "energy_carryover": False,
        "active_pet_limit": 1,
        "reward_time_basis": "settled_at",
    }
    digest = hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()[:12]
    return {**rules, "version": "pet-prototype-v1:" + digest}


def enabled(request):
    if not request.app.state.settings.pet_enabled:
        raise ApiError(409, "PET_NOT_ENABLED", "宠物原型未启用")


def lock_owner(db, user_id):
    return db.scalar(select(User).where(User.id == user_id).with_for_update())


def emit(db, pet, key, kind, payload, now):
    db.add(
        PetEvent(
            user_id=pet.user_id,
            pet_id=pet.id,
            event_key=key,
            kind=kind,
            payload=payload,
            created_at=now,
        )
    )


def boundaries(pet):
    r, stage = pet.rules, pet.stage
    day = timedelta(seconds=r["day_seconds"])
    earliest = pet.stage_started_at + day * r["minimum_days"][stage]
    deadline = pet.stage_started_at + day * r["deadline_days"][stage]
    expires = deadline + day * r["grace_days"][stage]
    return earliest, deadline, expires


def advance(db, pet, now):
    """Expiry wins at exact cutoff; stage entry starts when system processes it."""
    if pet.stage not in ACTIVE:
        return
    earliest, _, expires = boundaries(pet)
    old = pet.stage
    if now >= expires:
        pet.stage = "expired"
    elif now >= earliest and pet.energy >= pet.rules["thresholds"][old]:
        pet.stage = {"egg": "youth", "youth": "adult", "adult": "archived"}[old]
        pet.energy = 0
        pet.stage_started_at = now
        if pet.stage == "archived":
            pet.archived_at = now
    else:
        return
    emit(db, pet, f"stage:{pet.id}:{pet.stage}", pet.stage, {"from_stage": old}, now)
    db.flush()


def current_pet(db, user_id, now):
    pets = list(
        db.scalars(
            select(PetInstance)
            .where(PetInstance.user_id == user_id, PetInstance.stage.in_(ACTIVE))
            .order_by(PetInstance.created_at, PetInstance.id)
            .with_for_update()
        )
    )
    for pet in pets:
        advance(db, pet, now)
    active = [p for p in pets if p.stage in ACTIVE]
    if len(active) > 1:
        raise ApiError(409, "PET_STATE_CONFLICT", "原型只支持一只在养宠物")
    return active[0] if active else None


def pet_json(pet, now):
    result = {
        "id": pet.id,
        "stage": pet.stage,
        "energy": pet.energy,
        "stage_started_at": pet.stage_started_at,
        "archived_at": pet.archived_at,
        "rules": pet.rules,
    }
    if pet.stage in ACTIVE:
        earliest, deadline, expires = boundaries(pet)
        target = pet.rules["thresholds"][pet.stage]
        result.update(
            energy_target=target,
            progress=min(1, pet.energy / target),
            earliest_transition_at=earliest,
            deadline_at=deadline,
            expires_at=expires,
            in_grace=now >= deadline,
        )
    return result


def settle_reward(db, user, run, settings):
    if not settings.pet_enabled:
        return
    # No backfill: completed retries exit before reaching this function.
    if not is_effective(run) or run.snapshot.get("recording_source") == "replay":
        run.pet_reward = {"kind": "excluded", "reason": "invalid_or_replay"}
        return
    if db.scalar(select(PetRunReward).where(PetRunReward.run_id == run.id)):
        raise ApiError(409, "PET_REWARD_CONFLICT", "奖励已存在，请读取正式结算结果")
    now = utcnow()
    pet = current_pet(db, user.id, now)
    rules = pet.rules if pet else rules_for(settings)
    kind, amount = "none", 0
    if pet is None:
        if secrets.randbelow(1_000_000) < rules["drop_probability"] * 1_000_000:
            kind = "egg"
            pet = PetInstance(
                user_id=user.id,
                stage="egg",
                stage_started_at=now,
                energy=0,
                rules=rules,
                created_at=now,
            )
            db.add(pet)
            db.flush()
    else:
        kind = "energy"
        amount = int(
            (
                Decimal(str(run.statistics["effective_distance_m"]))
                * rules["energy_per_km"]
                / 1000
            ).to_integral_value(rounding=ROUND_CEILING)
        )
        pet.energy += amount
    reward = PetRunReward(
        run_id=run.id,
        user_id=user.id,
        pet_id=pet.id if pet else None,
        kind=kind,
        amount=amount,
        rules=rules,
        created_at=now,
    )
    db.add(reward)
    run.pet_reward = {
        "kind": kind,
        "amount": amount,
        "pet_id": str(pet.id) if pet else None,
        "rule_version": rules["version"],
        "prototype": True,
    }
    if pet:
        emit(
            db,
            pet,
            f"reward:{run.id}",
            kind,
            {"run_id": str(run.id), "amount": amount},
            now,
        )
        advance(db, pet, now)
    db.flush()


@router.get("/me/pet-state")
def state(request: Request, db: DB, user: Student):
    enabled(request)
    lock_owner(db, user.id)
    now = utcnow()
    pet = current_pet(db, user.id, now)
    return {
        "prototype": True,
        "as_of": now,
        "current": pet_json(pet, now) if pet else None,
        "new_pet_rules": rules_for(request.app.state.settings),
    }


@router.get("/me/pet-collection")
def collection(
    request: Request, db: DB, user: Student, limit: Limit = 50, offset: Offset = 0
):
    enabled(request)
    lock_owner(db, user.id)
    now = utcnow()
    current_pet(db, user.id, now)
    return page(
        db,
        select(PetInstance)
        .where(PetInstance.user_id == user.id, PetInstance.stage == "archived")
        .order_by(PetInstance.archived_at.desc(), PetInstance.id.desc()),
        lambda p: pet_json(p, now),
        limit,
        offset,
    )


@router.get("/me/pet-events")
def events(
    request: Request, db: DB, user: Student, limit: Limit = 50, offset: Offset = 0
):
    enabled(request)
    return page(
        db,
        select(PetEvent)
        .where(PetEvent.user_id == user.id)
        .order_by(PetEvent.created_at.desc(), PetEvent.id.desc()),
        lambda e: {
            "id": e.id,
            "pet_id": e.pet_id,
            "kind": e.kind,
            "payload": e.payload,
            "created_at": e.created_at,
        },
        limit,
        offset,
    )
