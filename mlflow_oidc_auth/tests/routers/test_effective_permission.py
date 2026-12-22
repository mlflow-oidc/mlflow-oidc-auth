"""``GET /mlflow/permissions/effective`` (#550), over HTTP with the production middleware and a real store.

The answer must be the one requests are judged by, name what decided it, and tell a caller who is not
an administrator nothing about a resource they cannot read.
"""

import random
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

import mlflow_oidc_auth.store as store_module
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.tests.scim.conftest import basic
from mlflow_oidc_auth.tests.token_helpers import set_known_token
from mlflow_oidc_auth.tests.utils.test_grant_context_parity import (
    EXPERIMENTS,
    GROUPS,
    USERS,
    WORKSPACES,
    FakeTrackingStore,
    _random_grants,
    _resources,
    as_request,
)

API = "/api/2.0/mlflow/permissions/effective"
ADMIN = "admin@example.com"
ALICE = "alice@example.com"
BOB = "bob@example.com"
ADMIN_PASSWORD = "effective-permission-admin"  # not a credential: only ever seeded into a tmp_path database
ALICE_PASSWORD = "effective-permission-alice"  # likewise
EXPERIMENT_ID = next(iter(EXPERIMENTS))
MISSING = "404"  # MLflow has nothing by this name


class FakeTracking(FakeTrackingStore):
    """MLflow's tracking store: the experiments, and every other resource except ``MISSING``."""

    def _get(self, *names, **by_name):
        if MISSING in (*names, *by_name.values()):
            raise MlflowException("not found", RESOURCE_DOES_NOT_EXIST)
        return SimpleNamespace()

    get_scorer = get_gateway_endpoint = get_secret_info = get_gateway_model_definition = get_mcp_server = get_skill = _get


def _flush():
    from mlflow_oidc_auth.utils import permissions, workspace_cache

    permissions.flush_permission_cache()
    workspace_cache.flush_workspace_cache()


@pytest.fixture(autouse=True)
def _patch_router_stores():
    """Replaces the directory's mock store: these tests decide on real grants."""


@pytest.fixture
def prompts():
    """The registered models MLflow would say are prompts."""
    return set()


@pytest.fixture
def store(tmp_path, monkeypatch, prompts):
    from mlflow.server import handlers

    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore
    from mlflow_oidc_auth.utils import permissions, prompt_kind, skill_key

    monkeypatch.delenv("MLFLOW_WORKSPACE", raising=False)
    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS")
    monkeypatch.setattr(config, "PERMISSION_SOURCE_ORDER", ["user", "group", "regex", "group-regex"])
    tracking = FakeTracking(EXPERIMENTS)
    monkeypatch.setattr(permissions, "_get_tracking_store", lambda: tracking)
    monkeypatch.setattr(handlers, "_get_tracking_store", lambda *a, **k: tracking)
    monkeypatch.setattr(handlers, "_get_workspace_store", lambda *a, **k: SimpleNamespace(get_workspace=tracking._get))
    monkeypatch.setattr(skill_key, "validate_skill_identity", lambda organization, name: None)  # needs MLflow 3.18

    def get_registered_model(name):
        tracking._get(name)
        return SimpleNamespace(name=name, tags={"mlflow.prompt.is_prompt": "true"} if name in prompts else {})

    monkeypatch.setattr(handlers, "_get_model_registry_store", lambda *a, **k: SimpleNamespace(get_registered_model=get_registered_model))
    monkeypatch.setattr(prompt_kind, "is_prompt_row", lambda row: prompt_kind.is_prompt_tags(row.tags))

    s = SqlAlchemyStore()
    s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    for username, is_admin in ((ADMIN, True), (ALICE, False), (BOB, False)):
        s.create_user(username, username, is_admin=is_admin)
    set_known_token(s, ADMIN, ADMIN_PASSWORD)
    set_known_token(s, ALICE, ALICE_PASSWORD)
    s.populate_groups(["team", "other", "strangers"])
    s.set_user_groups(ALICE, ["team", "other"])
    previous = object.__getattribute__(store_module.store, "_instance")
    object.__setattr__(store_module.store, "_instance", s)
    _flush()
    yield s
    _flush()
    object.__setattr__(store_module.store, "_instance", previous)
    s.engine.dispose()


@pytest.fixture
def app(store, monkeypatch):
    from mlflow_oidc_auth.app import add_middleware_stack
    from mlflow_oidc_auth.exceptions import register_exception_handlers
    from mlflow_oidc_auth.routers.effective_permission import effective_permission_router

    monkeypatch.setattr(
        "mlflow.server.workspace_helpers.resolve_workspace_for_request_if_enabled",
        lambda path, header: SimpleNamespace(name=(header or "").strip() or "default") if config.MLFLOW_ENABLE_WORKSPACES else None,
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(effective_permission_router)
    add_middleware_stack(app)
    return app


@pytest.fixture
def admin(app):
    return TestClient(app, headers=basic(ADMIN, ADMIN_PASSWORD))


@pytest.fixture
def alice(app):
    return TestClient(app, headers=basic(ALICE, ALICE_PASSWORD))


def ask(client, resource_type, resource_id, workspace=None, **params):
    headers = {"X-MLFLOW-WORKSPACE": workspace} if workspace else {}
    response = client.get(API, params={"resource_type": resource_type, "resource_id": resource_id, **params}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def reason(answer):
    return answer["permission"], answer["source"], answer["groups"], answer["pattern"]


#: type -> (resource id, user grant, group grant, user pattern, group pattern); None: the type has no patterns.
GRANTS = {
    "experiment": (
        EXPERIMENT_ID,
        lambda s, r, p: s.create_experiment_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_experiment_permission(g, r, p),
        lambda s, rx, p: s.create_experiment_regex_permission(rx, 1, p, ALICE),
        lambda s, g, rx, p: s.create_group_experiment_regex_permission(g, rx, 1, p),
    ),
    "registered_model": (
        "churn",
        lambda s, r, p: s.create_registered_model_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_model_permission(g, r, p),
        lambda s, rx, p: s.create_registered_model_regex_permission(rx, 1, p, ALICE),
        lambda s, g, rx, p: s.create_group_registered_model_regex_permission(g, rx, 1, p),
    ),
    "prompt": (
        "greeting",
        lambda s, r, p: s.create_registered_model_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_prompt_permission(g, r, p),
        lambda s, rx, p: s.create_prompt_regex_permission(rx, 1, p, ALICE),
        lambda s, g, rx, p: s.create_group_prompt_regex_permission(rx, 1, p, g),
    ),
    "scorer": (
        EXPERIMENT_ID,
        lambda s, r, p: s.create_scorer_permission(r, "tone", ALICE, p),
        lambda s, g, r, p: s.create_group_scorer_permission(g, r, "tone", p),
        lambda s, rx, p: s.create_scorer_regex_permission(rx, 1, p, ALICE),
        lambda s, g, rx, p: s.create_group_scorer_regex_permission(g, rx, 1, p),
    ),
    "gateway_endpoint": (
        "chat",
        lambda s, r, p: s.create_gateway_endpoint_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_gateway_endpoint_permission(g, r, p),
        lambda s, rx, p: s.create_gateway_endpoint_regex_permission(rx, 1, p, ALICE),
        lambda s, g, rx, p: s.create_group_gateway_endpoint_regex_permission(g, rx, 1, p),
    ),
    "gateway_secret": (
        "provider",
        lambda s, r, p: s.create_gateway_secret_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_gateway_secret_permission(g, r, p),
        lambda s, rx, p: s.create_gateway_secret_regex_permission(rx, 1, p, ALICE),
        lambda s, g, rx, p: s.create_group_gateway_secret_regex_permission(g, rx, 1, p),
    ),
    "gateway_model_definition": (
        "definition",
        lambda s, r, p: s.create_gateway_model_definition_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_gateway_model_definition_permission(g, r, p),
        lambda s, rx, p: s.create_gateway_model_definition_regex_permission(rx, 1, p, ALICE),
        lambda s, g, rx, p: s.create_group_gateway_model_definition_regex_permission(g, rx, 1, p),
    ),
    "mcp_server": (
        "com.example/weather",
        lambda s, r, p: s.create_mcp_server_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_mcp_server_permission(g, r, p),
        None,
        None,
    ),
    "skill": (
        "@acme/summarize",
        lambda s, r, p: s.create_skill_permission(r, ALICE, p),
        lambda s, g, r, p: s.create_group_skill_permission(g, r, p),
        None,
        None,
    ),
}
PATTERNED = [kind for kind, grants in GRANTS.items() if grants[3]]


def extra(kind):
    return {"scorer_name": "tone"} if kind == "scorer" else {}


class TestTheDecidingSource:
    @pytest.fixture(autouse=True)
    def _greeting_is_a_prompt(self, prompts):
        prompts.add("greeting")

    @pytest.mark.parametrize("kind", GRANTS)
    def test_user_grant(self, store, alice, kind):
        resource, grant, *_ = GRANTS[kind]
        grant(store, resource, "EDIT")
        assert reason(ask(alice, kind, resource, **extra(kind))) == ("EDIT", "user", [], None)

    @pytest.mark.parametrize("kind", GRANTS)
    def test_group_grant_names_only_the_callers_group_that_holds_it(self, store, alice, kind):
        resource, _, grant, *_ = GRANTS[kind]
        grant(store, "other", resource, "READ")
        grant(store, "team", resource, "EDIT")
        grant(store, "strangers", resource, "EDIT")
        assert reason(ask(alice, kind, resource, **extra(kind))) == ("EDIT", "group", ["team"], None)

    @pytest.mark.parametrize("kind", PATTERNED)
    def test_user_pattern(self, store, alice, kind):
        GRANTS[kind][3](store, ".*", "EDIT")
        assert reason(ask(alice, kind, GRANTS[kind][0], **extra(kind))) == ("EDIT", "regex", [], ".*")

    @pytest.mark.parametrize("kind", PATTERNED)
    def test_group_pattern(self, store, alice, admin, kind):
        """The user learns which group; the pattern, which may name other tenants, only an administrator sees."""
        GRANTS[kind][4](store, "team", ".*", "EDIT")
        assert reason(ask(alice, kind, GRANTS[kind][0], **extra(kind))) == ("EDIT", "group-regex", ["team"], None)
        assert reason(ask(admin, kind, GRANTS[kind][0], username=ALICE, **extra(kind))) == ("EDIT", "group-regex", ["team"], ".*")

    @pytest.mark.parametrize("kind", GRANTS)
    def test_default(self, store, alice, monkeypatch, kind):
        monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "READ")
        assert reason(ask(alice, kind, GRANTS[kind][0], **extra(kind))) == ("READ", "default", [], None)

    def test_a_scorer_without_a_grant_reports_its_experiments(self, store, alice):
        store.create_group_experiment_permission("team", EXPERIMENT_ID, "EDIT")
        answer = ask(alice, "scorer", EXPERIMENT_ID, scorer_name="tone")
        assert reason(answer) == ("EDIT", "group", ["team"], None)
        assert answer["inherited_from_experiment"] is True

    def test_a_prompt_asked_about_as_a_model_is_judged_as_the_prompt_it_is(self, store, alice):
        store.create_registered_model_regex_permission(".*", 1, "MANAGE", ALICE)
        store.create_prompt_regex_permission("^greet", 1, "READ", ALICE)
        assert reason(ask(alice, "registered_model", "greeting")) == ("READ", "regex", [], "^greet")

    def test_a_pattern_whose_experiment_is_gone_leaves_the_pattern_out(self, store, alice, monkeypatch):
        from mlflow_oidc_auth.utils.grant_context import GrantContext

        store.create_experiment_regex_permission(".*", 1, "EDIT", ALICE)
        assert ask(alice, "experiment", EXPERIMENT_ID)["pattern"] == ".*"  # the decision is now cached

        def gone(self, experiment_id):
            raise MlflowException("gone", RESOURCE_DOES_NOT_EXIST)

        monkeypatch.setattr(GrantContext, "experiment_name", gone)
        assert reason(ask(alice, "experiment", EXPERIMENT_ID)) == ("EDIT", "regex", [], None)

    def test_an_administrator_is_not_restricted_by_grants(self, admin):
        assert reason(ask(admin, "registered_model", "churn")) == ("MANAGE", "admin", [], None)


class TestWorkspaces:
    @pytest.fixture(autouse=True)
    def _enabled(self, store, monkeypatch):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        _flush()

    @pytest.mark.parametrize(
        "grant, expected",
        [
            (lambda s: s.create_workspace_permission("ws", ALICE, "EDIT"), ("EDIT", "user", [], None)),
            (lambda s: s.create_workspace_group_permission("ws", "team", "EDIT"), ("EDIT", "group", ["team"], None)),
            (lambda s: s.create_workspace_regex_permission("^w", 1, "EDIT", ALICE), ("EDIT", "regex", [], "^w")),
            (lambda s: s.create_workspace_group_regex_permission("team", "^w", 1, "EDIT"), ("EDIT", "group-regex", ["team"], "^w")),
        ],
        ids=["user", "group", "regex", "group-regex"],
    )
    def test_a_workspace_and_a_resource_falling_back_to_it(self, store, alice, admin, grant, expected):
        grant(store)
        shown_to_alice = (*expected[:3], None) if expected[1] == "group-regex" else expected
        for client, seen in ((alice, shown_to_alice), (admin, expected)):
            assert reason(ask(client, "workspace", "ws", username=ALICE)) == seen
            answer = ask(client, "registered_model", "churn", workspace="ws", username=ALICE)
            assert (answer["permission"], answer["workspace_source"], answer["groups"], answer["pattern"]) == seen
            assert (answer["source"], answer["workspace"]) == ("workspace", "ws")

    def test_the_answer_is_for_the_workspace_the_request_names(self, store, alice):
        with as_request(ADMIN, "ws-a"):
            store.create_group_model_permission("team", "churn", "MANAGE")
        assert reason(ask(alice, "registered_model", "churn", workspace="ws-a")) == ("MANAGE", "group", ["team"], None)
        assert reason(ask(alice, "registered_model", "churn", workspace="ws-b")) == ("NO_PERMISSIONS", None, [], None)

    def test_an_admin_sees_that_the_workspace_denied(self, admin):
        answer = ask(admin, "registered_model", "churn", workspace="ws", username=ALICE)
        assert (answer["permission"], answer["source"], answer["workspace"], answer["workspace_source"]) == ("NO_PERMISSIONS", "workspace", "ws", None)


class TestMcpServers:
    """The registry's own rules apply on top of the grants, so the answer is what its requests get."""

    NAME = "com.example/weather"

    def _requests(self, workspace):
        from mlflow_oidc_auth.middleware.mcp_server_registry import may_read_mcp_server
        from mlflow_oidc_auth.utils.permissions import can_delete_mcp_server, can_manage_mcp_server, can_update_mcp_server

        _flush()
        with as_request(ALICE, workspace):
            return tuple(check(self.NAME, ALICE) for check in (may_read_mcp_server, can_update_mcp_server, can_delete_mcp_server, can_manage_mcp_server))

    def _answer(self, client, workspace, **params):
        from mlflow_oidc_auth.permissions import get_permission

        answer = ask(client, "mcp_server", self.NAME, workspace=workspace, **params)
        held = get_permission(answer["permission"])
        assert (held.can_read, held.can_update, held.can_delete, held.can_manage) == self._requests(workspace)
        return answer

    @pytest.mark.parametrize("default, expected", [("MANAGE", "USE"), ("NO_PERMISSIONS", "READ")])
    def test_without_workspaces_or_a_grant(self, alice, monkeypatch, default, expected):
        monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", default)
        answer = self._answer(alice, None)
        assert (answer["permission"], answer["source"]) == (expected, "default")

    def test_a_grant_shutting_the_user_out(self, store, admin):
        store.create_mcp_server_permission(self.NAME, ALICE, "NO_PERMISSIONS")
        assert reason(self._answer(admin, None, username=ALICE)) == ("NO_PERMISSIONS", "user", [], None)

    @pytest.mark.parametrize("managed, expected", [(False, "USE"), (True, "MANAGE")])
    def test_a_workspace_permission_reaches_only_a_managed_server(self, store, alice, monkeypatch, managed, expected):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        store.create_workspace_group_permission("ws", "team", "MANAGE")
        if managed:
            with as_request(ADMIN, "ws"):
                store.create_mcp_server_permission(self.NAME, BOB, "MANAGE")
        answer = self._answer(alice, "ws")
        assert (answer["source"], answer["workspace_source"], *reason(answer)[::2]) == ("workspace", "group", expected, ["team"])


class TestWhoMayAsk:
    def test_anonymous_is_401(self, app):
        assert TestClient(app).get(API, params={"resource_type": "experiment", "resource_id": "1"}).status_code == 401

    @pytest.mark.parametrize("username", [BOB, ADMIN, "nobody@example.com"])
    def test_a_non_admin_asking_about_another_user_is_403(self, alice, username):
        """The same refusal whether or not the user exists."""
        response = alice.get(API, params={"resource_type": "registered_model", "resource_id": "churn", "username": username})
        assert response.status_code == 403
        assert response.json()["detail"] == "Only administrators may ask about another user"

    @pytest.mark.parametrize("spelling", [ALICE, ALICE.upper()])
    def test_a_user_may_name_themself(self, alice, spelling):
        assert ask(alice, "registered_model", "churn", username=spelling)["username"] == ALICE

    def test_asking_about_a_workspace_logs_no_warning(self, store, alice, monkeypatch):
        """Anyone may ask about any name, so an answer of "nothing" is not worth an operator's attention."""
        from mlflow_oidc_auth.utils import grant_context

        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        warnings = []
        monkeypatch.setattr(grant_context.logger, "warning", lambda *args, **kwargs: warnings.append(args))
        ask(alice, "workspace", MISSING)
        assert warnings == []

    def test_an_admin_asks_about_a_user_and_gets_that_users_answer(self, store, admin):
        store.create_registered_model_permission("churn", ALICE, "READ")
        answer = ask(admin, "registered_model", "churn", username=ALICE)
        assert (answer["username"], *reason(answer)) == (ALICE, "READ", "user", [], None)

    def test_the_username_is_matched_as_stored(self, store, admin):
        store.create_registered_model_permission("churn", ALICE, "READ")
        answer = ask(admin, "registered_model", "churn", username=ALICE.upper())
        assert (answer["username"], *reason(answer)) == (ALICE, "READ", "user", [], None)

    def test_a_deactivated_user_has_no_access(self, store, admin):
        store.create_registered_model_permission("churn", ALICE, "MANAGE")
        store.update_user(ALICE, active=False)
        assert reason(ask(admin, "registered_model", "churn", username=ALICE)) == ("NO_PERMISSIONS", "deactivated", [], None)

    def test_an_admin_asking_about_an_unknown_user_is_404(self, admin):
        response = admin.get(API, params={"resource_type": "registered_model", "resource_id": "churn", "username": "nobody@example.com"})
        assert response.status_code == 404


class TestAnUnreadableResource:
    @pytest.mark.parametrize("kind", GRANTS)
    def test_denied_and_nonexistent_look_the_same(self, store, alice, prompts, kind):
        resource, _, grant, *_ = GRANTS[kind]
        prompts.add("greeting")
        grant(store, "team", resource, "NO_PERMISSIONS")
        denied = ask(alice, kind, resource, **extra(kind))
        missing = ask(alice, kind, MISSING, **extra(kind))
        assert denied["permission"] == "NO_PERMISSIONS"
        assert {**denied, "resource_id": ""} == {**missing, "resource_id": ""}
        assert reason(denied) == ("NO_PERMISSIONS", None, [], None)

    @pytest.mark.parametrize("kind", GRANTS)
    def test_they_look_the_same_when_the_default_would_grant_access(self, store, alice, monkeypatch, prompts, kind):
        monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "READ")
        self.test_denied_and_nonexistent_look_the_same(store, alice, prompts, kind)

    def test_a_model_pattern_does_not_reveal_an_unreadable_prompt(self, store, alice, prompts):
        """Prompts are judged by prompt patterns: only a name nothing uses would match the model pattern."""
        prompts.add("payroll")
        store.create_registered_model_regex_permission(".*", 1, "READ", ALICE)
        assert reason(ask(alice, "registered_model", "churn"))[0] == "READ"
        assert {**ask(alice, "registered_model", "payroll"), "resource_id": ""} == {**ask(alice, "registered_model", MISSING), "resource_id": ""}

    def test_a_workspace_grant_does_not_reveal_a_denied_model(self, store, alice, monkeypatch):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        store.create_workspace_permission("ws", ALICE, "EDIT")
        with as_request(ADMIN, "ws"):
            store.create_group_model_permission("team", "churn", "NO_PERMISSIONS")
        denied, missing = (ask(alice, "registered_model", name, workspace="ws") for name in ("churn", MISSING))
        assert {**denied, "resource_id": ""} == {**missing, "resource_id": ""}

    @pytest.mark.parametrize("experiment_id", ["9" * 30, "9" * 5000, "abc", "01", "1.0", "\uff11"])
    def test_an_id_mlflow_could_not_store_looks_nonexistent(self, store, alice, monkeypatch, experiment_id):
        monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "READ")
        store.create_experiment_regex_permission(".*", 1, "READ", ALICE)
        if len(experiment_id) > 1000:
            assert alice.get(API, params={"resource_type": "experiment", "resource_id": experiment_id}).status_code == 422
        else:
            assert reason(ask(alice, "experiment", experiment_id)) == ("NO_PERMISSIONS", None, [], None)

    def test_a_failing_lookup_is_an_error_not_an_answer(self, store, alice, monkeypatch):
        def fail(*args, **kwargs):
            raise MlflowException("database is down")

        store.create_gateway_endpoint_permission("chat", ALICE, "READ")
        monkeypatch.setattr(FakeTracking, "get_gateway_endpoint", fail)
        assert alice.get(API, params={"resource_type": "gateway_endpoint", "resource_id": "chat"}).status_code == 500

    def test_a_denied_workspace_looks_like_a_nonexistent_one(self, store, alice, monkeypatch):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        store.create_workspace_regex_permission(".*", 1, "READ", ALICE)
        store.create_workspace_permission("ws", ALICE, "NO_PERMISSIONS")
        assert {**ask(alice, "workspace", "ws"), "resource_id": ""} == {**ask(alice, "workspace", MISSING), "resource_id": ""}

    def test_an_admin_sees_what_denied(self, store, admin):
        store.create_group_model_permission("team", "churn", "NO_PERMISSIONS")
        assert reason(ask(admin, "registered_model", "churn", username=ALICE)) == ("NO_PERMISSIONS", "group", ["team"], None)


class TestBadRequests:
    @pytest.mark.parametrize(
        "params, status",
        [
            ({"resource_type": "scorer", "resource_id": "1"}, 400),
            ({"resource_type": "experiment", "resource_id": "1", "scorer_name": "tone"}, 400),
            ({"resource_type": "workspace", "resource_id": "ws"}, 400),  # workspaces are disabled
            ({"resource_type": "run", "resource_id": "1"}, 422),
            ({"resource_type": "experiment", "resource_id": ""}, 422),
            ({"resource_type": "experiment"}, 422),
            ({"resource_type": "registered_model", "resource_id": "a\x1b[2Jb"}, 422),
            ({"resource_type": "registered_model", "resource_id": "a\x00"}, 422),
            ({"resource_type": "registered_model", "resource_id": "churn", "username": ""}, 422),
        ],
    )
    def test_refused(self, alice, params, status):
        assert alice.get(API, params=params).status_code == status


@pytest.mark.parametrize("seed", range(3))
def test_the_answer_is_the_decision_requests_get(store, admin, prompts, monkeypatch, seed):
    """Random grants: for every user, resource and workspace, the permission a validator resolves for
    that user's own request, and a reason whose grant holds exactly that permission."""
    from mlflow_oidc_auth.utils import permissions
    from mlflow_oidc_auth.utils.prompt_kind import effective_registry_permission

    rng = random.Random(seed)
    _random_grants(store, rng)
    store.set_user_groups(USERS[0], GROUPS)  # so that group sources decide whatever the seed drew
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", ["NO_PERMISSIONS", "READ", "MANAGE"][seed])
    # MCP servers have rules of their own on top of this resolver: TestMcpServers.
    resolvers = {"registered_model": effective_registry_permission, "prompt": effective_registry_permission}
    sources = set()
    for enabled, workspace in [(False, None), (True, WORKSPACES[0]), (True, WORKSPACES[1])]:
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", enabled)
        for user in USERS[:2]:
            _flush()
            resources = [r for r in _resources() if r[0] not in ("skill", "mcp_server")]
            expected = {}
            with as_request(user, workspace):
                for kind, resource, scorer in resources:
                    resolver = resolvers.get(kind) or getattr(permissions, f"effective_{kind}_permission")
                    expected[kind, resource, scorer] = resolver(resource, scorer, user) if scorer else resolver(resource, user)
            _flush()  # the endpoint must reach the same decision itself, not read it from the cache
            for (kind, resource, scorer), result in expected.items():
                answer = ask(admin, kind, resource, workspace=workspace, username=user, **({"scorer_name": scorer} if scorer else {}))
                where = (seed, workspace, user, kind, resource, scorer)
                assert answer["permission"] == result.permission.name, where
                source = {"fallback": "default", "workspace-deny": "workspace"}.get(result.kind, result.kind)
                assert answer["source"] == source, where
                deciding = answer["workspace_source"] if source == "workspace" else source
                assert bool(answer["groups"]) == (deciding in ("group", "group-regex")), where
                assert bool(answer["pattern"]) == (deciding in ("regex", "group-regex")), where
                sources.add(source)
    assert {"user", "group", "regex", "group-regex", "workspace"} <= sources
