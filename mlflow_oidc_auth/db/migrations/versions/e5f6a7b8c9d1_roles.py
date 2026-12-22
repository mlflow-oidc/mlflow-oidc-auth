"""roles

Revision ID: e5f6a7b8c9d1
Revises: d4e5f6a7b8c0
Create Date: 2026-12-22 22:00:00.000000

Named, reusable sets of pattern grants that administrators give to users and groups (issue #553).
Only adds three empty tables, so an upgrade changes nobody's access.

Downgrade drops them: holders lose what their roles granted. A role can also be what kept its holders
to less (``NO_PERMISSIONS``, a limit on traces, or a level below the one their workspace gives them),
so every role with such a grant is named in the log.
"""

import sqlalchemy as sa
from alembic import op

from mlflow_oidc_auth.logger import get_logger

logger = get_logger()

# revision identifiers, used by Alembic.
revision = "e5f6a7b8c9d1"
down_revision = "d4e5f6a7b8c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "roles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=True),
        sa.Column("workspace", sa.String(length=63), nullable=False),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", "workspace", name="uq_roles_name_ws"),
    )
    op.create_table(
        "role_grants",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("regex", sa.String(length=255), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("permission", sa.String(length=255), nullable=False),
        sa.Column("traces_permission", sa.String(length=32), nullable=False, server_default="INHERIT"),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], name="fk_role_grants_role_id"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role_id", "resource_type", "regex", name="uq_role_grants_pattern"),
    )
    op.create_table(
        "role_assignments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("group_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], name="fk_role_assignments_role_id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_role_assignments_user_id"),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], name="fk_role_assignments_group_id"),
        sa.CheckConstraint("(user_id IS NULL AND group_id IS NOT NULL) OR (user_id IS NOT NULL AND group_id IS NULL)", name="ck_role_assignments_one_holder"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_role_assignments_role_id", "role_assignments", ["role_id"])
    # Filtered on SQL Server, which treats NULLs as equal in a unique index.
    op.create_index("uq_role_assignments_user", "role_assignments", ["user_id", "role_id"], unique=True, mssql_where=sa.text("user_id IS NOT NULL"))
    op.create_index("uq_role_assignments_group", "role_assignments", ["group_id", "role_id"], unique=True, mssql_where=sa.text("group_id IS NOT NULL"))


def downgrade() -> None:
    roles = sa.table("roles", sa.column("id", sa.Integer), sa.column("name", sa.String), sa.column("workspace", sa.String))
    grants = sa.table("role_grants", sa.column("role_id", sa.Integer), sa.column("permission", sa.String), sa.column("traces_permission", sa.String))
    rows = op.get_bind().execute(
        sa.select(roles.c.name, roles.c.workspace, grants.c.permission, grants.c.traces_permission).join(grants, grants.c.role_id == roles.c.id)
    )
    # Everything but a full grant can be a limit: a matching pattern is used instead of a broader source.
    limiting = sorted({(name, ws) for name, ws, permission, traces in rows if permission != "MANAGE" or traces != "INHERIT"})
    for name, workspace in limiting:
        logger.warning("roles downgrade: role %r (workspace %r) is gone; holders it kept to less than another source gives may gain access", name, workspace)
    op.drop_table("role_assignments")
    op.drop_table("role_grants")
    op.drop_table("roles")
