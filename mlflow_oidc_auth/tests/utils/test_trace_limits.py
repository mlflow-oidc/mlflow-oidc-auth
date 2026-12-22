"""The trace level of an experiment decision (issue #553): narrowed by a grant's limit, else the permission.

Real store throughout. Nothing sets a limit through the API yet, so the tests write the column.
"""

import itertools

import pytest
from sqlalchemy import text

import mlflow_oidc_auth.store as store_module
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.permissions import ALL_PERMISSIONS, compare_permissions, grant_trace_level, intersect_permissions
from mlflow_oidc_auth.utils import permissions
from mlflow_oidc_auth.utils.grant_context import EXPERIMENT, load_grant_context, resolve

ALICE = "alice@example.com"
NONE = "NO_PERMISSIONS"
TABLES = {
    "user": "experiment_permissions",
    "group": "experiment_group_permissions",
    "regex": "experiment_regex_permissions",
    "group-regex": "experiment_group_regex_permissions",
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", NONE)
    monkeypatch.setattr(config, "PERMISSION_SOURCE_ORDER", ["user", "group", "regex", "group-regex"])
    s = SqlAlchemyStore()
    s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    s.create_user(ALICE, "Alice")
    s.populate_groups(["a", "b", "elsewhere"])
    s.set_user_groups(ALICE, ["a", "b"])
    previous = object.__getattribute__(store_module.store, "_instance")
    object.__setattr__(store_module.store, "_instance", s)
    permissions.flush_permission_cache()
    yield s
    permissions.flush_permission_cache()
    object.__setattr__(store_module.store, "_instance", previous)
    s.engine.dispose()


def _grant(store, source, permission, traces="INHERIT", holder="a", priority=1, pattern="churn.*"):
    if source == "user":
        store.create_experiment_permission("7", ALICE, permission)
    elif source == "group":
        store.create_group_experiment_permission(holder, "7", permission)
    elif source == "regex":
        store.create_experiment_regex_permission(pattern, priority, permission, ALICE)
    else:
        store.create_group_experiment_regex_permission(holder, pattern, priority, permission)
    with store.engine.begin() as conn:
        table = TABLES[source]
        conn.execute(text(f"UPDATE {table} SET traces_permission = :t WHERE id = (SELECT MAX(id) FROM {table})"), {"t": traces})
    permissions.flush_permission_cache()


def _decide(bulk=False):
    result = resolve(load_grant_context(ALICE, bulk=bulk), EXPERIMENT, "7", name="churn")
    return result.permission.name, result.trace_permission.name


def _both(store):
    single, bulk = _decide(), _decide(bulk=True)
    assert single == bulk, "a list and a single check disagree"
    return single


@pytest.mark.parametrize("source", TABLES)
@pytest.mark.parametrize(
    "permission, traces, expected",
    [
        ("EDIT", "INHERIT", "EDIT"),
        ("EDIT", "READ", "READ"),
        ("READ", "READ", "READ"),
        ("READ", NONE, NONE),
        ("EDIT", NONE, NONE),
        ("MANAGE", NONE, "MANAGE"),  # a manager could remove the limit, so none applies
        ("MANAGE", "SOMETHING_NEWER", "MANAGE"),
        (NONE, "INHERIT", NONE),
        (NONE, "READ", NONE),  # a limit never widens
        ("EDIT", "EDIT", NONE),  # not a value this version writes
        ("EDIT", "", NONE),
        ("EDIT", "inherit", NONE),
        ("EDIT", "SOMETHING_NEWER", NONE),
    ],
)
def test_one_grant(store, source, permission, traces, expected):
    _grant(store, source, permission, traces)
    assert _both(store) == (permission, expected)


GRANTS = [None, "READ", "EDIT", "MANAGE", NONE]


@pytest.mark.parametrize("order", [["user", "group", "regex", "group-regex"], ["group-regex", "regex", "group", "user"]])
@pytest.mark.parametrize("first, second", itertools.product(GRANTS, GRANTS))
def test_without_limits_decisions_are_what_they_were(store, monkeypatch, order, first, second):
    """The rule before trace limits, written out: the first source with a grant, its highest rank."""
    monkeypatch.setattr(config, "PERMISSION_SOURCE_ORDER", order)
    grants = {"group": [first, second], "regex": [second], "group-regex": [second, first], "user": [first]}
    for source, names in grants.items():
        for holder, name in zip(("a", "b"), names):
            if name:
                _grant(store, source, name, holder=holder)
    held = [[n for n in grants[source] if n] for source in order]
    expected = max(next((names for names in held if names), [NONE]), key=lambda n: ALL_PERMISSIONS[n].priority)
    assert _both(store) == (expected, expected)


@pytest.mark.parametrize("source", ["group", "group-regex"])
@pytest.mark.parametrize(
    "first, second, expected",
    [
        (("EDIT", "READ"), ("EDIT", "INHERIT"), ("EDIT", "EDIT")),
        (("READ", NONE), ("EDIT", "INHERIT"), ("EDIT", NONE)),
        (("READ", NONE), ("MANAGE", "INHERIT"), ("MANAGE", "MANAGE")),
        (("USE", "INHERIT"), ("EDIT", "READ"), ("EDIT", "USE")),
        (("READ", "INHERIT"), (NONE, "INHERIT"), (NONE, NONE)),
    ],
)
def test_two_groups_fold_like_the_permission(store, source, first, second, expected):
    for holders in (("a", "b"), ("b", "a")):
        for holder, (permission, traces) in zip(holders, (first, second)):
            _grant(store, source, permission, traces, holder=holder)
        assert _both(store) == expected
        with store.engine.begin() as conn:
            conn.execute(text(f"DELETE FROM {TABLES[source]}"))
        permissions.flush_permission_cache()


@pytest.mark.parametrize("decides, ignored", itertools.combinations(TABLES, 2))
def test_only_the_source_that_decided_counts(store, decides, ignored):
    _grant(store, decides, "READ")
    _grant(store, ignored, "READ", NONE)
    assert _both(store) == ("READ", "READ")


@pytest.mark.parametrize("source", ["regex", "group-regex"])
def test_only_patterns_of_the_deciding_priority_that_match_count(store, source):
    _grant(store, source, "READ", pattern="churn")
    _grant(store, source, "READ", NONE, priority=2, pattern="ch.*")
    _grant(store, source, "READ", NONE, pattern="fraud")
    assert _both(store) == ("READ", "READ")
    _grant(store, source, "READ", NONE, pattern="chu.*")
    assert _both(store) == ("READ", NONE)


def test_a_group_the_user_is_not_in_limits_nothing(store):
    _grant(store, "group", "READ")
    _grant(store, "group", "EDIT", NONE, holder="elsewhere")
    assert _both(store) == ("READ", "READ")


def test_without_a_grant_traces_follow_the_default(store, monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "READ")
    assert _both(store) == ("READ", "READ")


def test_the_cached_decision_keeps_the_limit(store, monkeypatch):
    _grant(store, "user", "EDIT", "READ")
    for _ in range(2):
        result = permissions.effective_experiment_permission("7", ALICE)
        assert (result.permission.name, result.trace_permission.name) == ("EDIT", "READ")


def test_a_grant_that_does_not_say_gives_no_traces():
    from types import SimpleNamespace

    from mlflow_oidc_auth.utils.grant_context import ExperimentLevel, _experiment_level

    assert _experiment_level(SimpleNamespace(permission="EDIT")) == ExperimentLevel("EDIT", NONE)


def test_a_limit_never_gives_more_than_the_grant():
    for permission, traces in itertools.product(ALL_PERMISSIONS, ["INHERIT", *ALL_PERMISSIONS, None, "x"]):
        level = ALL_PERMISSIONS[grant_trace_level(permission, traces)]
        assert intersect_permissions([level, ALL_PERMISSIONS[permission]]) == level
    assert compare_permissions("READ", NONE)  # the rank the folds rely on
