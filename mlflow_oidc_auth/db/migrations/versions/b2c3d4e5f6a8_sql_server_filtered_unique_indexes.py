"""filter the unique indexes on optional columns on SQL Server

Revision ID: b2c3d4e5f6a8
Revises: a1b2c3d4e5f7
Create Date: 2026-12-21 12:00:00.000000

Three unique indexes cover an optional column and mean "unique when present":
``users.external_id``, ``groups.external_id`` and ``user_tokens.token_prefix``. SQLite, PostgreSQL
and MySQL allow repeated NULLs in a unique index. SQL Server holds NULLs equal, so there a second
user, group or token without a value was refused (#544). This rebuilds the three indexes there with
``WHERE <column> IS NOT NULL``.

Does nothing on any other backend.

Downgrade restores the unfiltered indexes on SQL Server. It fails there if more than one row has no
value, which is any database with two users: the previous release cannot hold those rows. The
failure leaves the database as it was, since SQL Server rolls back the revision's DDL.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "b2c3d4e5f6a8"
down_revision = "a1b2c3d4e5f7"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_users_external_id", "users", "external_id"),
    ("ix_groups_external_id", "groups", "external_id"),
    ("ix_user_tokens_token_prefix", "user_tokens", "token_prefix"),
)


def _rebuild(filtered: bool) -> None:
    if op.get_bind().dialect.name != "mssql":
        return
    for name, table, column in INDEXES:
        op.drop_index(name, table_name=table)
        options = {"mssql_where": sa.text(f"{column} IS NOT NULL")} if filtered else {}
        op.create_index(name, table, [column], unique=True, **options)


def upgrade() -> None:
    _rebuild(filtered=True)


def downgrade() -> None:
    _rebuild(filtered=False)
