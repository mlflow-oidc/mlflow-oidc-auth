"""Users an administrator lets create workspaces (#539).

Requests go through the plugin's real ``before_request`` hook on MLflow's own Flask app, with a real
store: what is allowed here is what MLflow's handler would run.
"""

import json
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import mlflow_oidc_auth.store as store_module
from mlflow_oidc_auth.bridge.user import clear_auth_context, set_auth_context
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.entities.auth_context import AuthContext
from mlflow_oidc_auth.tests.scim.conftest import basic
from mlflow_oidc_auth.tests.token_helpers import set_known_token

ADMIN = "admin@example.com"
LEAD = "lead@example.com"
OTHER = "other@example.com"
ADMIN_PASSWORD = "workspace-creators-admin"  # not a credential: only ever seeded into a tmp_path database
LEAD_PASSWORD = "workspace-creators-lead"  # likewise
WORKSPACES = "/api/3.0/mlflow/workspaces"
USERS = "/api/2.0/mlflow/users"


@pytest.fixture
def store(tmp_path, monkeypatch):
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore
    from mlflow_oidc_auth.utils import workspace_cache

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
    s = SqlAlchemyStore()
    s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    for username, is_admin in ((ADMIN, True), (LEAD, False), (OTHER, False)):
        s.create_user(username, username, is_admin=is_admin)
    previous = object.__getattribute__(store_module.store, "_instance")
    object.__setattr__(store_module.store, "_instance", s)
    workspace_cache.flush_workspace_cache()
    yield s
    workspace_cache.flush_workspace_cache()
    object.__setattr__(store_module.store, "_instance", previous)
    s.engine.dispose()


@contextmanager
def as_user(username):
    token = set_auth_context(AuthContext(username=username, is_admin=username == ADMIN, workspace=None))
    try:
        yield
    finally:
        clear_auth_context(token)


def allowed(username, body, method="POST", path=WORKSPACES, **kwargs):
    """Whether the hook lets the request through to MLflow."""
    from mlflow.server import app

    from mlflow_oidc_auth.hooks.before_request import before_request_hook

    if not kwargs:
        kwargs = {"json": body}
    with as_user(username), app.test_request_context(path, method=method, **kwargs):
        response = before_request_hook()
    if response is None:
        return True
    status = response[1] if isinstance(response, tuple) else response.status_code
    assert status == 403, response
    return False


def rule(store, pattern, mode="enforce", enabled=True):
    return store.create_workspace_group_rule(name=pattern, pattern=pattern, permission="EDIT", mode=mode, enabled=enabled, created_by=ADMIN)


class TestCreating:
    def test_only_with_the_option(self, store):
        body = {"name": "team-a", "description": "Team A"}
        assert not allowed(LEAD, body)
        store.set_can_create_workspaces(LEAD, True)
        assert allowed(LEAD, body)
        assert allowed(LEAD, body, path="/ajax-api/3.0/mlflow/workspaces")
        assert not allowed(OTHER, body)
        store.set_can_create_workspaces(LEAD, False)
        assert not allowed(LEAD, body)

    def test_an_administrator_needs_no_option_and_sets_storage(self, store):
        assert allowed(ADMIN, {"name": "team-a", "default_artifact_root": "s3://a", "trace_archival_config": {"location": "s3://b"}})

    def test_not_with_workspaces_disabled(self, store, monkeypatch):
        store.set_can_create_workspaces(LEAD, True)
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
        assert not allowed(LEAD, {"name": "team-a"})

    @pytest.mark.parametrize(
        "storage",
        [
            {"default_artifact_root": "s3://elsewhere"},
            {"defaultArtifactRoot": "s3://elsewhere"},
            {"default_artifact_root": ""},
            {"trace_archival_config": {"location": "s3://elsewhere"}},
            {"traceArchivalConfig": {"retention": "1d"}},
            {"a_field_mlflow_may_add": 1},
        ],
    )
    def test_storage_is_the_administrators(self, store, storage):
        store.set_can_create_workspaces(LEAD, True)
        body = {"name": "team-a", **storage}
        assert not allowed(LEAD, body)
        # As MLflow reads a body that older clients encoded twice.
        assert not allowed(LEAD, None, data=json.dumps(json.dumps(body)), content_type="application/json")

    @pytest.mark.parametrize("name", ["team-a\n", "default", "default\n", "Team-A", "", None, 7])
    def test_a_name_that_is_not_valid_is_refused(self, store, name):
        store.set_can_create_workspaces(LEAD, True)
        assert not allowed(LEAD, {"name": name})
        assert not allowed(LEAD, {"description": "no name"})

    @pytest.mark.parametrize("raw", ["[]", '"text"'])
    def test_a_body_that_is_no_object_is_refused(self, store, raw):
        store.set_can_create_workspaces(LEAD, True)
        assert not allowed(LEAD, None, data=raw, content_type="application/json")

    def test_it_reaches_no_other_workspace(self, store):
        """The option is about new workspaces: it gives nothing on one that exists."""
        store.set_can_create_workspaces(LEAD, True)
        store.create_workspace_permission("theirs", OTHER, "MANAGE")
        for method in ("GET", "PATCH", "DELETE"):
            assert not allowed(LEAD, {"description": "x"} if method == "PATCH" else None, method=method, path=f"{WORKSPACES}/theirs")

    def test_an_unreadable_store_refuses(self, store, monkeypatch):
        store.set_can_create_workspaces(LEAD, True)

        def fail(*args, **kwargs):
            raise RuntimeError("down")

        monkeypatch.setattr(store, "list_workspace_group_rules", fail)
        assert not allowed(LEAD, {"name": "team-a"})


class TestTheCreatorsGrant:
    def created(self, name):
        from flask import jsonify
        from mlflow.server import app

        from mlflow_oidc_auth.hooks.after_request import _auto_grant_workspace_manage_permission

        with as_user(LEAD), app.test_request_context(WORKSPACES, method="POST"):
            _auto_grant_workspace_manage_permission(jsonify({"workspace": {"name": name}}))

    def test_manage_on_what_they_created_only(self, store):
        self.created("team-a")
        assert [(p.workspace, p.permission) for p in store.list_workspace_permissions("team-a")] == [("team-a", "MANAGE")]
        for method in ("GET", "PATCH", "DELETE"):
            body = {"description": "x"} if method == "PATCH" else None
            assert allowed(LEAD, body, method=method, path=f"{WORKSPACES}/team-a")
            assert not allowed(OTHER, body, method=method, path=f"{WORKSPACES}/team-a")
            assert not allowed(LEAD, body, method=method, path=f"{WORKSPACES}/team-b")

    def test_a_failure_says_which_workspace_and_user_to_repair(self, store, monkeypatch):
        from unittest.mock import MagicMock

        from mlflow_oidc_auth.hooks import after_request

        logger = MagicMock()
        monkeypatch.setattr(after_request, "get_logger", lambda: logger)
        monkeypatch.setattr(store, "create_workspace_permission", MagicMock(side_effect=RuntimeError("down")))
        self.created("team-a")
        message, *args = logger.error.call_args.args
        assert "'team-a'" in message % tuple(args) and LEAD in message % tuple(args)


class TestNamesWithPermissions:
    """An administrator may grant access before creating the workspace; a failed cleanup may leave grants behind."""

    @pytest.fixture(autouse=True)
    def _lead_creates(self, store):
        store.set_can_create_workspaces(LEAD, True)

    def test_another_users(self, store):
        store.create_workspace_permission("secret", OTHER, "EDIT")
        assert not allowed(LEAD, {"name": "secret"})
        assert allowed(ADMIN, {"name": "secret"})

    def test_a_groups(self, store):
        store.populate_groups(["team"])
        store.create_workspace_group_permission("secret", "team", "READ")
        assert not allowed(LEAD, {"name": "secret"})

    def test_their_own(self, store):
        """MANAGE could not be recorded over it, leaving a workspace nobody manages."""
        store.create_workspace_permission("mine", LEAD, "READ")
        assert not allowed(LEAD, {"name": "mine"})


class TestNamesRulesGiveToOtherTeams:
    @pytest.fixture(autouse=True)
    def _lead_creates(self, store):
        store.set_can_create_workspaces(LEAD, True)
        store.populate_groups(["org-finance", "org-data"])
        store.set_user_groups(LEAD, ["org-data"])

    @pytest.mark.parametrize("mode", ["enforce", "report"])
    def test_another_groups_name_is_refused(self, store, mode):
        rule(store, "^org-(?P<ws>.+)$", mode=mode)
        assert not allowed(LEAD, {"name": "finance"})
        assert allowed(LEAD, {"name": "data"})  # only the lead's own group maps here
        assert allowed(LEAD, {"name": "unrelated"})
        assert allowed(ADMIN, {"name": "finance"})

    def test_a_name_shared_with_another_group_is_refused(self, store):
        rule(store, "^org-(?P<ws>.+)$")
        rule(store, "^(?P<ws>data)-readers$")
        store.populate_groups(["data-readers"])
        assert not allowed(LEAD, {"name": "data"})

    def test_whatever_the_case(self, store):
        rule(store, "^org-(?P<ws>.+)$")
        store.populate_groups(["org-Legal"])
        assert not allowed(LEAD, {"name": "legal"})

    def test_a_disabled_rule_reserves_nothing(self, store):
        rule(store, "^org-(?P<ws>.+)$", enabled=False)
        assert allowed(LEAD, {"name": "finance"})


class TestUpdating:
    """MANAGE is enough to update or delete a workspace, but not to say where it stores its data."""

    @pytest.fixture(autouse=True)
    def _lead_manages(self, store):
        store.create_workspace_permission("team-a", LEAD, "MANAGE")

    def update(self, username, body):
        return allowed(username, body, method="PATCH", path=f"{WORKSPACES}/team-a")

    def test_the_description(self, store):
        assert self.update(LEAD, {"description": "new"})
        assert self.update(LEAD, {"description": "new", "workspace_name": "team-a"})
        assert not self.update(OTHER, {"description": "new"})

    @pytest.mark.parametrize(
        "storage",
        [{"default_artifact_root": "s3://elsewhere"}, {"defaultArtifactRoot": "s3://elsewhere"}, {"trace_archival_config": {"location": "s3://elsewhere"}}],
    )
    def test_storage_is_the_administrators(self, store, storage):
        assert not self.update(LEAD, {"description": "new", **storage})
        assert self.update(ADMIN, {"description": "new", **storage})

    def test_deleting(self, store):
        assert allowed(LEAD, None, method="DELETE", path=f"{WORKSPACES}/team-a")


class TestTheOption:
    @pytest.fixture
    def app(self, store):
        from mlflow_oidc_auth.app import add_middleware_stack
        from mlflow_oidc_auth.exceptions import register_exception_handlers
        from mlflow_oidc_auth.routers.users import users_router

        set_known_token(store, ADMIN, ADMIN_PASSWORD)
        set_known_token(store, LEAD, LEAD_PASSWORD)
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(users_router)
        add_middleware_stack(app)
        return app

    @pytest.fixture
    def admin(self, app):
        return TestClient(app, headers=basic(ADMIN, ADMIN_PASSWORD))

    @pytest.fixture
    def lead(self, app):
        return TestClient(app, headers=basic(LEAD, LEAD_PASSWORD))

    @pytest.fixture
    def audit(self, monkeypatch):
        from mlflow_oidc_auth.routers import users

        events = []
        monkeypatch.setattr(users, "emit_audit_event", lambda action, **kw: events.append((action, kw["actor"], kw["resource_id"], kw["detail"])))
        return events

    def put(self, client, username, value):
        return client.put(f"{USERS}/{username}/can-create-workspaces", json={"can_create_workspaces": value})

    def test_an_administrator_turns_it_on_and_off(self, store, admin, lead, audit):
        assert lead.get(f"{USERS}/current").json()["can_create_workspaces"] is False
        for value in (True, True, False):
            response = self.put(admin, LEAD.upper(), value)
            assert response.status_code == 200, response.text
            assert (response.json()["username"], response.json()["can_create_workspaces"]) == (LEAD, value)
            assert lead.get(f"{USERS}/current").json()["can_create_workspaces"] is value
        details = {u["username"]: u["can_create_workspaces"] for u in admin.get(f"{USERS}/details").json()}
        assert details == {ADMIN: False, LEAD: False, OTHER: False}
        # Setting what is already set changes nothing and records nothing.
        assert audit == [("user.can_create_workspaces", ADMIN, LEAD, {"allowed": True}), ("user.can_create_workspaces", ADMIN, LEAD, {"allowed": False})]

    def test_nobody_else_can_not_even_someone_who_has_it(self, store, app, lead):
        store.set_can_create_workspaces(LEAD, True)
        for username in (LEAD, OTHER):
            assert self.put(lead, username, True).status_code == 403
        assert self.put(TestClient(app), OTHER, True).status_code == 401
        assert store.get_user_profile(OTHER).can_create_workspaces is False

    def test_bad_requests(self, admin):
        assert self.put(admin, "nobody@example.com", True).status_code == 404
        for value in ("yes", 1, None):
            assert self.put(admin, LEAD, value).status_code == 422

    def test_other_changes_to_the_user_keep_it(self, store):
        store.set_can_create_workspaces(LEAD, True)
        store.update_user(LEAD, is_service_account=False)
        store.set_user_groups(LEAD, [])
        assert store.get_user_profile(LEAD).can_create_workspaces is True
