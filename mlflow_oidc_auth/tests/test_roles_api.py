"""The roles API (#553): administrators only, real ``AuthMiddleware``, real store, real router."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.exceptions import register_exception_handlers
from mlflow_oidc_auth.middleware import AuthMiddleware
from mlflow_oidc_auth.repository.role import ROLE_RESOURCE_TYPES
from mlflow_oidc_auth.routers.roles import roles_router
from mlflow_oidc_auth.tests.test_workspace_rules_api import ADMIN, ALICE, _call, admin, alice, store  # noqa: F401  (fixtures)

ROLES = "/api/3.0/mlflow/permissions/roles"
GRANT = {"resource_type": "experiment", "regex": "^shared-", "priority": 10, "permission": "READ"}
ENDPOINTS = [
    ("get", ROLES, None),
    ("post", ROLES, {"name": "x", "workspace": "*"}),
    ("get", f"{ROLES}/1", None),
    ("patch", f"{ROLES}/1", {"description": "x"}),
    ("delete", f"{ROLES}/1", None),
    ("post", f"{ROLES}/1/grants", GRANT),
    ("patch", f"{ROLES}/1/grants/1", {"permission": "MANAGE"}),
    ("delete", f"{ROLES}/1/grants/1", None),
    ("post", f"{ROLES}/1/holders", {"username": ALICE}),
    ("delete", f"{ROLES}/1/holders?username={ALICE}", None),
]


@pytest.fixture
def app(store):  # noqa: F811
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(roles_router)
    application.add_middleware(AuthMiddleware)
    application.add_middleware(SessionMiddleware, secret_key="test-secret-not-a-credential")
    return application


@pytest.fixture
def events(monkeypatch):
    seen = []
    monkeypatch.setattr("mlflow_oidc_auth.routers.roles.emit_audit_event", lambda event, actor, **kw: seen.append((event, actor, kw["detail"])))
    return seen


def test_the_endpoint_list_is_complete():
    count = sum(len(route.methods) for route in roles_router.routes)
    assert count == len(ENDPOINTS)


@pytest.mark.parametrize("method, path, body", ENDPOINTS)
def test_every_endpoint_is_for_administrators_only(app, store, alice, admin, method, path, body):  # noqa: F811
    role_id = store.create_role(name="r", description=None, workspace="*", created_by=ADMIN).id
    store.create_role_grant(role_id, **GRANT)
    store.assign_role(role_id, group_name=None, username=ADMIN)
    before = store.list_roles()
    assert _call(alice, method, path, body).status_code == 403
    with TestClient(app, follow_redirects=False) as anonymous:
        assert _call(anonymous, method, path, body).status_code in (302, 307, 401)
    assert store.list_roles() == before


def test_the_life_of_a_role(store, admin, events):  # noqa: F811
    store.populate_groups(["team/a"])
    created = admin.post(ROLES, json={"name": " ml-engineer ", "description": "d", "workspace": "acme"})
    assert created.status_code == 201, created.text
    role = created.json()
    assert (role["name"], role["workspace"], role["created_by"], role["grants"], role["users"], role["groups"]) == ("ml-engineer", "acme", ADMIN, [], [], [])
    path = f"{ROLES}/{role['id']}"
    grant = admin.post(f"{path}/grants", json={**GRANT, "traces_permission": "NO_PERMISSIONS"})
    assert grant.status_code == 201, grant.text
    changed = admin.patch(f"{path}/grants/{grant.json()['id']}", json={"permission": "EDIT"})
    assert changed.json() == {**grant.json(), "permission": "EDIT"}
    response = admin.post(f"{path}/holders", json={"username": ALICE})
    assert response.status_code == 201
    response = admin.post(f"{path}/holders", json={"group_name": "team/a"})
    assert response.json()["groups"] == ["team/a"]
    assert [r["id"] for r in admin.get(ROLES, params={"username": ALICE}).json()["roles"]] == [role["id"]]
    assert [r["id"] for r in admin.get(ROLES, params={"group_name": "team/a"}).json()["roles"]] == [role["id"]]
    assert admin.get(ROLES, params={"username": ADMIN}).json()["roles"] == []
    response = admin.delete(f"{path}/holders", params={"group_name": "team/a"})
    assert response.json()["groups"] == []
    response = admin.patch(path, json={"description": None})
    assert response.json()["description"] is None
    response = admin.delete(path)
    assert response.json()["users"] == [ALICE]
    assert admin.get(path).status_code == 404
    names = ["role.create", "role.grant.create", "role.grant.update", "role.assign", "role.assign", "role.unassign", "role.update", "role.delete"]
    assert [event for event, *_ in events] == names and {actor for _, actor, _ in events} == {ADMIN}


@pytest.mark.parametrize(
    "method, path, body, status",
    [
        ("post", "", {"name": "r", "workspace": "*"}, 409),
        ("post", "", {"name": "new"}, 400),  # a scope is never assumed
        ("post", "", {"name": "new", "workspace": "nowhere"}, 400),
        ("post", "", {"name": "  ", "workspace": "*"}, 422),
        ("post", "", {"name": "a\x00b", "workspace": "*"}, 422),
        ("post", "", {"name": "new", "workspace": "*", "typo": 1}, 422),
        ("patch", "/{id}", {"name": None}, 400),
        ("patch", "/{id}", {"workspace": "acme"}, 422),
        ("post", "/{id}/grants", GRANT, 409),
        ("post", "/{id}/grants", {**GRANT, "regex": "("}, 400),
        ("post", "/{id}/grants", {**GRANT, "regex": "a" * 256}, 422),
        ("post", "/{id}/grants", {**GRANT, "resource_type": "workspace"}, 422),
        ("post", "/{id}/grants", {**GRANT, "regex": "x", "permission": "MANAGE", "traces_permission": "READ"}, 400),
        ("patch", "/{id}/grants/999", {"priority": 1}, 404),
        ("post", "/{id}/holders", {"username": ALICE}, 409),
        ("post", "/{id}/holders", {"username": "nobody"}, 404),
        ("post", "/{id}/holders", {}, 422),
        ("post", "/{id}/holders", {"username": ALICE, "group_name": "g"}, 422),
        ("delete", "/{id}/holders", None, 400),
        ("delete", f"/{{id}}/holders?username={ADMIN}", None, 404),
        ("get", "/999", None, 404),
        ("get", "?username=nobody", None, 404),
        ("get", f"?username={ALICE}&group_name=g", None, 400),
    ],
)
def test_refusals(store, admin, events, method, path, body, status):  # noqa: F811
    role_id = store.create_role(name="r", description=None, workspace="*", created_by=ADMIN).id
    store.create_role_grant(role_id, **GRANT)
    store.assign_role(role_id, username=ALICE)
    before = store.list_roles()
    response = _call(admin, method, ROLES + path.format(id=role_id), body)
    assert response.status_code == status, response.text
    assert store.list_roles() == before and events == []


def test_a_grant_of_another_role_is_not_reachable(store, admin):  # noqa: F811
    first, second = (store.create_role(name=n, description=None, workspace="*", created_by=ADMIN).id for n in "ab")
    grant = store.create_role_grant(first, **GRANT)
    response = admin.delete(f"{ROLES}/{second}/grants/{grant.id}")
    assert response.status_code == 404
    response = admin.patch(f"{ROLES}/{second}/grants/{grant.id}", json={"permission": "MANAGE"})
    assert response.status_code == 404
    assert store.get_role(first).grants == [grant]


def test_a_workspace_found_under_another_spelling_is_refused(store, admin, monkeypatch):  # noqa: F811
    """MySQL and SQL Server find "ACME" as "acme"; the role would then match nothing, its denials included."""
    from types import SimpleNamespace

    from mlflow.server import handlers

    monkeypatch.setattr(handlers, "_get_workspace_store", lambda *a, **k: SimpleNamespace(get_workspace=lambda name: SimpleNamespace(name=name.lower())))
    response = admin.post(ROLES, json={"name": "a", "workspace": "ACME"})
    assert response.status_code == 400
    response = admin.post(ROLES, json={"name": "a", "workspace": "acme"})
    assert response.status_code == 201


def test_without_workspaces_a_role_applies_everywhere(admin, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
    response = admin.post(ROLES, json={"name": "a"})
    assert response.json()["workspace"] == "*"
    response = admin.post(ROLES, json={"name": "b", "workspace": "acme"})
    assert response.status_code == 400


def test_the_api_offers_every_type_a_role_can_hold():
    from typing import get_args

    from mlflow_oidc_auth.models.role import PermissionLevel, RoleResourceType
    from mlflow_oidc_auth.permissions import ALL_PERMISSIONS

    assert set(get_args(RoleResourceType)) == set(ROLE_RESOURCE_TYPES)
    assert set(get_args(PermissionLevel)) == set(ALL_PERMISSIONS)
