"""Minimal course scope and one-use invitations, without changing old accounts."""

import sqlalchemy as sa

from alembic import op

revision = "ab_organization"
down_revision = "ab_record_validity"
branch_labels = None
depends_on = None


def role_constraint(expression):
    for c in sa.inspect(op.get_bind()).get_check_constraints("admin_accounts"):
        if "role" in c["sqltext"]:
            op.drop_constraint(c["name"], "admin_accounts", type_="check")
    op.create_check_constraint("ck_admin_role", "admin_accounts", expression)


def upgrade():
    role_constraint("role IN ('teacher','school','school_super','platform')")
    op.create_table(
        "courses",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("school_id", sa.Uuid(), sa.ForeignKey("schools.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("class_name", sa.String(100), nullable=False),
    )
    op.create_table(
        "course_teachers",
        sa.Column(
            "course_id", sa.Uuid(), sa.ForeignKey("courses.id"), primary_key=True
        ),
        sa.Column(
            "admin_id", sa.Uuid(), sa.ForeignKey("admin_accounts.id"), primary_key=True
        ),
    )
    op.create_table(
        "course_students",
        sa.Column(
            "course_id", sa.Uuid(), sa.ForeignKey("courses.id"), primary_key=True
        ),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "course_invitations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("course_id", sa.Uuid(), sa.ForeignKey("courses.id"), nullable=False),
        sa.Column(
            "created_by", sa.Uuid(), sa.ForeignKey("admin_accounts.id"), nullable=False
        ),
        sa.Column("token_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_by", sa.Uuid(), sa.ForeignKey("users.id")),
    )


def downgrade():
    bind = op.get_bind()
    if bind.scalar(
        sa.text(
            "SELECT count(*) FROM admin_accounts "
            "WHERE role IN ('teacher','school_super')"
        )
    ):
        raise RuntimeError(
            "Export/migrate new role accounts before downgrade; "
            "roles will not be silently changed"
        )
    for name in ("course_invitations", "course_students", "course_teachers", "courses"):
        op.drop_table(name)
    role_constraint("role IN ('school','platform')")
