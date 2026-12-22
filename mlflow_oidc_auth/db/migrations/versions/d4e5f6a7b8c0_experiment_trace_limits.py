"""a limit on the traces of an experiment grant

Revision ID: d4e5f6a7b8c0
Revises: c3d4e5f6a7b9
Create Date: 2026-12-22 18:00:00.000000

A grant on an experiment can also limit what it allows on the experiment's traces (#553):
``traces_permission`` on the four experiment grant tables. Every existing grant gets ``INHERIT``
(traces follow the experiment), so an upgrade changes nobody's access. The database default writes
the same for a grant made by a server still on the previous version.

Downgrade: the previous version does not know the limit and would show the traces again, so every
grant with a limit first becomes ``NO_PERMISSIONS``. Access is lost, never gained. A ``MANAGE``
grant keeps its level: a limit never applied to it.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d4e5f6a7b8c0"
down_revision = "c3d4e5f6a7b9"
branch_labels = None
depends_on = None

_TABLES = (
    "experiment_permissions",
    "experiment_group_permissions",
    "experiment_regex_permissions",
    "experiment_group_regex_permissions",
)


def upgrade() -> None:
    for table in _TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.add_column(sa.Column("traces_permission", sa.String(32), nullable=False, server_default="INHERIT"))


def downgrade() -> None:
    conn = op.get_bind()
    for table in _TABLES:
        grants = sa.table(table, sa.column("id", sa.Integer), sa.column("permission", sa.String), sa.column("traces_permission", sa.String))
        # Compared here, not in SQL: a database that ignores case would take "inherit", which gives no
        # traces, for "INHERIT".
        rows = conn.execute(sa.select(grants.c.id, grants.c.permission, grants.c.traces_permission)).all()
        limited = [row_id for row_id, permission, traces in rows if traces != "INHERIT" and permission != "MANAGE"]
        for start in range(0, len(limited), 500):
            conn.execute(grants.update().where(grants.c.id.in_(limited[start : start + 500])).values(permission="NO_PERMISSIONS"))
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_column("traces_permission", mssql_drop_default=True)
