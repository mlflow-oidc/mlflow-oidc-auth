"""The auth database on SQL Server (#544).

The behaviour is tested on every backend: SQLite always, SQL Server when
``MLFLOW_OIDC_TEST_MSSQL_URI`` names a test database (CI sets it), for example::

    MLFLOW_OIDC_TEST_MSSQL_URI=mssql+pymssql://sa:<password>@127.0.0.1:1433/mlflow_oidc_test \\
        pytest mlflow_oidc_auth/tests/db/test_sql_server.py

Without a server the SQL Server cases skip; the statements sent to it are still checked, by
compiling them for its dialect.
"""

import os
import time
from datetime import datetime, timedelta, timezone

import pytest
from alembic.script import ScriptDirectory
from mlflow.exceptions import MlflowException
from sqlalchemy import MetaData, create_engine, inspect, text
from sqlalchemy.dialects import mssql, mysql, postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from mlflow_oidc_auth.db.models import SqlGroup, SqlUser
from mlflow_oidc_auth.db.models.user_token import SqlUserToken
from mlflow_oidc_auth.db.utils import _get_alembic_config
from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore
from mlflow_oidc_auth.tests.db.test_phase0_migration import _downgrade, _sqlite_uri, _upgrade

MSSQL_URI = os.environ.get("MLFLOW_OIDC_TEST_MSSQL_URI")
REVISION = "b2c3d4e5f6a8"
PREVIOUS_REVISION = "a1b2c3d4e5f7"
INDEXES = {"ix_users_external_id": SqlUser, "ix_groups_external_id": SqlGroup, "ix_user_tokens_token_prefix": SqlUserToken}


def _empty_sql_server(uri: str) -> None:
    """Drop every table. Refuses a database whose name does not mark it as a test one."""
    engine = create_engine(uri)
    try:
        if "test" not in (engine.url.database or "").lower():
            pytest.fail(f"refusing to empty database {engine.url.database!r}: use a database named for tests")
        metadata = MetaData()
        metadata.reflect(engine)
        metadata.drop_all(engine)
    finally:
        engine.dispose()


@pytest.fixture(params=["sqlite", "mssql"])
def uri(request, tmp_path):
    if request.param == "sqlite":
        yield _sqlite_uri(tmp_path)
        return
    if not MSSQL_URI:
        pytest.skip("MLFLOW_OIDC_TEST_MSSQL_URI is not set")
    _empty_sql_server(MSSQL_URI)
    yield MSSQL_URI
    _empty_sql_server(MSSQL_URI)


@pytest.fixture
def engine(uri):
    eng = create_engine(uri)
    yield eng
    eng.dispose()


@pytest.fixture
def store(uri):
    s = SqlAlchemyStore()
    s.init_db(uri)
    yield s
    s.engine.dispose()


def _in_a_day() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=1)


def _index(model, name: str):
    return next(index for index in model.__table__.indexes if index.name == name)


@pytest.mark.parametrize("name", INDEXES)
def test_only_sql_server_filters_the_unique_index(name):
    index = _index(INDEXES[name], name)
    assert "IS NOT NULL" in str(CreateIndex(index).compile(dialect=mssql.dialect()))
    for dialect in (sqlite, postgresql, mysql):
        assert "WHERE" not in str(CreateIndex(index).compile(dialect=dialect.dialect()))


def test_no_other_unique_index_covers_an_optional_column_unfiltered():
    """A new one would let SQL Server hold a single row without a value, as these three did."""
    from mlflow_oidc_auth.db.models._base import Base

    for table in Base.metadata.tables.values():
        for index in table.indexes:
            if index.unique and any(column.nullable for column in index.columns):
                assert "IS NOT NULL" in str(CreateIndex(index).compile(dialect=mssql.dialect())), index.name


def test_the_token_lock_does_not_write_the_identity_column(tmp_path):
    """SQL Server refuses any UPDATE of an identity column, even to its own value."""
    from sqlalchemy import event

    s = SqlAlchemyStore()
    s.init_db(_sqlite_uri(tmp_path))
    s.create_user("alice", "Alice")
    updates = []
    event.listen(
        s.engine, "before_cursor_execute", lambda c, cur, statement, *rest: updates.append(statement) if statement.startswith("UPDATE users") else None
    )
    s.create_user_token("alice", "laptop", _in_a_day(), "alice")
    assert updates, "the row is locked by a write"
    assert all("SET id=" not in statement and ", id=" not in statement for statement in updates), updates
    s.engine.dispose()


def test_every_row_lock_reaches_sql_server(tmp_path):
    """SQLAlchemy drops FOR UPDATE for SQL Server without a word, so the lock has to be a hint."""
    from mlflow_oidc_auth.repository.user import active_admin_ids_query

    s = SqlAlchemyStore()
    s.init_db(_sqlite_uri(tmp_path))
    with s.ManagedSessionMaker() as session:
        statement = active_admin_ids_query(session).statement
        assert "WITH (UPDLOCK, ROWLOCK)" in str(statement.compile(dialect=mssql.dialect()))
        assert "FOR UPDATE" in str(statement.compile(dialect=postgresql.dialect()))
        assert "UPDLOCK" not in str(statement.compile(dialect=postgresql.dialect()))
        assert "UPDLOCK" not in str(statement.compile(dialect=sqlite.dialect()))
    s.engine.dispose()


def test_no_query_locks_rows_without_the_shared_helper():
    from pathlib import Path

    import mlflow_oidc_auth

    root = Path(mlflow_oidc_auth.__file__).parent
    direct = [p.relative_to(root).as_posix() for p in root.rglob("*.py") if "tests" not in p.relative_to(root).parts and ".with_for_update(" in p.read_text()]
    assert direct == ["repository/row_locks.py"]


def test_no_query_tests_a_boolean_with_is():
    """``column.is_(True)`` compiles to ``IS 1``, which SQL Server rejects; ``== true()`` works everywhere."""
    import re
    from pathlib import Path

    import mlflow_oidc_auth

    root = Path(mlflow_oidc_auth.__file__).parent
    pattern = re.compile(r"\.(is_|is_not|isnot)\((True|False)\)")
    assert [p.name for p in root.rglob("*.py") if "tests" not in p.relative_to(root).parts and pattern.search(p.read_text())] == []


def test_admins_are_demoted_and_deactivated_but_never_the_last_one(store):
    for name in ("alice", "bob", "carol"):
        store.create_user(name, name.title(), is_admin=True)
    store.update_user("alice", is_admin=False)
    store.update_user("bob", active=False)
    with pytest.raises(MlflowException):
        store.update_user("carol", is_admin=False)
    with pytest.raises(MlflowException):
        store.update_user("carol", active=False)


def test_groups_grants_and_rules_are_read_and_written(store):
    store.create_user("alice", "Alice")
    store.create_user("svc", "Service", is_service_account=True)
    store.populate_groups(["team"])
    store.set_user_groups("alice", ["team"])
    store.create_experiment_permission("1", "alice", "EDIT")
    store.create_group_experiment_permission("team", "1", "READ")
    assert store.get_groups_for_user("alice") == ["team"]
    assert [d["username"] for d in store.get_group_detail("team")["members"]] == ["alice"]
    assert store.list_workspace_group_rules(enabled_only=True) == []
    store.delete_user("alice")
    assert store.list_usernames() == []


def test_a_second_writer_waits_for_the_admin_lock(store):
    """Two admins removing each other at once must not both succeed."""
    import threading

    from mlflow_oidc_auth.repository.user import active_admin_ids_for_update

    if store.engine.dialect.name == "sqlite":
        pytest.skip("SQLite has no row locks; its write lock serialises writers")
    store.create_user("alice", "Alice", is_admin=True)
    store.create_user("bob", "Bob", is_admin=True)
    entered, second_read = threading.Event(), threading.Event()

    def second():
        with store.ManagedSessionMaker(read_only=False) as session:
            entered.set()
            active_admin_ids_for_update(session)
            second_read.set()

    waiter = threading.Thread(target=second)
    with store.ManagedSessionMaker(read_only=False) as session:
        active_admin_ids_for_update(session)
        waiter.start()
        assert entered.wait(10)
        assert not second_read.wait(1.5), "the second transaction read the rows while the first held them"
    assert second_read.wait(10)
    waiter.join(10)


def test_waiting_for_another_replicas_refresh_is_bounded(store):
    """The lock has a deadline, and the connection does not keep it when it goes back to the pool."""
    if store.engine.dialect.name != "mssql":
        pytest.skip("SQLite has no row locks")
    store.create_user("alice", "Alice")
    session_id = store.auth_session_repo.create("alice", expires_at=_in_a_day())
    with store.engine.connect() as other_replica:
        other_replica.execute(text("UPDATE auth_sessions SET provider_id = provider_id"))
        started = time.monotonic()
        with pytest.raises(Exception, match="[Ll]ock request time out"):
            with store.auth_session_repo.refresh_guard(session_id, timeout=1):
                pass
        assert time.monotonic() - started < 10
        other_replica.rollback()
    with store.auth_session_repo.refresh_guard(session_id, timeout=1) as guard:
        assert guard is not None
    connections = [store.engine.connect() for _ in range(3)]
    try:
        assert {c.execute(text("SELECT @@LOCK_TIMEOUT")).scalar() for c in connections} == {-1}
    finally:
        for c in connections:
            c.close()


def test_revision_follows_the_previous_head_and_is_the_only_head(tmp_path):
    script = ScriptDirectory.from_config(_get_alembic_config(_sqlite_uri(tmp_path)))
    assert script.get_revision(REVISION).down_revision == PREVIOUS_REVISION
    assert script.get_heads() == [REVISION]


def test_users_groups_and_tokens_without_the_optional_value(store):
    for name in ("alice", "bob", "carol"):
        store.create_user(name, name.title())
    store.populate_groups(["g1", "g2", "g3"])
    assert sorted(store.list_usernames()) == ["alice", "bob", "carol"]


def test_external_ids_stay_unique_when_present(store):
    store.create_user("alice", "Alice")
    store.create_user("bob", "Bob")
    with store.engine.begin() as conn:
        conn.execute(text("UPDATE users SET external_id = 'x' WHERE username = 'alice'"))
    with pytest.raises(IntegrityError), store.engine.begin() as conn:
        conn.execute(text("UPDATE users SET external_id = 'x' WHERE username = 'bob'"))


def test_tokens_are_issued_replaced_and_checked(store):
    store.create_user("alice", "Alice")
    _, first = store.create_user_token("alice", "laptop", _in_a_day(), "alice")
    _, second = store.create_user_token("alice", "ci", _in_a_day(), "alice")
    assert first != second
    assert store.authenticate_user("alice", first) and store.authenticate_user("alice", second)
    assert not store.authenticate_user("alice", first + "x")


def test_downgrade_keeps_the_indexes_unique_and_upgrading_again_works(engine):
    _upgrade(engine, "head")
    _downgrade(engine, PREVIOUS_REVISION)
    names = {i["name"]: i for table in ("users", "groups", "user_tokens") for i in inspect(engine).get_indexes(table)}
    assert all(names[name]["unique"] for name in INDEXES)
    _upgrade(engine, "head")


def test_two_users_need_the_filtered_index_on_sql_server(engine):
    """The bug, and that the migration is what fixes it."""
    insert = text("INSERT INTO users (username, display_name, is_admin, is_service_account, active, managed_by) VALUES (:n, :n, :f, :f, :t, 'manual')")

    def add(name):
        with engine.begin() as conn:
            conn.execute(insert, {"n": name, "f": False, "t": True})

    _upgrade(engine, PREVIOUS_REVISION)
    add("alice")
    if engine.dialect.name == "mssql":
        with pytest.raises(IntegrityError):
            add("bob")
    _upgrade(engine, "head")
    add("bob")
    add("carol")
