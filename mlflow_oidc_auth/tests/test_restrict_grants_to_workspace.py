"""``RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS`` keeps a resource's grants inside the resource's workspace (#527).

Real store, real permission resolution and the real grant routes (generated, MCP server and skill),
with the caller's workspace set the way the middleware sets it. A non-admin holding MANAGE on a
resource may grant it, with the setting on, only to a user or group holding READ on the resource's
workspace; a refusal is a 403 with an MLflow error body and writes nothing.
"""

from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import mlflow_oidc_auth.store as store_module
from mlflow_oidc_auth.bridge.user import clear_auth_context, set_auth_context
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.entities.auth_context import AuthContext
from mlflow_oidc_auth.exceptions import register_exception_handlers
from mlflow_oidc_auth.routers import group_permissions, mcp_server_permissions, skill_permissions, user_permissions
from mlflow_oidc_auth.routers._prefix import GROUP_PERMISSIONS_ROUTER_PREFIX, USER_PERMISSIONS_ROUTER_PREFIX
from mlflow_oidc_auth.utils import get_is_admin, get_username
import mlflow_oidc_auth.utils.workspace_grant_guard as guard

OWNER = "owner@example.com"
INSIDER = "insider@example.com"  # READ on workspace "a" through a direct grant
VIA_GROUP = "via-group@example.com"  # READ on "a" through a group grant
VIA_REGEX = "via-regex@example.com"  # READ on "a" through a user workspace pattern
OUTSIDER = "outsider@example.com"  # holds nothing on "a"
REVOKED = "revoked@example.com"
DENIED = "denied@example.com"  # explicit NO_PERMISSIONS on "a"
ADMIN = "admin@example.com"

MEMBERS = ["insider-team", "regex-team", "outsider-team", "plain-team"]
GRANT = {"permission": "READ"}
WS = "a"


@pytest.fixture
def store(tmp_path, monkeypatch):
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore
    from mlflow_oidc_auth.utils import permissions, workspace_cache

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS")
    monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)
    s = SqlAlchemyStore()
    s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    for name in (OWNER, INSIDER, VIA_GROUP, VIA_REGEX, OUTSIDER, REVOKED, DENIED):
        s.create_user(name, name)
    s.create_user(ADMIN, "Admin", is_admin=True)
    s.populate_groups(["insider-team", "regex-team", "outsider-team", "plain-team", "owners"])
    s.set_user_groups(VIA_GROUP, ["insider-team"])
    s.create_workspace_permission(WS, INSIDER, "READ")
    s.create_workspace_permission(WS, DENIED, "NO_PERMISSIONS")
    s.create_workspace_permission(WS, REVOKED, "EDIT")
    s.create_workspace_group_permission(WS, "insider-team", "USE")
    s.create_workspace_regex_permission("^a$", 1, "READ", VIA_REGEX)
    s.create_workspace_group_regex_permission("regex-team", "^a$", 1, "EDIT")
    s.create_workspace_permission("b", OUTSIDER, "MANAGE")
    s.create_workspace_group_permission("b", "outsider-team", "MANAGE")
    previous = object.__getattribute__(store_module.store, "_instance")
    object.__setattr__(store_module.store, "_instance", s)
    permissions._get_permission_cache().clear()
    workspace_cache.flush_workspace_cache()
    yield s
    permissions._get_permission_cache().clear()
    workspace_cache.flush_workspace_cache()
    object.__setattr__(store_module.store, "_instance", previous)
    s.engine.dispose()


@contextmanager
def in_workspace(workspace, username=OWNER):
    token = set_auth_context(AuthContext(username=username, is_admin=False, workspace=workspace))
    try:
        yield
    finally:
        clear_auth_context(token)


@pytest.fixture
def tracking(monkeypatch):
    """A tracking store that knows experiment 7 as living in workspace ``a`` — and only for requests naming ``a``."""
    import mlflow.server.handlers as handlers
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

    def get_experiment(experiment_id):
        from mlflow_oidc_auth.utils.grant_workspace import current_grant_workspace

        if str(experiment_id) == "7" and current_grant_workspace() == WS:
            return MagicMock(workspace=WS)
        raise MlflowException("no such experiment", error_code=RESOURCE_DOES_NOT_EXIST)

    fake = MagicMock()
    fake.get_experiment.side_effect = get_experiment
    monkeypatch.setattr(handlers, "_get_tracking_store", lambda: fake)

    # MLflow's own registry store is one per process: whatever an earlier test left there would answer.
    def get_registered_model(name):
        raise MlflowException("no such model", error_code=RESOURCE_DOES_NOT_EXIST)

    registry = MagicMock()
    registry.get_registered_model.side_effect = get_registered_model
    monkeypatch.setattr(handlers, "_get_model_registry_store", lambda: registry)
    import mlflow_oidc_auth.orphans as orphans

    monkeypatch.setattr(orphans, "_experiment_locations", lambda ids: {i: ("exp", WS) for i in ids if str(i) == "7"})
    monkeypatch.setattr(skill_permissions, "_require_existing_skill", lambda name: None)
    # MLflow before 3.18 has no skill registry to validate a key with.
    monkeypatch.setattr("mlflow_oidc_auth.utils.skill_key.validate_skill_identity", lambda organization, name: None)
    return fake


class Caller:
    """The test client's identity, changed per test."""

    def __init__(self):
        self.username = OWNER
        self.is_admin = False


@pytest.fixture
def caller():
    return Caller()


@pytest.fixture
def client(store, tracking, caller):
    app = FastAPI()
    register_exception_handlers(app)
    for router in (
        user_permissions.user_permissions_router,
        group_permissions.group_permissions_router,
        mcp_server_permissions.user_mcp_server_permissions_router,
        mcp_server_permissions.group_mcp_server_permissions_router,
        skill_permissions.user_skill_permissions_router,
        skill_permissions.group_skill_permissions_router,
    ):
        app.include_router(router)

    @app.middleware("http")
    async def auth_context(request, call_next):
        token = set_auth_context(AuthContext(username=caller.username, is_admin=caller.is_admin, workspace=request.headers.get("x-mlflow-workspace")))
        try:
            return await call_next(request)
        finally:
            clear_auth_context(token)

    app.dependency_overrides[get_username] = lambda: caller.username
    app.dependency_overrides[get_is_admin] = lambda: caller.is_admin
    return TestClient(app)


def exists(read):
    try:
        return bool(read())
    except Exception:
        return False


# kind -> (url below the grantee, give the owner MANAGE, user grant exists, group grant exists)
RESOURCES = {
    "experiment": (
        "experiments/7",
        lambda s: s.create_experiment_permission("7", OWNER, "MANAGE"),
        lambda s, u: s.get_experiment_permission("7", u),
        lambda s, g: any(p.experiment_id == "7" for p in s.list_group_experiment_permissions(g)),
    ),
    "registered_model": (
        "registered-models/churn",
        lambda s: s.create_registered_model_permission("churn", OWNER, "MANAGE"),
        lambda s, u: s.get_registered_model_permission("churn", u),
        lambda s, g: any(p.name == "churn" for p in s.get_group_models(g)),
    ),
    "prompt": (
        "prompts/greeting",
        lambda s: s.create_registered_model_permission("greeting", OWNER, "MANAGE"),
        lambda s, u: s.get_registered_model_permission("greeting", u),
        lambda s, g: any(p.name == "greeting" for p in s.get_group_models(g)),
    ),
    "scorer": (
        "scorers/7/quality",
        lambda s: s.create_experiment_permission("7", OWNER, "MANAGE"),
        lambda s, u: s.get_scorer_permission("7", "quality", u),
        lambda s, g: any(p.scorer_name == "quality" for p in s.list_group_scorer_permissions(g)),
    ),
    "mcp_server": (
        "mcp-servers/team/tool",
        lambda s: s.create_mcp_server_permission("team/tool", OWNER, "MANAGE"),
        lambda s, u: s.get_mcp_server_permission("team/tool", u),
        lambda s, g: s.get_group_mcp_server_permission(g, "team/tool"),
    ),
    "skill": (
        "skills/planner",
        lambda s: s.create_skill_permission("planner", OWNER, "MANAGE"),
        lambda s, u: s.get_skill_permission("planner", u),
        lambda s, g: s.get_group_skill_permission(g, "planner"),
    ),
}
KINDS = list(RESOURCES)
HEADERS = {"X-MLFLOW-WORKSPACE": WS}


def user_url(kind, grantee):
    return f"{USER_PERMISSIONS_ROUTER_PREFIX}/{grantee}/{RESOURCES[kind][0]}"


def group_url(kind, grantee):
    return f"{GROUP_PERMISSIONS_ROUTER_PREFIX}/{grantee}/{RESOURCES[kind][0]}"


def prepare(store, kind):
    with in_workspace(WS):
        RESOURCES[kind][1](store)


def user_grant_exists(store, kind, grantee):
    with in_workspace(WS):
        return exists(lambda: RESOURCES[kind][2](store, grantee))


def group_grant_exists(store, kind, grantee):
    with in_workspace(WS):
        return exists(lambda: RESOURCES[kind][3](store, grantee))


class TestSettingOff:
    @pytest.mark.parametrize("kind", KINDS)
    def test_a_cross_workspace_grant_is_allowed(self, client, store, monkeypatch, kind):
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        prepare(store, kind)
        response = client.post(user_url(kind, OUTSIDER), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        response = client.post(group_url(kind, "plain-team"), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        assert user_grant_exists(store, kind, OUTSIDER)
        assert group_grant_exists(store, kind, "plain-team")

    @pytest.mark.parametrize("kind", KINDS)
    def test_workspaces_disabled_ignores_the_setting(self, client, store, monkeypatch, kind):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
        # With workspaces off every grant lives in the default workspace.
        RESOURCES[kind][1](store)
        response = client.post(user_url(kind, OUTSIDER), json=GRANT)
        assert response.status_code in (200, 201)


def self_success_detail(kind, key, grantee):
    """The detail of the success event of the same route, which the denied event must line up with."""
    extra = {"experiment": {}, "registered_model": {}, "prompt": {}, "scorer": {"experiment_id": "7"}, "mcp_server": {}, "skill": {}}[kind]
    return {key: grantee, **extra, "permission": "READ"}


class TestUserGrants:
    @pytest.mark.parametrize("kind", KINDS)
    @pytest.mark.parametrize("grantee", [INSIDER, VIA_GROUP, VIA_REGEX], ids=["direct", "group", "regex"])
    def test_a_member_of_the_workspace_may_be_granted(self, client, store, kind, grantee):
        prepare(store, kind)
        response = client.post(user_url(kind, grantee), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201), response.text
        assert user_grant_exists(store, kind, grantee)

    @pytest.mark.parametrize("kind", KINDS)
    @pytest.mark.parametrize("grantee", [OUTSIDER, DENIED], ids=["other-workspace", "no-permissions"])
    def test_a_principal_outside_the_workspace_is_refused_and_nothing_is_written(self, client, store, kind, grantee):
        prepare(store, kind)
        response = client.post(user_url(kind, grantee), json=GRANT, headers=HEADERS)
        assert response.status_code == 403
        body = response.json()
        assert body["error_code"] == "PERMISSION_DENIED"
        assert body["message"] == guard.REFUSAL
        assert not user_grant_exists(store, kind, grantee)

    @pytest.mark.parametrize("kind", KINDS)
    def test_an_update_is_refused_too(self, client, store, monkeypatch, kind):
        prepare(store, kind)
        # A grant that exists from before the setting was switched on keeps working, but cannot be rewritten.
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        response = client.post(user_url(kind, OUTSIDER), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)
        response = client.patch(user_url(kind, OUTSIDER), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code == 403
        response = client.patch(user_url(kind, INSIDER), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code in (200, 404)

    @pytest.mark.parametrize("kind", KINDS)
    def test_a_delete_is_never_refused(self, client, store, monkeypatch, kind):
        prepare(store, kind)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        client.post(user_url(kind, OUTSIDER), json=GRANT, headers=HEADERS)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)
        response = client.delete(user_url(kind, OUTSIDER), headers=HEADERS)
        assert response.status_code == 200
        assert not user_grant_exists(store, kind, OUTSIDER)

    @pytest.mark.parametrize("kind", KINDS)
    def test_an_admin_is_not_restricted(self, client, store, caller, kind):
        caller.username, caller.is_admin = ADMIN, True
        response = client.post(user_url(kind, OUTSIDER), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        assert user_grant_exists(store, kind, OUTSIDER)

    @pytest.mark.parametrize("kind", KINDS)
    def test_a_missing_user_is_refused_exactly_like_an_outsider(self, client, store, caller, kind):
        """No answer tells a non-admin whether a user exists, or who belongs to another tenant."""
        prepare(store, kind)
        missing = client.post(user_url(kind, "nobody@example.com"), json=GRANT, headers=HEADERS)
        outsider = client.post(user_url(kind, OUTSIDER), json=GRANT, headers=HEADERS)
        assert missing.status_code == outsider.status_code == 403
        assert missing.text == outsider.text
        assert missing.headers["content-type"] == outsider.headers["content-type"]
        caller.username, caller.is_admin = ADMIN, True  # an admin is not restricted and keeps the store's answer
        response = client.post(user_url(kind, "nobody@example.com"), json=GRANT, headers=HEADERS)
        assert response.status_code == 404

    @pytest.mark.parametrize("kind", KINDS)
    def test_a_refusal_is_audited(self, client, store, kind, monkeypatch):

        events = []
        monkeypatch.setattr(guard, "emit_audit_event", lambda event, actor, **kw: events.append((event, actor, kw)))
        prepare(store, kind)
        response = client.post(user_url(kind, OUTSIDER), json=GRANT, headers=HEADERS)
        assert response.status_code == 403
        ((event, actor, kw),) = events
        assert (event, actor, kw["status"]) == ("permission.create", OWNER, "denied")
        assert kw["detail"].pop("reason")
        assert kw["detail"].pop("workspace") == WS
        assert kw["detail"] == self_success_detail(kind, "username", OUTSIDER)
        assert kw["resource_type"].endswith("permission") and kw["resource_id"]

    @pytest.mark.parametrize("kind", KINDS)
    def test_an_update_that_does_not_raise_a_grant_is_allowed(self, client, store, monkeypatch, kind):
        """An owner can narrow a grant that reaches beyond the workspace; raising it stays refused."""
        prepare(store, kind)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        response = client.post(user_url(kind, OUTSIDER), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code in (200, 201)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)
        for level, status in (("MANAGE", 403), ("EDIT", 200), ("READ", 200), ("NO_PERMISSIONS", 200)):
            response = client.patch(user_url(kind, OUTSIDER), json={"permission": level}, headers=HEADERS)
            assert response.status_code == status, level
        response = client.patch(user_url(kind, OUTSIDER), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code == 403  # NO_PERMISSIONS -> EDIT raises

    @pytest.mark.parametrize("kind", KINDS)
    def test_a_workspace_grant_revoked_a_moment_ago_is_not_honoured_from_a_cache(self, client, store, kind):
        from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

        prepare(store, kind)
        assert get_workspace_permission_cached(REVOKED, WS) is not None  # warms the workspace cache
        response = client.post(user_url(kind, REVOKED), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        store.delete_workspace_permission(WS, REVOKED)
        # Put the stale decision back, as a replica that missed the invalidation would still hold it.
        from mlflow_oidc_auth.permissions import EDIT
        from mlflow_oidc_auth.utils import workspace_cache

        workspace_cache._get_cache().set(workspace_cache._make_cache_key(REVOKED, WS), EDIT)
        assert get_workspace_permission_cached(REVOKED, WS) is not None  # the cache still says yes
        response = client.patch(user_url(kind, REVOKED), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code == 403

    def test_a_grantee_that_cannot_be_resolved_is_refused(self, client, store, monkeypatch):

        prepare(store, "registered_model")

        def broken(*args, **kwargs):
            raise RuntimeError("database unavailable")

        monkeypatch.setattr(guard, "resolve_workspace_permission", broken)
        response = client.post(user_url("registered_model", INSIDER), json=GRANT, headers=HEADERS)
        assert response.status_code == 403


class TestGroupGrants:
    @pytest.mark.parametrize("kind", KINDS)
    @pytest.mark.parametrize("grantee", ["insider-team", "regex-team"], ids=["group-grant", "group-regex"])
    def test_a_group_of_the_workspace_may_be_granted(self, client, store, kind, grantee):
        prepare(store, kind)
        response = client.post(group_url(kind, grantee), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201), response.text
        assert group_grant_exists(store, kind, grantee)

    @pytest.mark.parametrize("kind", KINDS)
    @pytest.mark.parametrize("grantee", ["outsider-team", "plain-team"], ids=["other-workspace", "nothing"])
    def test_a_group_outside_the_workspace_is_refused_and_nothing_is_written(self, client, store, kind, grantee):
        prepare(store, kind)
        response = client.post(group_url(kind, grantee), json=GRANT, headers=HEADERS)
        assert response.status_code == 403
        assert response.json()["error_code"] == "PERMISSION_DENIED"
        assert response.json()["message"] == guard.REFUSAL
        assert not group_grant_exists(store, kind, grantee)

    @pytest.mark.parametrize("kind", KINDS)
    def test_an_update_is_refused_too(self, client, store, monkeypatch, kind):
        prepare(store, kind)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        response = client.post(group_url(kind, "plain-team"), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)
        response = client.patch(group_url(kind, "plain-team"), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code == 403

    @pytest.mark.parametrize("kind", KINDS)
    def test_a_delete_is_never_refused(self, client, store, monkeypatch, kind):
        prepare(store, kind)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        client.post(group_url(kind, "plain-team"), json=GRANT, headers=HEADERS)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)
        response = client.delete(group_url(kind, "plain-team"), headers=HEADERS)
        assert response.status_code == 200
        assert not group_grant_exists(store, kind, "plain-team")

    @pytest.mark.parametrize("kind", KINDS)
    def test_an_admin_is_not_restricted(self, client, store, caller, kind):
        caller.username, caller.is_admin = ADMIN, True
        response = client.post(group_url(kind, "plain-team"), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)

    @pytest.mark.parametrize("kind", KINDS)
    def test_a_missing_group_is_refused_exactly_like_an_outsider(self, client, store, caller, kind):
        prepare(store, kind)
        missing = client.post(group_url(kind, "no-such-team"), json=GRANT, headers=HEADERS)
        outsider = client.post(group_url(kind, "plain-team"), json=GRANT, headers=HEADERS)
        assert missing.status_code == outsider.status_code == 403
        assert missing.text == outsider.text
        caller.username, caller.is_admin = ADMIN, True
        response = client.post(group_url(kind, "no-such-team"), json=GRANT, headers=HEADERS)
        assert response.status_code == 404

    @pytest.mark.parametrize("kind", KINDS)
    def test_an_update_that_does_not_raise_a_group_grant_is_allowed(self, client, store, monkeypatch, kind):
        prepare(store, kind)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        response = client.post(group_url(kind, "plain-team"), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code in (200, 201)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)
        for level, status in (("MANAGE", 403), ("EDIT", 200), ("READ", 200), ("NO_PERMISSIONS", 200)):
            response = client.patch(group_url(kind, "plain-team"), json={"permission": level}, headers=HEADERS)
            assert response.status_code == status, level

    def test_a_group_workspace_grant_revoked_a_moment_ago_is_refused(self, client, store):
        prepare(store, "registered_model")
        store.create_workspace_group_permission(WS, "plain-team", "READ")
        response = client.post(group_url("registered_model", "plain-team"), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        store.delete_workspace_group_permission(WS, "plain-team")
        response = client.patch(group_url("registered_model", "plain-team"), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code == 403

    def test_the_group_sources_follow_permission_source_order(self, client, store, monkeypatch):
        prepare(store, "registered_model")
        monkeypatch.setattr(config, "PERMISSION_SOURCE_ORDER", ["user", "regex"])  # no group source: group grants give no access
        response = client.post(group_url("registered_model", "insider-team"), json=GRANT, headers=HEADERS)
        assert response.status_code == 403


class TestTheResourcesWorkspace:
    @pytest.mark.parametrize("kind", ["experiment", "scorer"])
    def test_an_experiment_is_judged_in_its_own_workspace_not_the_requests(self, client, store, kind):
        prepare(store, kind)
        # The request names workspace "b", where the owner's MANAGE grant on experiment 7 still decides: the
        # grantee is judged in the workspace the experiment lives in ("a"), not in "b".
        for header in ({"X-MLFLOW-WORKSPACE": "b"}, {}):
            response = client.post(user_url(kind, OUTSIDER), json=GRANT, headers=header)
            assert response.status_code == 403
        response = client.post(user_url(kind, INSIDER), json=GRANT, headers={"X-MLFLOW-WORKSPACE": "b"})
        assert response.status_code in (200, 201)

    def test_an_experiment_whose_workspace_is_unknown_is_refused(self, client, store, tracking, monkeypatch):
        import mlflow_oidc_auth.orphans as orphans

        prepare(store, "experiment")
        monkeypatch.setattr(orphans, "_experiment_locations", lambda ids: {})
        response = client.post(user_url("experiment", INSIDER), json=GRANT, headers={"X-MLFLOW-WORKSPACE": "b"})
        assert response.status_code == 403

    @pytest.mark.parametrize("kind", ["registered_model", "prompt", "mcp_server", "skill"])
    def test_a_name_keyed_resource_is_judged_in_the_workspace_the_grant_is_written_in(self, client, store, kind):
        # The same name in workspace "b" is another resource: the owner holds nothing on it there.
        prepare(store, kind)
        response = client.post(user_url(kind, INSIDER), json=GRANT, headers={"X-MLFLOW-WORKSPACE": "b"})
        assert response.status_code == 403


class TestRouteCoverage:
    ROUTERS = (
        user_permissions.user_permissions_router,
        group_permissions.group_permissions_router,
        mcp_server_permissions.user_mcp_server_permissions_router,
        mcp_server_permissions.group_mcp_server_permissions_router,
        skill_permissions.user_skill_permissions_router,
        skill_permissions.group_skill_permissions_router,
    )
    #: Hand-written routes, which call the guard themselves. Their behaviour is pinned for both subjects and
    #: both verbs by the parametrized tests above (``mcp_server`` and ``skill`` kinds), not by their source.
    HAND_WRITTEN = ("/mcp-servers/", "/skills/")

    @classmethod
    def _writes(cls):
        from fastapi.routing import APIRoute

        for router in cls.ROUTERS:
            for route in router.routes:
                if isinstance(route, APIRoute) and {"POST", "PATCH", "PUT"} & route.methods:
                    yield route

    @staticmethod
    def _gates(route):
        from mlflow_oidc_auth.dependencies import check_admin_permission

        calls = [d.call for d in route.dependant.dependencies]
        return [c for c in calls if c not in (get_username, get_is_admin)], check_admin_permission

    def test_every_non_admin_create_or_update_route_carries_the_guard(self):
        """Admin-gated routes (regex patterns, gateways) are exempt; any other write needs the guard."""
        from mlflow_oidc_auth.routers._permission_routes import GRANT_GUARD_IS_ADMIN

        unguarded, checked = [], 0
        for route in self._writes():
            gates, admin = self._gates(route)
            if gates and all(g is admin for g in gates):
                continue
            checked += 1
            if any(h in route.path for h in self.HAND_WRITTEN):
                continue
            if GRANT_GUARD_IS_ADMIN not in {d.name for d in route.dependant.dependencies}:
                unguarded.append((sorted(route.methods), route.path))
        assert checked >= 16  # experiments, models, prompts, scorers: user and group, create and update (plus MCP and skill)
        assert not unguarded

    def test_a_non_admin_pattern_route_without_the_guard_would_fail_the_check(self):
        """The exemption is by admin gate, not by the word "pattern" in the path."""
        from fastapi import APIRouter

        router = APIRouter()
        router.add_api_route("/{username}/things-patterns/{id}", lambda username, id: None, methods=["POST"])
        (route,) = router.routes
        gates, admin = self._gates(route)
        assert not (gates and all(g is admin for g in gates))

    def test_the_hand_written_routes_are_exactly_the_mcp_and_skill_ones(self):
        hand = [r for r in self._writes() if any(h in r.path for h in self.HAND_WRITTEN)]
        assert len(hand) == 8  # user and group, POST and PATCH, MCP server and skill


class TestLazyGroupSources:
    def test_group_patterns_are_read_only_when_the_group_source_did_not_decide(self, client, store, monkeypatch):
        prepare(store, "registered_model")

        def boom(*args, **kwargs):
            raise AssertionError("group patterns must not be read once the group grant decided")

        monkeypatch.setattr(store, "list_workspace_group_regex_permissions", boom)
        response = client.post(group_url("registered_model", "insider-team"), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)


class TestNoPermissionsAndThreads:
    @pytest.mark.parametrize("kind", KINDS)
    def test_denying_an_outsider_or_a_missing_grantee_is_refused_identically_on_create(self, client, store, kind):
        prepare(store, kind)
        deny = {"permission": "NO_PERMISSIONS"}
        for outsider, missing in (
            (user_url(kind, OUTSIDER), user_url(kind, "nobody@example.com")),
            (group_url(kind, "plain-team"), group_url(kind, "no-such-team")),
        ):
            a = client.post(outsider, json=deny, headers=HEADERS)
            b = client.post(missing, json=deny, headers=HEADERS)
            assert a.status_code == b.status_code == 403
            assert a.text == b.text
        assert not user_grant_exists(store, kind, OUTSIDER)

    def test_the_guard_runs_off_the_event_loop_and_still_sees_the_request(self, client, store, monkeypatch):
        import threading

        prepare(store, "registered_model")
        seen = {}

        async def on_loop():
            seen["loop"] = threading.get_ident()
            return OWNER

        client.app.dependency_overrides[get_username] = on_loop
        original = guard._user_can_read

        def spy(store_, username, workspace):
            seen["guard"] = threading.get_ident()
            seen["workspace"] = workspace
            from mlflow_oidc_auth.bridge.user import get_auth_context

            seen["context"] = get_auth_context().workspace
            return original(store_, username, workspace)

        monkeypatch.setattr(guard, "_user_can_read", spy)
        response = client.post(user_url("registered_model", INSIDER), json=GRANT, headers=HEADERS)
        assert response.status_code in (200, 201)
        assert seen["guard"] != seen["loop"]
        assert seen["workspace"] == seen["context"] == WS  # the request's context reached the worker thread


class TestAuditDetailAndOrdering:
    @pytest.mark.parametrize("kind", KINDS)
    def test_a_denied_group_event_has_the_keys_of_the_success_event(self, client, store, kind, monkeypatch):

        events = []
        monkeypatch.setattr(guard, "emit_audit_event", lambda event, actor, **kw: events.append(kw))
        prepare(store, kind)
        response = client.post(group_url(kind, "plain-team"), json=GRANT, headers=HEADERS)
        assert response.status_code == 403
        detail = dict(events[0]["detail"])
        detail.pop("reason"), detail.pop("workspace")
        assert detail == self_success_detail(kind, "group_name", "plain-team")

    def test_the_skill_existence_check_comes_before_the_grantee_check(self, client, store, monkeypatch):
        from fastapi import HTTPException

        prepare(store, "skill")

        def missing(name):
            raise HTTPException(status_code=404, detail="Skill not found")

        monkeypatch.setattr(skill_permissions, "_require_existing_skill", missing)
        for url in (user_url("skill", OUTSIDER), group_url("skill", "plain-team")):
            response = client.post(url, json=GRANT, headers=HEADERS)
            assert response.status_code == 404
            response = client.patch(url, json=GRANT, headers=HEADERS)
            assert response.status_code == 404


class TestFailClosed:
    def test_an_error_reading_the_existing_grant_counts_as_a_raise(self, client, store, monkeypatch):
        prepare(store, "scorer")
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", False)
        response = client.post(user_url("scorer", OUTSIDER), json={"permission": "EDIT"}, headers=HEADERS)
        assert response.status_code in (200, 201)
        monkeypatch.setattr(config, "RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS", True)

        def broken(*args, **kwargs):
            raise RuntimeError("database unavailable")

        monkeypatch.setattr(store, "get_scorer_permission", broken)  # the gate reads through the resolver, not this
        response = client.patch(user_url("scorer", OUTSIDER), json={"permission": "READ"}, headers=HEADERS)
        assert response.status_code == 403
        assert response.json()["message"] == guard.REFUSAL

    def test_every_refusal_has_the_same_body(self, client, store, monkeypatch):

        prepare(store, "registered_model")
        outsider = client.post(user_url("registered_model", OUTSIDER), json=GRANT, headers=HEADERS)
        monkeypatch.setattr(guard, "resolve_workspace_permission", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
        unverifiable = client.post(user_url("registered_model", INSIDER), json=GRANT, headers=HEADERS)
        assert outsider.status_code == unverifiable.status_code == 403
        assert outsider.text == unverifiable.text

    def test_a_guarded_route_without_audit_is_still_guarded(self, store, monkeypatch):
        from fastapi import APIRouter

        from mlflow_oidc_auth.models import StatusMessageResponse
        from mlflow_oidc_auth.models.registered_model import RegisteredModelPermission
        from mlflow_oidc_auth.routers import _permission_routes as pr

        route = pr.Route(
            name="unaudited",
            op="create",
            path="/{username}/x",
            summary="s",
            description="d",
            tag="t",
            params=(("username", str, "u"),),
            auth=(("current_username", lambda: None),),
            call=lambda a: pytest.fail("the store must not be reached"),
            respond=lambda a, r: StatusMessageResponse(message="ok"),
            response_model=StatusMessageResponse,
            body=("permission_data", RegisteredModelPermission, "p"),
            grantee=(guard.GRANTEE_USER, "username"),
            workspace=guard.request_grant_workspace,
        )
        assert route.audit is None
        router = APIRouter()
        pr.add_route(router, route)
        app = FastAPI()
        app.include_router(router)
        register_exception_handlers(app)

        @app.middleware("http")
        async def ctx(request, call_next):
            token = set_auth_context(AuthContext(username=OWNER, is_admin=False, workspace=WS))
            try:
                return await call_next(request)
            finally:
                clear_auth_context(token)

        app.dependency_overrides[get_is_admin] = lambda: False
        response = TestClient(app).post(f"/{OUTSIDER}/x", json=GRANT)
        assert response.status_code == 403
        assert response.json()["message"] == guard.REFUSAL


@pytest.mark.parametrize("kind", ["user", "group"])
def test_lifting_an_outsiders_trace_limit_is_refused(client, store, kind):
    """Showing more of the traces raises a grant, though its permission on the experiment stays."""
    if kind == "user":
        store.create_experiment_permission("7", OWNER, "MANAGE")
        store.create_experiment_permission("7", OUTSIDER, "EDIT", traces_permission="READ")
        path, read = f"/api/2.0/mlflow/permissions/users/{OUTSIDER}/experiments/7", lambda: store.get_experiment_permission("7", OUTSIDER)
    else:
        store.create_experiment_permission("7", OWNER, "MANAGE")
        store.create_group_experiment_permission("outsider-team", "7", "EDIT", traces_permission="READ")
        path, read = "/api/2.0/mlflow/permissions/groups/outsider-team/experiments/7", lambda: store.list_group_experiment_permissions("outsider-team")[0]

    def patch_grant(permission, **fields):
        return client.patch(path, json={"permission": permission, **fields}, headers={"X-MLFLOW-WORKSPACE": WS}).status_code

    assert patch_grant("EDIT", traces_permission="INHERIT") == 403
    assert patch_grant("MANAGE") == 403
    with in_workspace(WS):
        assert (read().permission, read().traces_permission) == ("EDIT", "READ")
    assert patch_grant("EDIT", traces_permission="NO_PERMISSIONS") == 200
    assert patch_grant("EDIT", traces_permission="READ") == 403
    assert patch_grant("READ") == 200
    with in_workspace(WS):
        assert (read().permission, read().traces_permission) == ("READ", "NO_PERMISSIONS")
