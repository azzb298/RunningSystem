"""Persist personal executions and idempotent daily schedule events."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "plan_settlement"
down_revision = "personal_plans"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade():
    op.add_column("run_sessions", sa.Column("personal_result", postgresql.JSONB()))
    op.create_table(
        "plan_executions",
        *common(),
        sa.Column(
            "plan_item_id",
            sa.Uuid(),
            sa.ForeignKey("personal_plan_items.id"),
            nullable=False,
        ),
        sa.Column(
            "run_id", sa.Uuid(), sa.ForeignKey("run_sessions.id"), nullable=False
        ),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("plan_item_id", "run_id"),
    )
    op.create_table(
        "plan_shift_events",
        *common(),
        sa.Column(
            "plan_id", sa.Uuid(), sa.ForeignKey("personal_plans.id"), nullable=False
        ),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("plan_id", "business_date"),
    )


def downgrade():
    op.drop_table("plan_shift_events")
    op.drop_table("plan_executions")
    op.drop_column("run_sessions", "personal_result")
