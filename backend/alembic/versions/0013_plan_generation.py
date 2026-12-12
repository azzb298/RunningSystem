"""Dedicated persistent plan generation/adjustment jobs (DEV-E02)

Revision ID: plan_generation
Revises: rag_vectors
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "plan_generation"
down_revision = "rag_vectors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "plan_generation_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id"), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("personal_plans.id"), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("request_key", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("plan_name", sa.String(100), nullable=False),
        sa.Column("plan_goal", sa.String(500), nullable=False),
        sa.Column("constraints", postgresql.JSONB, nullable=False),
        sa.Column("base_content_version", sa.Integer, nullable=False),
        sa.Column("base_schedule_version", sa.Integer, nullable=False),
        sa.Column("expected_content_version", sa.Integer, nullable=False),
        sa.Column("expected_schedule_version", sa.Integer, nullable=False),
        sa.Column("feedback_run_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("run_sessions.id"), nullable=True),
        sa.Column("feedback_source", postgresql.JSONB, nullable=True),
        sa.Column("history_snapshot", postgresql.JSONB, nullable=True),
        sa.Column("context_snapshot", postgresql.JSONB, nullable=True),
        sa.Column("knowledge_sources", postgresql.JSONB, nullable=True),
        sa.Column("citations", postgresql.JSONB, nullable=True),
        sa.Column("missing_evidence", sa.Boolean, nullable=False),
        sa.Column("evidence_notice", sa.String(500), nullable=True),
        sa.Column("retrieval_detail", sa.String(100), nullable=True),
        sa.Column("draft_version_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("personal_plan_versions.id"), nullable=True),
        sa.Column("result", postgresql.JSONB, nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("before", postgresql.JSONB, nullable=True),
        sa.Column("after", postgresql.JSONB, nullable=True),
        sa.Column("model", sa.String(100), nullable=True),
        sa.Column("prompt_version", sa.String(100), nullable=True),
        sa.Column("provider", sa.String(30), nullable=True),
        sa.Column("failure_code", sa.String(100), nullable=True),
        sa.Column("failure_message", sa.String(200), nullable=True),
        sa.Column("business_date", sa.Date, nullable=False),
        sa.Column("output_tokens", sa.Integer, nullable=False),
        sa.Column("reserved_tokens", sa.Integer, nullable=False),
        sa.Column("reserved_calls", sa.Integer, nullable=False),
        sa.Column("known_usage", postgresql.JSONB, nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_token", sa.String(64), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "user_id", "kind", "plan_id", "request_key",
            name="uq_plan_generation_request",
        ),
        sa.CheckConstraint(
            "state IN ('pending','processing','ready','failed','accepted',"
            "'rejected','canceled','interrupted')",
            name="ck_plan_generation_state",
        ),
        sa.CheckConstraint(
            "decision IN ('pending','accepted','rejected')",
            name="ck_plan_generation_decision",
        ),
        sa.CheckConstraint(
            "kind IN ('generate','adjust')", name="ck_plan_generation_kind"
        ),
        sa.CheckConstraint(
            "reserved_tokens >= 0",
            name="ck_plan_generation_reserved",
        ),
    )
    op.create_index(
        "ix_plan_generation_jobs_user_id", "plan_generation_jobs", ["user_id"]
    )
    op.create_index(
        "ix_plan_generation_state", "plan_generation_jobs", ["state", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_plan_generation_state", table_name="plan_generation_jobs")
    op.drop_index("ix_plan_generation_jobs_user_id", table_name="plan_generation_jobs")
    op.drop_table("plan_generation_jobs")
