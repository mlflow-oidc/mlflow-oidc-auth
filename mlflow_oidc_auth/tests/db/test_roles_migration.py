"""Roles migration (#553): upgrades add empty tables, downgrades name the roles that could limit access.

Runs on SQLite, and on PostgreSQL and MySQL when ``MLFLOW_OIDC_TEST_POSTGRES_URI`` and
``MLFLOW_OIDC_TEST_MYSQL_URI`` are set. SQL Server: ``test_sql_server.py`` migrates to the head and back.
"""

import logging

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError

from mlflow_oidc_auth.tests.db.test_phase0_migration import (  # noqa: F401  (fixtures)
    _downgrade,
    _upgrade,
    db_uri,
    engine,
)

PREVIOUS_REVISION = "d4e5f6a7b8c0"
REVISION = "e5f6a7b8c9d1"
TABLES = {"roles", "role_grants", "role_assignments"}


def _role(conn, name):
    conn.execute(
        text("INSERT INTO roles (name, workspace, created_at, updated_at) VALUES (:n, '*', :t, :t)"),
        {"n": name, "t": "2026-12-22 00:00:00"},
    )
    return conn.execute(text("SELECT id FROM roles WHERE name = :n"), {"n": name}).scalar_one()


def _grant(conn, role_id, permission, traces="INHERIT"):
    conn.execute(
        text("INSERT INTO role_grants (role_id, resource_type, regex, priority, permission, traces_permission) VALUES (:r, 'experiment', :x, 1, :p, :t)"),
        {"r": role_id, "x": f"{permission}-{traces}", "p": permission, "t": traces},
    )


def test_upgrade_and_downgrade(engine, caplog):  # noqa: F811
    _upgrade(engine, PREVIOUS_REVISION)
    before = set(inspect(engine).get_table_names())

    _upgrade(engine, REVISION)
    assert set(inspect(engine).get_table_names()) == before | TABLES
    groups = "`groups`" if engine.dialect.name == "mysql" else "groups"
    with engine.begin() as conn:
        conn.execute(text(f"INSERT INTO {groups} (group_name, managed_by) VALUES ('a', 'manual')"))
        group_id = conn.execute(text(f"SELECT id FROM {groups} WHERE group_name = 'a'")).scalar_one()
        plain, blocking, limiting = (_role(conn, name) for name in ("plain", "blocking", "limiting"))
        _grant(conn, _role(conn, "reading"), "READ")
        _grant(conn, plain, "MANAGE")
        _grant(conn, blocking, "NO_PERMISSIONS")
        _grant(conn, limiting, "EDIT", "READ")
        conn.execute(text("INSERT INTO role_assignments (role_id, group_id) VALUES (:r, :g)"), {"r": plain, "g": group_id})
        conn.execute(text("INSERT INTO role_assignments (role_id, group_id) VALUES (:r, :g)"), {"r": blocking, "g": group_id})
    # Nobody holds a role twice, and an assignment always has a holder.
    for values in ({"r": plain, "g": group_id}, {"r": limiting, "g": None}):
        with pytest.raises((IntegrityError, OperationalError)), engine.begin() as conn:
            conn.execute(text("INSERT INTO role_assignments (role_id, group_id) VALUES (:r, :g)"), values)

    with caplog.at_level(logging.WARNING):
        logging.getLogger("uvicorn").addHandler(caplog.handler)
        try:
            _downgrade(engine, PREVIOUS_REVISION)
        finally:
            logging.getLogger("uvicorn").removeHandler(caplog.handler)
    assert set(inspect(engine).get_table_names()) == before
    assert all(f"'{name}'" in caplog.text for name in ("blocking", "limiting", "reading")) and "'plain'" not in caplog.text
    _upgrade(engine, REVISION)
