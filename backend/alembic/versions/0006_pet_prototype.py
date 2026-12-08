"""Add development pet prototype; preserve existing run results."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "pet_prototype"
down_revision = "ab_organization"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade():
    op.add_column("run_sessions", sa.Column("pet_reward", postgresql.JSONB()))
    op.create_table(
        "pet_instances",
        *common(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("stage", sa.String(20), nullable=False),
        sa.Column("stage_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("energy", sa.Integer(), nullable=False),
        sa.Column("rules", postgresql.JSONB(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("stage IN ('egg','youth','adult','archived','expired')"),
        sa.CheckConstraint("energy >= 0"),
    )
    op.create_table(
        "pet_run_rewards",
        *common(),
        sa.Column(
            "run_id",
            sa.Uuid(),
            sa.ForeignKey("run_sessions.id"),
            unique=True,
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("pet_id", sa.Uuid(), sa.ForeignKey("pet_instances.id")),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("rules", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("kind IN ('none','egg','energy')"),
        sa.CheckConstraint("amount >= 0"),
    )
    op.create_table(
        "pet_events",
        *common(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("pet_id", sa.Uuid(), sa.ForeignKey("pet_instances.id")),
        sa.Column("event_key", sa.String(100), unique=True, nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
    )
    for table in ("pet_instances", "pet_run_rewards", "pet_events"):
        op.create_index(f"ix_{table}_user_id", table, ["user_id"])


def downgrade():
    for table in ("pet_events", "pet_run_rewards", "pet_instances"):
        op.drop_table(table)
    op.drop_column("run_sessions", "pet_reward")
