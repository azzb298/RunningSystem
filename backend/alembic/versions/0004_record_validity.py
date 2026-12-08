"""A/B record validity; additive migration, preserve all legacy decisions."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ab_record_validity"
down_revision = "bdffa9fe3d03"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "run_sessions", sa.Column("validity", postgresql.JSONB(), nullable=True)
    )
    op.create_index(
        "ix_runs_user_started", "run_sessions", ["user_id", "started_at", "id"]
    )


def downgrade():
    # Explicit downgrade removes only the new projection; raw points/audits remain.
    op.drop_index("ix_runs_user_started", table_name="run_sessions")
    op.drop_column("run_sessions", "validity")
