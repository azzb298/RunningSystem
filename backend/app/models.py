"""PostgreSQL entities. UUID identifiers, UTC instants, metres and seconds."""

from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .vector_type import Vector


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON().with_variant(JSONB, "postgresql")}


class Entity(Base):
    __abstract__ = True
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class School(Entity):
    __tablename__ = "schools"
    name: Mapped[str] = mapped_column(String(100))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=True)


class User(Entity):
    __tablename__ = "users"
    external_subject: Mapped[str] = mapped_column(String(160), unique=True)
    school_id: Mapped[UUID | None] = mapped_column(ForeignKey("schools.id"))


class UserProfile(Base):
    __tablename__ = "user_profiles"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    height_cm: Mapped[float | None] = mapped_column(Float)
    weight_kg: Mapped[float | None] = mapped_column(Float)
    goal: Mapped[str | None] = mapped_column(String(300))
    experience: Mapped[str | None] = mapped_column(String(30))
    source: Mapped[str] = mapped_column(String(30), default="self_reported")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    __table_args__ = (
        CheckConstraint("height_cm IS NULL OR height_cm BETWEEN 50 AND 250"),
        CheckConstraint("weight_kg IS NULL OR weight_kg BETWEEN 20 AND 300"),
    )


class Admin(Entity):
    __tablename__ = "admin_accounts"
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(20), default="school")
    __table_args__ = (
        CheckConstraint("role IN ('teacher','school','school_super','platform')"),
    )


class AdminSchool(Base):
    __tablename__ = "admin_school_scopes"
    admin_id: Mapped[UUID] = mapped_column(
        ForeignKey("admin_accounts.id"), primary_key=True
    )
    school_id: Mapped[UUID] = mapped_column(ForeignKey("schools.id"), primary_key=True)


class AccessToken(Entity):
    __tablename__ = "access_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    admin_id: Mapped[UUID | None] = mapped_column(ForeignKey("admin_accounts.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (CheckConstraint("(user_id IS NULL) <> (admin_id IS NULL)"),)


class Venue(Entity):
    __tablename__ = "venues"
    school_id: Mapped[UUID] = mapped_column(ForeignKey("schools.id"))
    name: Mapped[str] = mapped_column(String(100))
    coordinate_system: Mapped[str] = mapped_column(String(10), default="GCJ02")
    entrance: Mapped[dict] = mapped_column(JSONB)
    boundary: Mapped[list] = mapped_column(JSONB)
    opening_status: Mapped[str] = mapped_column(String(20), default="unknown")
    opening_hours: Mapped[list] = mapped_column(JSONB, default=list)
    external_access: Mapped[str] = mapped_column(String(20), default="unknown")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    source_note: Mapped[str | None] = mapped_column(String(300))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=True)
    lap_config: Mapped[dict | None] = mapped_column(JSONB)
    __table_args__ = (
        CheckConstraint("coordinate_system = 'GCJ02'"),
        CheckConstraint("opening_status IN ('open','closed','unknown')"),
        CheckConstraint("external_access IN ('allowed','internal','unknown')"),
    )


class VenueNotice(Entity):
    __tablename__ = "venue_notices"
    venue_id: Mapped[UUID] = mapped_column(ForeignKey("venues.id"))
    message: Mapped[str] = mapped_column(String(500))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closes_venue: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("ends_at > starts_at"),)


class CampusPlan(Entity):
    __tablename__ = "campus_plans"
    school_id: Mapped[UUID] = mapped_column(ForeignKey("schools.id"))
    name: Mapped[str] = mapped_column(String(100))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class CampusPlanVersion(Entity):
    scope: Mapped[dict | None] = mapped_column(JSONB)
    __tablename__ = "campus_plan_versions"
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("campus_plans.id"))
    version: Mapped[int] = mapped_column(Integer)
    rules: Mapped[dict] = mapped_column(JSONB)
    published_by: Mapped[UUID] = mapped_column(ForeignKey("admin_accounts.id"))
    request_key: Mapped[str | None] = mapped_column(String(100))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        UniqueConstraint("plan_id", "version"),
        UniqueConstraint("plan_id", "request_key", name="uq_campus_publish_key"),
    )


class UserPlan(Entity):
    __tablename__ = "user_plans"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(100))
    target: Mapped[dict] = mapped_column(JSONB)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class RunSession(Entity):
    personal_result: Mapped[dict | None] = mapped_column(JSONB)
    __tablename__ = "run_sessions"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    client_uuid: Mapped[UUID] = mapped_column(unique=True)
    start_fingerprint: Mapped[str] = mapped_column(String(64))
    school_id: Mapped[UUID | None] = mapped_column(ForeignKey("schools.id"))
    venue_id: Mapped[UUID | None] = mapped_column(ForeignKey("venues.id"))
    plan_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("campus_plan_versions.id")
    )
    mode: Mapped[str] = mapped_column(String(20))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(30), default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finish_request: Mapped[dict | None] = mapped_column(JSONB)
    statistics: Mapped[dict | None] = mapped_column(JSONB)
    decision: Mapped[dict | None] = mapped_column(JSONB)
    original_decision: Mapped[dict | None] = mapped_column(JSONB)
    validity: Mapped[dict | None] = mapped_column(JSONB)
    pet_reward: Mapped[dict | None] = mapped_column(JSONB)
    __table_args__ = (
        Index("ix_runs_user_started", "user_id", "started_at", "id"),
        CheckConstraint(
            "state IN ('running','paused','awaiting_upload','completed','abandoned')"
        ),
        CheckConstraint("mode IN ('free','custom','campus')"),
        Index(
            "uq_user_unfinished",
            "user_id",
            unique=True,
            postgresql_where=text("state IN ('running','paused','awaiting_upload')"),
        ),
    )


class TrackPoint(Entity):
    __tablename__ = "track_points"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"))
    seq: Mapped[int] = mapped_column(Integer)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    accuracy: Mapped[float] = mapped_column(Float)
    speed_mps: Mapped[float | None] = mapped_column(Float)
    payload_hash: Mapped[str] = mapped_column(String(64))
    quality: Mapped[list] = mapped_column(JSONB, default=list)
    __table_args__ = (
        UniqueConstraint("session_id", "seq"),
        CheckConstraint("seq > 0"),
        CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180"
        ),
        CheckConstraint("accuracy >= 0"),
    )


class RunEvent(Entity):
    __tablename__ = "run_events"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"))
    seq: Mapped[int] = mapped_column(Integer)
    event_id: Mapped[UUID] = mapped_column(unique=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(30))
    payload_hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (
        UniqueConstraint("session_id", "seq"),
        CheckConstraint("seq > 0"),
        CheckConstraint("kind IN ('pause','resume','hide','show','location_gap')"),
    )


class Idempotency(Entity):
    __tablename__ = "idempotency_keys"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    operation: Mapped[str] = mapped_column(String(80))
    key: Mapped[str] = mapped_column(String(100))
    payload_hash: Mapped[str] = mapped_column(String(64))
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"))
    __table_args__ = (UniqueConstraint("user_id", "operation", "key"),)


class TaskCredit(Entity):
    __tablename__ = "task_credits"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"), unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("campus_plans.id"))
    business_date: Mapped[date] = mapped_column(Date)
    distance_m: Mapped[float] = mapped_column(Float)
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    __table_args__ = (CheckConstraint("distance_m >= 0"),)


class RunFeedback(Entity):
    __tablename__ = "run_feedback"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"), unique=True)
    feeling: Mapped[str] = mapped_column(String(20))
    __table_args__ = (CheckConstraint("feeling IN ('easy','moderate','hard')"),)


class VenuePresence(Base):
    __tablename__ = "venue_presence"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"), unique=True)
    venue_id: Mapped[UUID] = mapped_column(ForeignKey("venues.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HeatSnapshot(Entity):
    __tablename__ = "heat_snapshots"
    venue_id: Mapped[UUID] = mapped_column(ForeignKey("venues.id"))
    snapshot: Mapped[dict] = mapped_column(JSONB)


class AnalysisJob(Entity):
    __tablename__ = "analysis_jobs"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"))
    input_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(30), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[dict | None] = mapped_column(JSONB)
    advice_id: Mapped[UUID | None] = mapped_column(ForeignKey("assistant_advice.id"))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("session_id", "input_hash"),)


class FortuneDraw(Entity):
    __tablename__ = "fortune_draws"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    business_date: Mapped[date] = mapped_column(Date)
    state: Mapped[str] = mapped_column(String(30), default="pending")
    result: Mapped[dict | None] = mapped_column(JSONB)
    advice_id: Mapped[UUID | None] = mapped_column(ForeignKey("assistant_advice.id"))
    __table_args__ = (UniqueConstraint("user_id", "business_date"),)


class AdminAudit(Entity):
    __tablename__ = "admin_audits"
    admin_id: Mapped[UUID] = mapped_column(ForeignKey("admin_accounts.id"))
    school_id: Mapped[UUID | None] = mapped_column(ForeignKey("schools.id"))
    action: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[UUID] = mapped_column()
    reason: Mapped[str] = mapped_column(String(500))


class AssistantAdvice(Entity):
    __tablename__ = "assistant_advice"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(20))
    input_hash: Mapped[str] = mapped_column(String(64))
    input_data: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(20), default="pending")
    result: Mapped[dict | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("user_id", "kind", "input_hash"),)


class ModelUsage(Entity):
    __tablename__ = "model_usage"
    advice_id: Mapped[UUID] = mapped_column(
        ForeignKey("assistant_advice.id"), unique=True
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    business_date: Mapped[date] = mapped_column(Date)
    provider: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(40), default="reserved")
    reserved_tokens: Mapped[int] = mapped_column(Integer)
    used_tokens: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)


class RunReview(Entity):
    __tablename__ = "run_reviews"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"))
    admin_id: Mapped[UUID] = mapped_column(ForeignKey("admin_accounts.id"))
    review_key: Mapped[UUID] = mapped_column(unique=True)
    action: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(500))
    previous_decision: Mapped[dict] = mapped_column(JSONB)
    new_decision: Mapped[dict] = mapped_column(JSONB)


class UserSettings(Base):
    __tablename__ = "user_settings"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    preferences: Mapped[dict] = mapped_column(JSONB)


class Course(Entity):
    __tablename__ = "courses"
    school_id: Mapped[UUID] = mapped_column(ForeignKey("schools.id"))
    name: Mapped[str] = mapped_column(String(100))
    class_name: Mapped[str] = mapped_column(String(100))


class CourseTeacher(Base):
    __tablename__ = "course_teachers"
    course_id: Mapped[UUID] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    admin_id: Mapped[UUID] = mapped_column(
        ForeignKey("admin_accounts.id"), primary_key=True
    )


class CourseStudent(Base):
    __tablename__ = "course_students"
    course_id: Mapped[UUID] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CourseInvitation(Entity):
    __tablename__ = "course_invitations"
    course_id: Mapped[UUID] = mapped_column(ForeignKey("courses.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("admin_accounts.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class PetInstance(Entity):
    __tablename__ = "pet_instances"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    stage: Mapped[str] = mapped_column(String(20))
    stage_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    energy: Mapped[int] = mapped_column(Integer, default=0)
    rules: Mapped[dict] = mapped_column(JSONB)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("stage IN ('egg','youth','adult','archived','expired')"),
        CheckConstraint("energy >= 0"),
    )


class PetRunReward(Entity):
    __tablename__ = "pet_run_rewards"
    run_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"), unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    pet_id: Mapped[UUID | None] = mapped_column(ForeignKey("pet_instances.id"))
    kind: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column(Integer, default=0)
    rules: Mapped[dict] = mapped_column(JSONB)
    __table_args__ = (
        CheckConstraint("kind IN ('none','egg','energy')"),
        CheckConstraint("amount >= 0"),
    )


class PetEvent(Entity):
    __tablename__ = "pet_events"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    pet_id: Mapped[UUID | None] = mapped_column(ForeignKey("pet_instances.id"))
    event_key: Mapped[str] = mapped_column(String(100), unique=True)
    kind: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict] = mapped_column(JSONB)


class PersonalPlan(Entity):
    __tablename__ = "personal_plans"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(100))
    content_version: Mapped[int] = mapped_column(Integer, default=0)
    schedule_version: Mapped[int] = mapped_column(Integer, default=0)
    delay_days: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    checked_through: Mapped[date | None] = mapped_column(Date)
    __table_args__ = (CheckConstraint("status IN ('draft','active','archived')"),)


class PersonalPlanVersion(Entity):
    __tablename__ = "personal_plan_versions"
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("personal_plans.id"))
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(100))
    goal: Mapped[str] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(30), default="manual_test")
    items: Mapped[list] = mapped_column(JSONB)
    based_content_version: Mapped[int] = mapped_column(Integer)
    based_schedule_version: Mapped[int] = mapped_column(Integer)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("plan_id", "version"),)


class PersonalPlanItem(Entity):
    __tablename__ = "personal_plan_items"
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("personal_plans.id"))
    version_id: Mapped[UUID] = mapped_column(ForeignKey("personal_plan_versions.id"))
    position: Mapped[int] = mapped_column(Integer)
    original_date: Mapped[date] = mapped_column(Date)
    current_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(10))
    target: Mapped[dict | None] = mapped_column(JSONB)
    completed_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("run_sessions.id"))
    __table_args__ = (
        UniqueConstraint("version_id", "position"),
        CheckConstraint("kind IN ('train','rest')"),
    )


class PersonalPlanRequest(Entity):
    __tablename__ = "personal_plan_requests"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    operation: Mapped[str] = mapped_column(String(100))
    request_key: Mapped[UUID]
    body_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSONB)
    __table_args__ = (UniqueConstraint("user_id", "operation", "request_key"),)


class PlanExecution(Entity):
    __tablename__ = "plan_executions"
    plan_item_id: Mapped[UUID] = mapped_column(ForeignKey("personal_plan_items.id"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"))
    result: Mapped[dict] = mapped_column(JSONB)
    __table_args__ = (UniqueConstraint("plan_item_id", "run_id"),)


class PlanShiftEvent(Entity):
    __tablename__ = "plan_shift_events"
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("personal_plans.id"))
    business_date: Mapped[date] = mapped_column(Date)
    result: Mapped[dict] = mapped_column(JSONB)
    __table_args__ = (UniqueConstraint("plan_id", "business_date"),)


class PlanGenerationJob(Entity):
    """Persistent plan generation/adjustment job (DEV-E02).

    Dedicated table: legacy ``analysis_jobs.session_id`` and
    ``model_usage.advice_id`` foreign keys stay untouched. Usage reservation is
    kept on the job row and summed with legacy reservations under the owner
    lock.
    """

    __tablename__ = "plan_generation_jobs"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    plan_id: Mapped[UUID | None] = mapped_column(ForeignKey("personal_plans.id"))
    kind: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(20), default="pending")
    decision: Mapped[str] = mapped_column(String(20), default="pending")
    request_key: Mapped[UUID] = mapped_column()
    request_hash: Mapped[str] = mapped_column(String(64))
    plan_name: Mapped[str] = mapped_column(String(100))
    plan_goal: Mapped[str] = mapped_column(String(500))
    constraints: Mapped[dict] = mapped_column(JSONB)
    base_content_version: Mapped[int] = mapped_column(Integer, default=0)
    base_schedule_version: Mapped[int] = mapped_column(Integer, default=0)
    expected_content_version: Mapped[int] = mapped_column(Integer, default=0)
    expected_schedule_version: Mapped[int] = mapped_column(Integer, default=0)
    feedback_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("run_sessions.id"))
    feedback_source: Mapped[dict | None] = mapped_column(JSONB)
    history_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    context_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    knowledge_sources: Mapped[list | None] = mapped_column(JSONB)
    citations: Mapped[list | None] = mapped_column(JSONB)
    missing_evidence: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence_notice: Mapped[str | None] = mapped_column(String(500))
    retrieval_detail: Mapped[str | None] = mapped_column(String(100))
    draft_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("personal_plan_versions.id")
    )
    result: Mapped[dict | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(String(500))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    model: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str | None] = mapped_column(String(100))
    provider: Mapped[str | None] = mapped_column(String(30))
    failure_code: Mapped[str | None] = mapped_column(String(100))
    failure_message: Mapped[str | None] = mapped_column(String(200))
    business_date: Mapped[date] = mapped_column(Date)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reserved_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reserved_calls: Mapped[int] = mapped_column(Integer, default=1)
    known_usage: Mapped[dict | None] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_token: Mapped[str | None] = mapped_column(String(64))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    __table_args__ = (
        UniqueConstraint(
            "user_id", "kind", "plan_id", "request_key",
            name="uq_plan_generation_request",
        ),
        CheckConstraint(
            "state IN ('pending','processing','ready','failed','accepted',"
            "'rejected','canceled','interrupted')"
        ),
        CheckConstraint("decision IN ('pending','accepted','rejected')"),
        CheckConstraint("kind IN ('generate','adjust')"),
        CheckConstraint("reserved_tokens >= 0"),
        Index("ix_plan_generation_state", "state", "created_at"),
    )


class CampusTaskDraft(Entity):
    __tablename__ = "campus_task_drafts"
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("campus_plans.id"))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("admin_accounts.id"))
    request_key: Mapped[UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    __table_args__ = (UniqueConstraint("plan_id", "request_key"),)


class ManagementMark(Entity):
    __tablename__ = "management_marks"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("run_sessions.id"))
    admin_id: Mapped[UUID] = mapped_column(ForeignKey("admin_accounts.id"))
    version: Mapped[int] = mapped_column(Integer)
    value: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(500))
    request_key: Mapped[UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (
        UniqueConstraint("session_id", "version"),
        UniqueConstraint("session_id", "request_key"),
        CheckConstraint("value IN ('valid','invalid')"),
    )


class KnowledgeDocument(Entity):
    """Immutable knowledge source version. No vector columns (separate task)."""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        UniqueConstraint(
            "source_key", "version", name="uq_knowledge_documents_source_version"
        ),
        CheckConstraint(
            "char_length(source_key) BETWEEN 1 AND 100",
            name="ck_knowledge_documents_source_key_length",
        ),
        CheckConstraint(
            "char_length(version) BETWEEN 1 AND 50",
            name="ck_knowledge_documents_version_length",
        ),
        CheckConstraint(
            "source_url IS NULL OR source_url ~ '^https?://[^[:space:]]+$'",
            name="ck_knowledge_documents_source_url_scheme",
        ),
        CheckConstraint(
            "btrim(body) <> ''",
            name="ck_knowledge_documents_body_not_blank",
        ),
        CheckConstraint("chunk_count > 0", name="ck_knowledge_documents_chunk_count"),
        CheckConstraint(
            "chunk_size BETWEEN 100 AND 4000",
            name="ck_knowledge_documents_chunk_size",
        ),
    )

    source_key: Mapped[str] = mapped_column(String(100))
    version: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    body_sha256: Mapped[str] = mapped_column(String(64))
    chunk_size: Mapped[int] = mapped_column(Integer, default=800)
    chunk_count: Mapped[int] = mapped_column(Integer, default=1)
    chunk_fingerprint: Mapped[str] = mapped_column(String(64))
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class KnowledgeChunk(Entity):
    """Exact, offset-addressable slice of a KnowledgeDocument body."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "ordinal", name="uq_knowledge_chunks_document_ordinal"
        ),
        CheckConstraint("ordinal >= 0", name="ck_knowledge_chunks_ordinal"),
        CheckConstraint(
            "start_offset >= 0 AND end_offset > start_offset",
            name="ck_knowledge_chunks_offsets",
        ),
    )

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)


class EmbeddingProfile(Entity):
    """One embedding model revision and its fixed vector dimensions."""

    __tablename__ = "embedding_profiles"
    __table_args__ = (
        UniqueConstraint(
            "model", "revision", name="uq_embedding_profiles_model_revision"
        ),
        UniqueConstraint(
            "id", "dimensions", name="uq_embedding_profiles_id_dimensions"
        ),
        CheckConstraint(
            "char_length(model) BETWEEN 1 AND 100",
            name="ck_embedding_profiles_model_length",
        ),
        CheckConstraint(
            "char_length(revision) BETWEEN 1 AND 100",
            name="ck_embedding_profiles_revision_length",
        ),
        CheckConstraint(
            "dimensions BETWEEN 1 AND 2000",
            name="ck_embedding_profiles_dimensions",
        ),
    )

    model: Mapped[str] = mapped_column(String(100))
    revision: Mapped[str] = mapped_column(String(100))
    dimensions: Mapped[int] = mapped_column(Integer)


class KnowledgeEmbedding(Entity):
    """Vector for one knowledge chunk under one embedding profile."""

    __tablename__ = "knowledge_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "chunk_id", "profile_id", name="uq_knowledge_embeddings_chunk_profile"
        ),
        ForeignKeyConstraint(
            ["profile_id", "dimensions"],
            ["embedding_profiles.id", "embedding_profiles.dimensions"],
            name="fk_knowledge_embeddings_profile_dimensions",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "dimensions BETWEEN 1 AND 2000",
            name="ck_knowledge_embeddings_dimensions",
        ),
        CheckConstraint(
            "public.vector_dims(embedding) = dimensions",
            name="ck_knowledge_embeddings_vector_dims",
        ),
    )

    chunk_id: Mapped[UUID] = mapped_column(
        ForeignKey("knowledge_chunks.id", ondelete="CASCADE"), index=True
    )
    profile_id: Mapped[UUID] = mapped_column(index=True)
    dimensions: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list[float]] = mapped_column(Vector)
