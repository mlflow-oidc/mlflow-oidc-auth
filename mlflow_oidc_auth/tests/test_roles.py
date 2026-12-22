"""Named roles (#553): their grants decide exactly as the holder's own patterns would, live, and end with the role.

Real store, real resolver, over the fixtures of the effective permission tests.
"""

import pytest
from mlflow.exceptions import MlflowException

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.repository.role import ROLE_RESOURCE_TYPES
from mlflow_oidc_auth.tests.routers.test_effective_permission import (  # noqa: F401  (fixtures)
    ADMIN,
    ALICE,
    BOB,
    EXPERIMENT_ID,
    admin,
    alice,
    app,
    ask,
    prompts,
    store,
)
from mlflow_oidc_auth.tests.utils.test_grant_context_parity import as_request
from mlflow_oidc_auth.utils import permissions
from mlflow_oidc_auth.utils.grant_context import PERMISSION_REGISTRY

ANY = ".*"


def make_role(store, name="role", *, workspace="*", users=(), groups=(), grants=()):  # noqa: F811
    role = store.create_role(name=name, description=None, workspace=workspace, created_by=ADMIN)
    for resource_type, regex, permission, *rest in grants:
        store.create_role_grant(role.id, resource_type=resource_type, regex=regex, priority=rest[0] if rest else 10, permission=permission)
    for username in users:
        store.assign_role(role.id, username=username)
    for group_name in groups:
        store.assign_role(role.id, group_name=group_name)
    return role.id


def experiment(username=ALICE):
    result = permissions.effective_experiment_permission(EXPERIMENT_ID, username)
    return result.permission.name, result.kind


def resolved(resource_type, username=ALICE):
    scorer = {"scorer_name": "quality"} if resource_type == "scorer" else {}
    result = permissions.resolve_permission(resource_type, EXPERIMENT_ID, username, **scorer)
    return result.permission.name, result.kind


def test_a_role_can_grant_every_type_that_has_patterns():
    assert set(ROLE_RESOURCE_TYPES) == {name for name, spec in PERMISSION_REGISTRY.items() if spec.regex is not None}


@pytest.mark.parametrize("resource_type", ROLE_RESOURCE_TYPES)
def test_each_type_is_granted_to_holders_only(store, resource_type):  # noqa: F811
    make_role(store, "direct", users=[ALICE], grants=[(resource_type, ANY, "EDIT")])
    assert resolved(resource_type) == ("EDIT", "regex")
    assert resolved(resource_type, BOB) == ("NO_PERMISSIONS", "fallback")
    for other in set(ROLE_RESOURCE_TYPES) - {resource_type}:
        assert resolved(other) == ("NO_PERMISSIONS", "fallback"), other


def test_a_group_role_reaches_members_only(store):  # noqa: F811
    make_role(store, groups=["team"], grants=[("experiment", ANY, "READ")])
    make_role(store, "not-mine", groups=["strangers"], grants=[("experiment", ANY, "MANAGE")])
    assert experiment() == ("READ", "group-regex")
    assert experiment(BOB) == ("NO_PERMISSIONS", "fallback")


def test_an_unassigned_or_empty_role_grants_nothing(store):  # noqa: F811
    make_role(store, "nobody", grants=[("experiment", ANY, "MANAGE")])
    make_role(store, "empty", users=[ALICE])
    assert experiment() == ("NO_PERMISSIONS", "fallback")


def test_direct_grants_beat_a_role_and_patterns_compete_with_it(store):  # noqa: F811
    make_role(store, users=[ALICE], grants=[("experiment", ANY, "EDIT", 10)])
    store.create_experiment_regex_permission(ANY, 20, "READ", ALICE)
    assert experiment() == ("EDIT", "regex")  # the better priority
    store.create_experiment_regex_permission(".+", 10, "NO_PERMISSIONS", ALICE)
    assert experiment() == ("NO_PERMISSIONS", "regex")  # the same priority: NO_PERMISSIONS wins
    store.create_experiment_permission(EXPERIMENT_ID, ALICE, "READ")
    assert experiment() == ("READ", "user")


def test_a_denying_role_wins_over_another(store):  # noqa: F811
    make_role(store, "opens", groups=["team"], grants=[("experiment", ANY, "MANAGE")])
    make_role(store, "blocks", groups=["other"], grants=[("experiment", ANY, "NO_PERMISSIONS")])
    assert experiment() == ("NO_PERMISSIONS", "group-regex")


def test_changes_apply_at_once(store):  # noqa: F811
    role_id = make_role(store, users=[ALICE], groups=["team"], grants=[("experiment", ANY, "EDIT")])
    assert experiment() == ("EDIT", "regex")
    grant_id = store.get_role(role_id).grants[0].id
    store.update_role_grant(role_id, grant_id, {"permission": "READ"})
    assert experiment() == ("READ", "regex")
    store.unassign_role(role_id, username=ALICE)
    assert experiment() == ("READ", "group-regex")
    store.delete_role_grant(role_id, grant_id)
    assert experiment() == ("NO_PERMISSIONS", "fallback")
    store.create_role_grant(role_id, resource_type="experiment", regex=ANY, priority=1, permission="MANAGE")
    assert experiment() == ("MANAGE", "group-regex")
    store.delete_role(role_id)
    assert experiment() == ("NO_PERMISSIONS", "fallback")
    assert _rows(store) == (0, 0, 0)


def _rows(store):  # noqa: F811
    from mlflow_oidc_auth.db.models import SqlRole, SqlRoleAssignment, SqlRoleGrant

    with store.ManagedSessionMaker() as session:
        return tuple(session.query(model).count() for model in (SqlRole, SqlRoleGrant, SqlRoleAssignment))


def test_deleting_a_holder_ends_the_assignment_only(store):  # noqa: F811
    role_id = make_role(store, users=[ALICE], groups=["team", "other"], grants=[("experiment", ANY, "EDIT")])
    store.delete_directory_group("team", written_by="manual", admin_override=True)
    store.delete_directory_group("other", written_by="manual", admin_override=True)
    assert (store.get_role(role_id).users, store.get_role(role_id).groups) == ([ALICE], [])
    store.delete_user(ALICE)
    assert _rows(store) == (1, 1, 0)
    store.create_user(ALICE, ALICE)
    assert experiment() == ("NO_PERMISSIONS", "fallback")  # a new account of the same name


def test_a_role_applies_in_its_workspace_only(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
    make_role(store, "a", workspace="ws-a", users=[ALICE], grants=[("gateway_endpoint", ANY, "EDIT")])
    for workspace, expected in (("ws-a", "EDIT"), ("ws-b", "NO_PERMISSIONS")):
        with as_request(ALICE, workspace):
            assert permissions.effective_gateway_endpoint_permission("chat", ALICE).permission.name == expected


@pytest.mark.parametrize("scope, expected", [("ws-a", "EDIT"), ("ws-b", "NO_PERMISSIONS"), ("*", "EDIT")])
def test_an_experiment_is_judged_by_its_own_workspace(store, monkeypatch, scope, expected):  # noqa: F811
    from types import SimpleNamespace

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
    found = SimpleNamespace(name="churn", workspace="ws-a")
    monkeypatch.setattr(permissions, "_get_tracking_store", lambda: SimpleNamespace(get_experiment=lambda _id: found))
    make_role(store, workspace=scope, users=[ALICE], grants=[("experiment", "^churn", "EDIT")])
    with as_request(ALICE, "ws-a"):
        assert experiment()[0] == expected


def test_wiping_a_workspace_deletes_its_roles(store):  # noqa: F811
    make_role(store, "a", workspace="ws-a", users=[ALICE], grants=[("experiment", ANY, "EDIT")])
    kept = make_role(store, "a", users=[ALICE], grants=[("experiment", ANY, "READ")])
    deleted = []
    store.wipe_workspace_permissions("ws-a", deleted)
    assert [(role.name, role.workspace, role.users, len(role.grants)) for role in deleted] == [("a", "ws-a", [ALICE], 1)]
    assert [role.id for role in store.list_roles()] == [kept]
    assert _rows(store) == (1, 1, 1)


def test_wiping_a_workspace_locks_its_roles_before_deleting_anything(store):  # noqa: F811
    """A grant being added at that moment would otherwise fail the wipe on a foreign key and keep every grant."""
    from sqlalchemy import event

    make_role(store, "a", workspace="ws-a", users=[ALICE], grants=[("experiment", ANY, "EDIT")])
    statements = []
    listener = lambda conn, cursor, statement, *_: statements.append(statement)  # noqa: E731
    event.listen(store.engine, "before_cursor_execute", listener)
    try:
        store.wipe_workspace_permissions("ws-a")
    finally:
        event.remove(store.engine, "before_cursor_execute", listener)
    statements = [s for s in statements if not s.startswith("PRAGMA")]
    assert statements[0].startswith("SELECT roles.") and any(s.startswith("DELETE FROM roles") for s in statements)


def test_deleting_a_workspace_audits_its_roles(store, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from flask import Flask, g

    from mlflow_oidc_auth.hooks import after_request

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
    events = []
    monkeypatch.setattr(after_request, "store", store)
    monkeypatch.setattr(after_request, "get_fastapi_username", lambda: BOB)
    monkeypatch.setattr(after_request, "emit_audit_event_after_commit", lambda event, actor, **kw: events.append((event, actor, kw["detail"])))
    make_role(store, "a", workspace="ws-a", users=[ALICE], grants=[("experiment", ANY, "NO_PERMISSIONS")])
    with Flask(__name__).test_request_context():
        g._deleting_workspace_name = "ws-a"
        after_request._cascade_delete_workspace_permissions(SimpleNamespace(status_code=204))
    ((event, actor, detail),) = events
    assert (event, actor, detail["name"], detail["users"], detail["reason"]) == ("role.delete", BOB, "a", [ALICE], "workspace deleted")
    assert detail["grants"][0]["permission"] == "NO_PERMISSIONS" and store.list_roles() == []


@pytest.mark.parametrize("column, value", [("permission", "SUPER"), ("traces_permission", "SOME")])
def test_an_unknown_stored_value_denies(store, column, value):  # noqa: F811
    from mlflow_oidc_auth.db.models import SqlRoleGrant

    make_role(store, users=[ALICE], grants=[("experiment", ANY, "EDIT"), ("experiment", ".+", "READ")])
    with store.ManagedSessionMaker(read_only=False) as session:
        session.query(SqlRoleGrant).filter(SqlRoleGrant.permission == "EDIT").update({column: value})
    permissions.flush_permission_cache()
    result = permissions.effective_experiment_permission(EXPERIMENT_ID, ALICE)
    assert result.trace_permission.name == "NO_PERMISSIONS"
    assert result.permission.name == ("NO_PERMISSIONS" if column == "permission" else "EDIT")


def test_an_unknown_type_grants_nothing(store):  # noqa: F811
    from mlflow_oidc_auth.db.models import SqlRoleGrant

    make_role(store, users=[ALICE], grants=[("experiment", ANY, "EDIT")])
    with store.ManagedSessionMaker(read_only=False) as session:
        session.query(SqlRoleGrant).update({"resource_type": "something_new"})
    permissions.flush_permission_cache()
    assert all(resolved(resource_type) == ("NO_PERMISSIONS", "fallback") for resource_type in ROLE_RESOURCE_TYPES)


def test_a_failed_read_denies(store, monkeypatch):  # noqa: F811
    """A role that blocks must not be skipped because it could not be read."""
    store.create_experiment_regex_permission(ANY, 10, "EDIT", ALICE)
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "MANAGE")

    def fail(*args, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(store.role_repo, "list_patterns", fail)
    try:
        assert experiment()[0] == "NO_PERMISSIONS"
    except RuntimeError:
        pass  # refused by failing is as good


def test_a_trace_limit_in_a_role(store):  # noqa: F811
    role_id = make_role(store, users=[ALICE])
    store.create_role_grant(role_id, resource_type="experiment", regex=ANY, priority=1, permission="EDIT", traces_permission="NO_PERMISSIONS")
    result = permissions.effective_experiment_permission(EXPERIMENT_ID, ALICE)
    assert (result.permission.name, result.trace_permission.name) == ("EDIT", "NO_PERMISSIONS")


@pytest.mark.parametrize(
    "resource_type, decide",
    [
        ("experiment", permissions.effective_new_experiment_permission),
        ("registered_model", permissions.effective_new_registered_model_permission),
        ("prompt", permissions.effective_new_prompt_permission),
    ],
)
def test_creation_is_judged_by_roles_too(store, monkeypatch, resource_type, decide):  # noqa: F811
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "MANAGE")
    make_role(store, "blocks", groups=["team"], grants=[(resource_type, "^secret-", "NO_PERMISSIONS")])
    assert decide("secret-1", ALICE).permission.name == "NO_PERMISSIONS"
    assert decide("secret-1", BOB).permission.name == "MANAGE"
    make_role(store, "opens", users=[ALICE], grants=[(resource_type, "^secret-", "READ")])
    assert decide("secret-1", ALICE).permission.name == "READ"  # "regex" comes before "group-regex"


def test_the_effective_permission_names_the_role_to_administrators(store, admin, alice):  # noqa: F811
    make_role(store, "ml-engineer", groups=["team"], grants=[("experiment", ANY, "READ")])
    answer = ask(admin, "experiment", EXPERIMENT_ID, username=ALICE)
    assert (answer["source"], answer["groups"], answer["role"], answer["pattern"]) == ("group-regex", ["team"], "ml-engineer", ANY)
    answer = ask(alice, "experiment", EXPERIMENT_ID)
    assert (answer["source"], answer["groups"], answer["role"], answer["pattern"]) == ("group-regex", ["team"], None, None)
    make_role(store, "analyst", users=[ALICE], grants=[("experiment", ANY, "EDIT")])
    answer = ask(alice, "experiment", EXPERIMENT_ID)
    # A role is written for all its holders: its name and pattern may name other tenants.
    assert (answer["permission"], answer["source"], answer["role"], answer["pattern"]) == ("EDIT", "regex", None, None)


@pytest.mark.parametrize("holder", ["user", "group"])
def test_the_orphan_report_counts_managers_through_roles(store, holder):  # noqa: F811
    from mlflow_oidc_auth import orphans

    store.create_registered_model_permission("model", ALICE, "MANAGE")
    with store.ManagedSessionMaker() as session:
        from mlflow_oidc_auth.repository.utils import get_user

        alice_id = get_user(session, ALICE).id
        assert orphans._find_in_session(session, alice_id) == [("registered_model", "model")]
    store.set_user_groups(BOB, ["strangers"])
    held = {"users": [BOB]} if holder == "user" else {"groups": ["strangers"]}
    make_role(store, "managers", **held, grants=[("registered_model", ANY, "MANAGE"), ("prompt", ANY, "MANAGE")])
    with store.ManagedSessionMaker() as session:
        assert orphans._find_in_session(session, alice_id) == []
    make_role(store, "blocks", **held, grants=[("registered_model", ANY, "NO_PERMISSIONS", 1), ("prompt", ANY, "NO_PERMISSIONS", 1)])
    with store.ManagedSessionMaker() as session:
        assert orphans._find_in_session(session, alice_id) == [("registered_model", "model")]


def test_values_a_role_may_not_hold_are_refused(store):  # noqa: F811
    role_id = make_role(store)
    good = {"resource_type": "experiment", "regex": ANY, "priority": 1, "permission": "EDIT"}
    for bad in (
        {"resource_type": "workspace"},
        {"resource_type": "mcp_server"},
        {"regex": "("},
        {"permission": "SUPER"},
        {"traces_permission": "EDIT"},
        {"permission": "MANAGE", "traces_permission": "READ"},
        {"resource_type": "prompt", "traces_permission": "READ"},
    ):
        with pytest.raises(MlflowException) as refused:
            store.create_role_grant(role_id, **{**good, **bad})
        assert refused.value.error_code == "INVALID_PARAMETER_VALUE", bad
    grant = store.create_role_grant(role_id, **good, traces_permission="READ")
    for bad in ({"resource_type": "prompt"}, {"permission": "MANAGE", "traces_permission": "READ"}):
        with pytest.raises(MlflowException):
            store.update_role_grant(role_id, grant.id, bad)
    assert store.get_role(role_id).grants == [grant]


def test_a_stored_trace_limit_waits_while_the_level_is_manage(store):  # noqa: F811
    role_id = make_role(store, users=[ALICE])
    grant = store.create_role_grant(role_id, resource_type="experiment", regex=ANY, priority=1, permission="EDIT", traces_permission="READ")
    for level, traces in (("MANAGE", "MANAGE"), ("EDIT", "READ")):
        store.update_role_grant(role_id, grant.id, {"permission": level})
        assert permissions.effective_experiment_permission(EXPERIMENT_ID, ALICE).trace_permission.name == traces
