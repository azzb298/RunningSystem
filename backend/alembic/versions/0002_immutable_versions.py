"""Enforce immutable published campus plan versions inside PostgreSQL."""

from alembic import op

revision = "m1_immutable"
down_revision = "c578a565dd96"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION reject_plan_version_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'published plan versions are immutable'
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER campus_plan_version_immutable
        BEFORE UPDATE OR DELETE ON campus_plan_versions
        FOR EACH ROW EXECUTE FUNCTION reject_plan_version_change();
    """)


def downgrade():
    op.execute("DROP TRIGGER campus_plan_version_immutable ON campus_plan_versions")
    op.execute("DROP FUNCTION reject_plan_version_change()")
