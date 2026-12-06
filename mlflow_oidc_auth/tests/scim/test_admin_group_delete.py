"""``DELETE /api/2.0/mlflow/permissions/groups/{group_name}`` (#524), against a real SQLite store.

An administrator deletes a group outside SCIM, through the same ownership guard SCIM's delete uses
(as ``written_by='manual'``). Also covers the workspace group regex listing, which reported the
group's internal id where it names the group.
"""

from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.middleware import AuthMiddleware
from mlflow_oidc_auth.ownership import Enforcement

from .conftest import USER_PASSWORD, basic, user_body
from mlflow_oidc_auth.tests.token_helpers import set_known_token

GROUPS = "/api/2.0/mlflow/permissions/groups"
ALICE = "alice@example.com"
BOB = "bob@example.com"
PLAIN = "plain@example.com"


@pytest.fixture
def enforce(monkeypatch):
    monkeypatch.setattr(config, "MANAGED_BY_ENFORCEMENT", Enforcement.ENFORCE)


@pytest.fixture
def members(bound_store):
    bound_store.create_user(PLAIN, "Plain")
    set_known_token(bound_store, PLAIN, USER_PASSWORD)
    return basic(PLAIN, USER_PASSWORD)


def _seed(store, name="eng"):
    for user in (ALICE, BOB):
        if not store.get_user_detail(user):
            store.create_user(user, user)
    store.populate_groups([name], written_by="manual")
    store.add_user_to_group(ALICE, name)
    store.add_user_to_group(BOB, name)
    store.create_group_experiment_permission(name, "5", "EDIT")
    store.create_group_experiment_regex_permission(name, "^x.*", 1, "READ")


def test_admin_deletes_group_memberships_and_grants(client, admin, members, bound_store, audit_events):
    _seed(bound_store)

    response = client.delete(f"{GROUPS}/eng", headers=admin)

    assert response.status_code == 200
    assert bound_store.get_group_detail("eng") is None
    assert bound_store.get_groups_for_user(ALICE) == []
    assert bound_store.get_groups_for_user(BOB) == []
    [event] = [e for e in audit_events if e["event"] == "group.delete"]
    assert event["actor"] == "root-admin@example.com"
    assert event["detail"]["members_removed"] == [ALICE, BOB]
    assert event["detail"]["members_removed_count"] == 2
    assert event["detail"]["grants_removed"] == {"experiment_group_permissions": 1, "experiment_group_regex_permissions": 1}
    assert event["detail"]["admin_override"] is False


def test_group_name_with_slash_is_one_segment(client, admin, bound_store):
    bound_store.populate_groups(["/data-science"], written_by="manual")

    response = client.delete(f"{GROUPS}/{quote('/data-science', safe='')}", headers=admin)

    assert response.status_code == 200
    assert bound_store.get_group_detail("/data-science") is None


def test_non_admin_is_forbidden_and_nothing_is_deleted(client, members, bound_store):
    _seed(bound_store)

    response = client.delete(f"{GROUPS}/eng", headers=members)

    assert response.status_code == 403
    assert bound_store.get_group_detail("eng") is not None
    assert bound_store.get_groups_for_user(ALICE) == ["eng"]


def test_unauthenticated_is_rejected(client, bound_store):
    _seed(bound_store)

    response = client.delete(f"{GROUPS}/eng")
    assert response.status_code in (401, 403)
    assert bound_store.get_group_detail("eng") is not None


def test_unknown_group_is_404(client, admin):
    response = client.delete(f"{GROUPS}/nope", headers=admin)
    assert response.status_code == 404


def test_scim_owned_membership_is_refused_under_enforce(client, admin, bound_store, enforce, audit_events):
    _seed(bound_store)
    bound_store.create_user("carol@example.com", "Carol")
    bound_store.add_user_to_group("carol@example.com", "eng", written_by="scim")

    response = client.delete(f"{GROUPS}/eng", headers=admin)

    assert response.status_code == 409
    assert "carol@example.com" in response.json()["detail"]
    assert bound_store.get_group_detail("eng") is not None
    assert bound_store.get_groups_for_user("carol@example.com") == ["eng"]
    [event] = [e for e in audit_events if e["event"] == "user.ownership_conflict"]
    assert (event["status"], event["detail"]["operation"]) == ("denied", "group.delete")
    assert not [e for e in audit_events if e["event"] == "group.delete"]


def test_admin_override_deletes_a_scim_owned_membership_group(client, admin, bound_store, enforce, audit_events):
    _seed(bound_store)
    bound_store.create_user("carol@example.com", "Carol")
    bound_store.add_user_to_group("carol@example.com", "eng", written_by="scim")

    response = client.request("DELETE", f"{GROUPS}/eng", headers=admin, json={"admin_override": True})

    assert response.status_code == 200
    assert bound_store.get_group_detail("eng") is None
    [event] = [e for e in audit_events if e["event"] == "group.delete"]
    assert event["detail"]["admin_override"] is True


def test_scim_owned_group_is_refused_under_enforce(client, admin, bound_store, enforce, audit_events):
    bound_store.populate_groups(["synced"], written_by="scim")

    response = client.delete(f"{GROUPS}/synced", headers=admin)

    assert response.status_code == 409
    assert response.json()["detail"]
    assert bound_store.get_group_detail("synced") is not None
    [event] = [e for e in audit_events if e["event"] == "group.ownership_conflict"]
    assert (event["status"], event["detail"]["operation"]) == ("denied", "group.delete")
    assert not [e for e in audit_events if e["event"] == "group.delete"]


def test_report_mode_deletes_a_scim_owned_membership_and_records_it(client, admin, bound_store, audit_events):
    _seed(bound_store)
    bound_store.create_user("carol@example.com", "Carol")
    bound_store.add_user_to_group("carol@example.com", "eng", written_by="scim")

    response = client.delete(f"{GROUPS}/eng", headers=admin)

    assert response.status_code == 200
    assert bound_store.get_group_detail("eng") is None
    [conflict] = [e for e in audit_events if e["event"] == "user.ownership_conflict"]
    assert (conflict["status"], conflict["detail"]["operation"]) == ("success", "group.delete")
    assert [e for e in audit_events if e["event"] == "group.delete"]


def test_admin_override_in_the_query_is_ignored(client, admin, bound_store, enforce):
    _seed(bound_store)
    bound_store.create_user("carol@example.com", "Carol")
    bound_store.add_user_to_group("carol@example.com", "eng", written_by="scim")

    response = client.delete(f"{GROUPS}/eng?admin_override=true", headers=admin)

    assert response.status_code == 409
    assert bound_store.get_group_detail("eng") is not None


def test_other_invalid_parameter_errors_are_not_a_conflict(client, admin, bound_store, monkeypatch):
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE

    def boom(*args, **kwargs):
        raise MlflowException("bad", INVALID_PARAMETER_VALUE)

    monkeypatch.setattr(bound_store, "delete_directory_group", boom)

    response = client.delete(f"{GROUPS}/eng", headers=admin)
    assert response.status_code == 500


def _broken(*args, **kwargs):
    raise RuntimeError("audit sink down")


def test_a_failing_audit_emitter_does_not_turn_a_committed_delete_into_a_500(client, admin, bound_store, monkeypatch, caplog):
    _seed(bound_store)
    monkeypatch.setattr("mlflow_oidc_auth.audit.emit_audit_event", _broken)

    with caplog.at_level("ERROR"):
        response = client.delete(f"{GROUPS}/eng", headers=admin)

    assert response.status_code == 200
    assert bound_store.get_group_detail("eng") is None
    record = next(r for r in caplog.records if "could not be emitted" in r.getMessage())
    assert '"event": "group.delete"' in record.getMessage()
    assert '"resource_id": "eng"' in record.getMessage()
    assert ALICE in record.getMessage()


def test_report_mode_delete_with_conflicts_survives_a_failing_audit_sink(client, admin, bound_store, monkeypatch, caplog):
    _seed(bound_store)
    bound_store.create_user("carol@example.com", "Carol")
    bound_store.add_user_to_group("carol@example.com", "eng", written_by="scim")
    monkeypatch.setattr("mlflow_oidc_auth.audit.emit_audit_event", _broken)

    with caplog.at_level("ERROR"):
        response = client.delete(f"{GROUPS}/eng", headers=admin)

    assert response.status_code == 200
    assert bound_store.get_group_detail("eng") is None
    messages = [r.getMessage() for r in caplog.records if "could not be emitted" in r.getMessage()]
    assert any('"event": "user.ownership_conflict"' in m and "carol@example.com" in m and "group.delete" in m for m in messages)
    assert any('"event": "group.delete"' in m for m in messages)


def test_members_removed_is_capped_with_a_count():
    from mlflow_oidc_auth.audit import MAX_AUDITED_MEMBERS, members_removed_detail

    names = [f"u{i}" for i in range(MAX_AUDITED_MEMBERS + 5)]
    detail = members_removed_detail(names)

    assert len(detail["members_removed"]) == MAX_AUDITED_MEMBERS
    assert detail["members_removed_count"] == MAX_AUDITED_MEMBERS + 5
    assert detail["members_truncated"] is True
    assert members_removed_detail(["a"]) == {"members_removed": ["a"], "members_removed_count": 1, "members_truncated": False}


def test_group_details_report_directory_ownership(client, admin, bound_store):
    _seed(bound_store, "mine")
    _seed(bound_store, "mixed")
    bound_store.create_user("carol@example.com", "Carol")
    bound_store.add_user_to_group("carol@example.com", "mixed", written_by="scim")
    bound_store.populate_groups(["synced"], written_by="scim")

    rows = {r["group_name"]: r for r in client.get(f"{GROUPS}/details", headers=admin).json()}

    assert [rows[n]["directory_managed"] for n in ("mine", "mixed", "synced")] == [False, True, True]


def test_scim_group_delete_survives_a_failing_audit_emitter_the_same_way(client, scim, bound_store, monkeypatch, caplog):
    bound_store.populate_groups(["scimg"], written_by="scim")
    monkeypatch.setattr("mlflow_oidc_auth.audit.emit_audit_event", _broken)

    with caplog.at_level("ERROR"):
        response = client.delete("/scim/v2/Groups/scimg", headers=scim)

    assert response.status_code == 204
    assert bound_store.get_group_detail("scimg") is None
    assert any('"event": "group.delete"' in r.getMessage() for r in caplog.records)


def test_delete_user_ignores_admin_override_in_the_query(client, admin, scim, bound_store, enforce):
    created = client.post("/scim/v2/Users", headers=scim, json=user_body("scimuser@example.com"))
    assert created.status_code == 201

    response = client.request("DELETE", "/api/2.0/mlflow/users?admin_override=true", headers=admin, json={"username": "scimuser@example.com"})

    assert response.status_code == 409
    assert bound_store.get_user_detail("scimuser@example.com")


def test_workspace_group_regex_store_listing_names_groups_and_falls_back_for_orphans(bound_store):
    from sqlalchemy import text

    from mlflow_oidc_auth.db.models.workspace import SqlWorkspaceGroupRegexPermission

    bound_store.populate_groups(["ws-team"], written_by="manual")
    bound_store.create_workspace_group_regex_permission("ws-team", "^a.*", 1, "READ")
    with bound_store.ManagedSessionMaker(read_only=False) as session:
        session.execute(text("PRAGMA foreign_keys=OFF"))
        session.add(SqlWorkspaceGroupRegexPermission(regex="^b.*", priority=2, group_id=9999, permission="READ"))
        session.flush()

    names = {p.regex: p.group_name for p in bound_store.list_all_workspace_group_regex_permissions()}

    assert names == {"^a.*": "ws-team", "^b.*": "9999"}


def test_workspace_group_regex_listing_reports_group_names(bound_store, admin):
    from mlflow_oidc_auth.routers.workspace_regex_permissions import workspace_regex_permissions_router

    bound_store.populate_groups(["ws-team"], written_by="manual")
    bound_store.create_workspace_group_regex_permission("ws-team", "^ws-.*", 3, "READ")
    application = FastAPI()
    application.include_router(workspace_regex_permissions_router)
    application.add_middleware(AuthMiddleware)
    application.add_middleware(SessionMiddleware, secret_key="test-secret-not-a-credential")

    with TestClient(application) as c:
        response = c.get(f"{workspace_regex_permissions_router.prefix}/group", headers=admin)

    assert response.status_code == 200, response.text
    assert [row["group_name"] for row in response.json()] == ["ws-team"]
