"""Add versioned personal plans without changing existing single-run plans."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "personal_plans"
down_revision = "campus_publish"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def fk(name, target, nullable=False):
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target), nullable=nullable)


def upgrade():
    op.create_table(
        "personal_plans",
        *common(),
        fk("user_id", "users.id"),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("content_version", sa.Integer(), nullable=False),
        sa.Column("schedule_version", sa.Integer(), nullable=False),
        sa.Column("delay_days", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("checked_through", sa.Date()),
        sa.CheckConstraint("status IN ('draft','active','archived')"),
    )
    op.create_table(
        "personal_plan_versions",
        *common(),
        fk("plan_id", "personal_plans.id"),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("goal", sa.String(500), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("items", postgresql.JSONB(), nullable=False),
        sa.Column("based_content_version", sa.Integer(), nullable=False),
        sa.Column("based_schedule_version", sa.Integer(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("plan_id", "version"),
    )
    op.create_table(
        "personal_plan_items",
        *common(),
        fk("plan_id", "personal_plans.id"),
        fk("version_id", "personal_plan_versions.id"),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("original_date", sa.Date(), nullable=False),
        sa.Column("current_date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("target", postgresql.JSONB()),
        fk("completed_run_id", "run_sessions.id", True),
        sa.UniqueConstraint("version_id", "position"),
        sa.CheckConstraint("kind IN ('train','rest')"),
    )
    op.create_table(
        "personal_plan_requests",
        *common(),
        fk("user_id", "users.id"),
        sa.Column("operation", sa.String(100), nullable=False),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("user_id", "operation", "request_key"),
    )
    op.execute("""
        CREATE FUNCTION reject_confirmed_plan_change() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF OLD.confirmed_at IS NOT NULL THEN
                RAISE EXCEPTION 'confirmed personal plan versions are immutable'
                    USING ERRCODE='23514';
            END IF;
            IF TG_OP='DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END; $$;
        CREATE TRIGGER personal_plan_version_immutable BEFORE UPDATE OR DELETE
        ON personal_plan_versions FOR EACH ROW
        EXECUTE FUNCTION reject_confirmed_plan_change();
    """)


def downgrade():
    op.execute("DROP TRIGGER personal_plan_version_immutable ON personal_plan_versions")
    op.execute("DROP FUNCTION reject_confirmed_plan_change()")
    for table in (
        "personal_plan_requests",
        "personal_plan_items",
        "personal_plan_versions",
        "personal_plans",
    ):
        op.drop_table(table)
