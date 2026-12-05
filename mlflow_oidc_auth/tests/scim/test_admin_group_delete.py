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

from .conftest import USER_PASSWORD, basic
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

    assert client.delete(f"{GROUPS}/eng").status_code in (401, 403)
    assert bound_store.get_group_detail("eng") is not None


def test_unknown_group_is_404(client, admin):
    assert client.delete(f"{GROUPS}/nope", headers=admin).status_code == 404


def test_scim_owned_membership_is_refused_under_enforce(client, admin, bound_store, enforce, audit_events):
    _seed(bound_store)
    bound_store.create_user("carol@example.com", "Carol")
    bound_store.add_user_to_group("carol@example.com", "eng", written_by="scim")

    response = client.delete(f"{GROUPS}/eng", headers=admin)

    assert response.status_code == 409
    assert bound_store.get_group_detail("eng") is not None
    assert bound_store.get_groups_for_user("carol@example.com") == ["eng"]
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


def test_scim_owned_group_is_refused_under_enforce(client, admin, bound_store, enforce):
    bound_store.populate_groups(["synced"], written_by="scim")

    assert client.delete(f"{GROUPS}/synced", headers=admin).status_code == 409
    assert bound_store.get_group_detail("synced") is not None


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
