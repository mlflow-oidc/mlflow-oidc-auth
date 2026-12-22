"""Trace limit migration (#553): an upgrade changes no grant, and a downgrade never gives access back.

Runs on SQLite, and on PostgreSQL and MySQL when ``MLFLOW_OIDC_TEST_POSTGRES_URI`` and
``MLFLOW_OIDC_TEST_MYSQL_URI`` are set. SQL Server: ``test_sql_server.py`` migrates to the head and back.
"""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from mlflow_oidc_auth.tests.db.test_phase0_migration import (  # noqa: F401  (fixtures)
    _downgrade,
    _upgrade,
    db_uri,
    engine,
)

PREVIOUS_REVISION = "c3d4e5f6a7b9"
REVISION = "d4e5f6a7b8c0"
TABLES = {
    "experiment_permissions": ("experiment_id", "user_id"),
    "experiment_group_permissions": ("experiment_id", "group_id"),
    "experiment_regex_permissions": ("regex", "user_id"),
    "experiment_group_regex_permissions": ("regex", "group_id"),
}


def _insert(conn, table, resource, permission):
    key, holder = TABLES[table]
    owner = conn.execute(
        text(
            "SELECT id FROM users" if holder == "user_id" else "SELECT MIN(id) FROM groups" if conn.dialect.name != "mysql" else "SELECT MIN(id) FROM `groups`"
        )
    ).scalar_one()
    extra, value = (", priority", ", 1") if key == "regex" else ("", "")
    conn.execute(text(f"INSERT INTO {table} ({key}, {holder}, permission{extra}) VALUES (:r, :o, :p{value})"), {"r": resource, "o": owner, "p": permission})


def _grants(conn, table, column="permission"):
    key = TABLES[table][0]
    return dict(conn.execute(text(f"SELECT {key}, {column} FROM {table}")).all())


def test_upgrade_changes_nothing_and_downgrade_never_widens(engine):  # noqa: F811
    _upgrade(engine, PREVIOUS_REVISION)
    groups = "`groups`" if engine.dialect.name == "mysql" else "groups"
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (username, display_name, is_admin, is_service_account, active, managed_by) VALUES ('alice', 'Alice', :f, :f, :t, 'manual')"
            ),
            {"f": False, "t": True},
        )
        conn.execute(text(f"INSERT INTO {groups} (group_name, managed_by) VALUES ('a', 'manual')"))
        for table in TABLES:
            for resource, permission in (("1", "READ"), ("2", "EDIT"), ("3", "MANAGE"), ("5", "EDIT")):
                _insert(conn, table, resource, permission)
    constraints = {table: {c["name"] for c in inspect(engine).get_unique_constraints(table)} for table in TABLES}

    _upgrade(engine, REVISION)
    with engine.begin() as conn:
        for table in TABLES:
            _insert(conn, table, "4", "EDIT")  # as a server still on the previous version writes it
            assert set(_grants(conn, table, "traces_permission").values()) == {"INHERIT"}
            assert _grants(conn, table) == {"1": "READ", "2": "EDIT", "3": "MANAGE", "4": "EDIT", "5": "EDIT"}
            key = TABLES[table][0]
            for resource, limit in (("1", "NO_PERMISSIONS"), ("2", "READ"), ("3", "NO_PERMISSIONS"), ("5", "inherit")):
                conn.execute(text(f"UPDATE {table} SET traces_permission = :t WHERE {key} = :r"), {"t": limit, "r": resource})
    for table in TABLES:
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(f"UPDATE {table} SET traces_permission = NULL"))

    _downgrade(engine, PREVIOUS_REVISION)
    with engine.connect() as conn:
        for table in TABLES:
            assert _grants(conn, table) == {"1": "NO_PERMISSIONS", "2": "NO_PERMISSIONS", "3": "MANAGE", "4": "EDIT", "5": "NO_PERMISSIONS"}
            assert "traces_permission" not in {c["name"] for c in inspect(engine).get_columns(table)}
    assert constraints == {table: {c["name"] for c in inspect(engine).get_unique_constraints(table)} for table in TABLES}
    _upgrade(engine, REVISION)
