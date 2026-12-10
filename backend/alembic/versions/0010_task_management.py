"""Task scopes, append-only drafts and management marks."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "task_management"
down_revision = "plan_settlement"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade():
    op.add_column("campus_plan_versions", sa.Column("scope", JSONB()))
    op.create_table(
        "campus_task_drafts",
        *common(),
        sa.Column(
            "plan_id", sa.Uuid(), sa.ForeignKey("campus_plans.id"), nullable=False
        ),
        sa.Column(
            "created_by", sa.Uuid(), sa.ForeignKey("admin_accounts.id"), nullable=False
        ),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.UniqueConstraint("plan_id", "request_key"),
    )
    op.create_table(
        "management_marks",
        *common(),
        sa.Column(
            "session_id", sa.Uuid(), sa.ForeignKey("run_sessions.id"), nullable=False
        ),
        sa.Column(
            "admin_id", sa.Uuid(), sa.ForeignKey("admin_accounts.id"), nullable=False
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("value", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("session_id", "version"),
        sa.UniqueConstraint("session_id", "request_key"),
        sa.CheckConstraint("value IN ('valid','invalid')"),
    )
    op.execute("""CREATE FUNCTION reject_management_history_change()
      RETURNS trigger AS $$
      BEGIN RAISE EXCEPTION 'Management and draft history is immutable'
      USING ERRCODE='23514'; END;
      $$ LANGUAGE plpgsql""")
    for table in ("management_marks", "campus_task_drafts"):
        op.execute(
            f"CREATE TRIGGER immutable_{table} BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_management_history_change()"
        )


def downgrade():
    op.drop_table("management_marks")
    op.drop_table("campus_task_drafts")
    op.execute("DROP FUNCTION reject_management_history_change()")
    op.drop_column("campus_plan_versions", "scope")
