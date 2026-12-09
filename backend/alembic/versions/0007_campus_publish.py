"""Add optional request identity to immutable campus plan publications."""

import sqlalchemy as sa

from alembic import op

revision = "campus_publish"
down_revision = "pet_prototype"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("campus_plan_versions", sa.Column("request_key", sa.String(100)))
    op.add_column("campus_plan_versions", sa.Column("request_hash", sa.String(64)))
    op.create_unique_constraint(
        "uq_campus_publish_key", "campus_plan_versions", ["plan_id", "request_key"]
    )


def downgrade():
    op.drop_constraint("uq_campus_publish_key", "campus_plan_versions", type_="unique")
    op.drop_column("campus_plan_versions", "request_hash")
    op.drop_column("campus_plan_versions", "request_key")
