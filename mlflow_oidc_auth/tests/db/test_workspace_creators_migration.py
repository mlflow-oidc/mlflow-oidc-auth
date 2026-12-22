"""Workspace creator migration (#539): nobody may create workspaces after an upgrade, and it can be undone.

Runs on SQLite, and on PostgreSQL and MySQL when ``MLFLOW_OIDC_TEST_POSTGRES_URI`` and
``MLFLOW_OIDC_TEST_MYSQL_URI`` are set. SQL Server: ``test_sql_server.py``.
"""

from sqlalchemy import inspect, text

from mlflow_oidc_auth.tests.db.test_phase0_migration import (  # noqa: F401  (fixtures)
    _downgrade,
    _upgrade,
    db_uri,
    engine,
)

PREVIOUS_REVISION = "b2c3d4e5f6a8"
REVISION = "c3d4e5f6a7b9"


def test_off_for_existing_users_and_reversible(engine):
    _upgrade(engine, PREVIOUS_REVISION)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (username, display_name, is_admin, is_service_account, active, managed_by) VALUES ('alice', 'Alice', :f, :f, :t, 'manual')"
            ),
            {"f": False, "t": True},
        )

    for _ in range(2):
        _upgrade(engine, REVISION)
        with engine.connect() as conn:
            assert [bool(row[0]) for row in conn.execute(text("SELECT can_create_workspaces FROM users"))] == [False]
        _downgrade(engine, PREVIOUS_REVISION)
        assert "can_create_workspaces" not in {c["name"] for c in inspect(engine).get_columns("users")}
        with engine.connect() as conn:
            assert conn.execute(text("SELECT username FROM users")).scalar_one() == "alice"
