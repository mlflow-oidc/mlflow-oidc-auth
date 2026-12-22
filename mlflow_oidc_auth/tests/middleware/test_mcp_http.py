"""MLflow's MCP endpoint behind the plugin (issue #552): a tool does what its caller may, and no more.

Real parts throughout: MLflow's MCP app, the plugin's middleware stack, MLflow's Flask app with the
plugin's hooks, both databases. Only MLflow 3.19 and later serve the endpoint.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("mlflow.mcp.http_server", reason="MLflow before 3.19 has no MCP endpoint")
pytest.importorskip("fastmcp")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from mlflow.server import app as flask_app

import mlflow_oidc_auth.store as store_module
from mlflow_oidc_auth.app import add_middleware_stack  # importing it also registers the Flask hooks
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.middleware.mcp_http import include_mcp, mcp_lifespan
from mlflow_oidc_auth.middleware import AuthAwareWSGIMiddleware
from mlflow_oidc_auth.middleware.fastapi_permission_middleware import _find_fastapi_validator, unvalidated_routes
from mlflow_oidc_auth.middleware.request_gate import REQUEST_GATE, bypasses_gate
from mlflow_oidc_auth.tests.scim.conftest import basic

ADMIN, ALICE, BOB = "admin@example.com", "alice@example.com", "bob@example.com"
PASSWORDS = {user: f"{user.split('@')[0]}-not-a-credential" for user in (ADMIN, ALICE, BOB)}
MCP_HEADERS = {"accept": "application/json, text/event-stream"}


@pytest.fixture
def workspaces(request):
    return getattr(request, "param", False)


@pytest.fixture
def auth_store(tmp_path, monkeypatch, workspaces):
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore
    from mlflow_oidc_auth.tests.token_helpers import set_known_token
    from mlflow_oidc_auth.utils import permissions, workspace_cache

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", workspaces)
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS")
    s = SqlAlchemyStore()
    s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    for user, password in PASSWORDS.items():
        s.create_user(user, user, is_admin=user == ADMIN)
        set_known_token(s, user, password)
    previous = object.__getattribute__(store_module.store, "_instance")
    object.__setattr__(store_module.store, "_instance", s)
    permissions.flush_permission_cache()
    workspace_cache.flush_workspace_cache()
    yield s
    permissions.flush_permission_cache()
    workspace_cache.flush_workspace_cache()
    object.__setattr__(store_module.store, "_instance", previous)
    s.engine.dispose()


@pytest.fixture
def tracking(tmp_path, monkeypatch, workspaces, auth_store):
    from mlflow.store.tracking.sqlalchemy_store import SqlAlchemyStore
    from mlflow.store.tracking.sqlalchemy_workspace_store import WorkspaceAwareSqlAlchemyStore

    monkeypatch.setenv("MLFLOW_ENABLE_WORKSPACES", str(workspaces).lower())
    store = (WorkspaceAwareSqlAlchemyStore if workspaces else SqlAlchemyStore)(f"sqlite:///{tmp_path / 'mlflow.db'}", str(tmp_path / "artifacts"))
    monkeypatch.setattr("mlflow.server.handlers._tracking_store", store)
    if workspaces:
        monkeypatch.setattr(
            "mlflow.server.workspace_helpers.resolve_workspace_for_request_if_enabled",
            lambda path, header: SimpleNamespace(name=(header or "").strip() or "default"),
        )
    yield store
    store.engine.dispose()


def _app(monkeypatch, enabled=True):
    monkeypatch.setenv("MLFLOW_SERVER_ENABLE_MCP", str(enabled).lower())
    app = FastAPI(lifespan=mcp_lifespan)
    add_middleware_stack(app)
    include_mcp(app)
    app.mount("/", AuthAwareWSGIMiddleware(flask_app))
    return app


@pytest.fixture
def client(tracking, monkeypatch):
    with TestClient(_app(monkeypatch), headers=MCP_HEADERS, base_url="http://localhost") as client:
        yield client


def _rpc(client, method, params=None, *, user=None, path="/mcp", **headers):
    return client.post(
        path,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={**(basic(user, PASSWORDS[user]) if user else {}), **headers},
    )


def _call(client, user, tool, /, path="/mcp", headers=None, **arguments):
    """The tool's ``(succeeded, text)``."""
    response = _rpc(client, "tools/call", {"name": tool, "arguments": arguments}, user=user, path=path, **(headers or {}))
    assert response.status_code == 200, response.text
    data = [line[5:] for line in response.text.splitlines() if line.startswith("data:")]
    result = json.loads(data[-1] if data else response.text)["result"]
    return not result.get("isError"), " ".join(block["text"] for block in result["content"])


class TestCredentials:
    def test_an_anonymous_caller_is_refused(self, client):
        assert _rpc(client, "tools/list").status_code == 401

    def test_a_wrong_token_is_refused(self, client):
        assert _rpc(client, "tools/list", **basic(ALICE, "wrong")).status_code == 401

    @pytest.mark.parametrize("user", [ALICE, ADMIN])
    @pytest.mark.parametrize("extra", [{}, {"authorization": "Digest x"}])
    def test_a_browser_session_alone_is_refused(self, client, monkeypatch, user, extra):
        from mlflow_oidc_auth.middleware.auth_middleware import AuthMiddleware

        async def signed_in(self, request):
            return True, user, ""

        monkeypatch.setattr(AuthMiddleware, "_authenticate_session", signed_in)
        assert client.get("/api/2.0/mlflow/experiments/search?max_results=1").status_code == 200, "precondition: the session is good elsewhere"
        response = _rpc(client, "tools/list", **extra)
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Basic")

    def test_an_access_token_is_accepted(self, client):
        response = _rpc(client, "tools/list", user=ALICE)
        assert response.status_code == 200 and "search_experiments" in response.text


class TestMlflowsOwnChecks:
    """The Host and Origin checks MLflow applies to its app cover the endpoint too."""

    def test_a_page_of_another_site_is_refused(self, client):
        assert _rpc(client, "tools/list", user=ALICE, origin="https://evil.example").status_code == 403

    def test_an_allowed_origin_is_served(self, tracking, monkeypatch):
        monkeypatch.setenv("MLFLOW_SERVER_CORS_ALLOWED_ORIGINS", "https://ui.example")
        with TestClient(_app(monkeypatch), headers=MCP_HEADERS, base_url="http://localhost") as client:
            assert _rpc(client, "tools/list", user=ALICE, origin="https://ui.example").status_code == 200
            assert _rpc(client, "tools/list", user=ALICE, origin="https://evil.example").status_code == 403

    def test_another_host_is_refused(self, tracking, monkeypatch):
        monkeypatch.setenv("MLFLOW_SERVER_ALLOWED_HOSTS", "mlflow.example")
        with TestClient(_app(monkeypatch), headers=MCP_HEADERS, base_url="http://localhost") as client:
            assert _rpc(client, "tools/list", user=ALICE, host="mlflow.example").status_code == 200
            assert _rpc(client, "tools/list", user=ALICE, host="evil.example").status_code == 403


class TestToolsActAsTheirCaller:
    @pytest.fixture
    def experiments(self, tracking, auth_store):
        mine, theirs = tracking.create_experiment("alices"), tracking.create_experiment("bobs")
        auth_store.create_experiment_permission(mine, ALICE, "READ")
        auth_store.create_experiment_permission(theirs, BOB, "MANAGE")
        return mine, theirs

    def test_reading(self, client, experiments):
        mine, theirs = experiments
        assert _call(client, ALICE, "get_experiment", experiment_id=mine)[0]
        succeeded, text = _call(client, ALICE, "get_experiment", experiment_id=theirs)
        assert not succeeded and "bobs" not in text

    def test_a_search_returns_only_what_the_caller_can_read(self, client, experiments):
        succeeded, text = _call(client, ALICE, "search_experiments")
        assert succeeded and "alices" in text and "bobs" not in text
        succeeded, text = _call(client, ADMIN, "search_experiments")
        assert succeeded and "alices" in text and "bobs" in text

    def test_deleting_takes_more_than_reading(self, client, experiments, tracking):
        mine, theirs = experiments
        assert not _call(client, ALICE, "delete_experiment", experiment_id=mine)[0]
        assert not _call(client, ALICE, "delete_experiment", experiment_id=theirs)[0]
        assert {tracking.get_experiment(e).lifecycle_stage for e in experiments} == {"active"}
        assert _call(client, ADMIN, "delete_experiment", experiment_id=mine)[0]
        assert tracking.get_experiment(mine).lifecycle_stage == "deleted"

    def test_what_a_caller_creates_is_theirs(self, client, auth_store, tracking):
        assert _call(client, ALICE, "create_experiment", experiment_name="new")[0]
        created = tracking.get_experiment_by_name("new").experiment_id
        assert auth_store.get_experiment_permission(created, ALICE).permission == "MANAGE"
        assert not _call(client, BOB, "get_experiment", experiment_id=created)[0]

    def test_a_caller_cannot_act_as_someone_else(self, client, experiments, tracking):
        """Not with a tag that names a user, and not with a header."""
        _, theirs = experiments
        assert _call(client, BOB, "create_run", experiment_id=theirs, tags={"mlflow.user": ALICE})[0]
        run = tracking.search_runs([theirs], "", 1, 10)[0]
        assert run.data.tags["mlflow.user"] == BOB and run.info.user_id != ALICE
        for header in ("x-forwarded-user", "x-mlflow-user", "x-remote-user", "mlflow_oidc_auth"):
            assert not _call(client, ALICE, "get_experiment", headers={header: BOB}, experiment_id=theirs)[0]

    def test_two_credentials_are_refused(self, client, experiments):
        """One would pass this server's check, the other could reach the tool."""
        one, other = (basic(user, PASSWORDS[user])["Authorization"] for user in (ALICE, BOB))
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_experiment", "arguments": {"experiment_id": experiments[1]}}},
            headers=[("authorization", one), ("authorization", other)],
        )
        assert "bobs" not in response.text

    def test_under_the_static_prefix(self, tracking, auth_store, monkeypatch):
        monkeypatch.setenv("_MLFLOW_STATIC_PREFIX", "/ml")
        with TestClient(_app(monkeypatch), headers=MCP_HEADERS, base_url="http://localhost") as client:
            assert _rpc(client, "tools/list", path="/ml/mcp").status_code == 401
            assert _rpc(client, "tools/list", path="/ml/mcp", user=ALICE).status_code == 200
            assert _rpc(client, "tools/list", user=ALICE).status_code == 404

    def test_a_tool_works_under_the_static_prefix(self, request, tmp_path):
        """MLflow gives its Flask routes their prefix on import, so this runs itself again in a new process."""
        if os.environ.get("_MLFLOW_STATIC_PREFIX") != "/ml":
            root = Path(__file__).parents[3]
            env = {**os.environ, "_MLFLOW_STATIC_PREFIX": "/ml", "PYTHONPATH": str(root), "OIDC_USERS_DB_URI": f"sqlite:///{tmp_path / 'default.db'}"}
            name = f"{__file__}::{type(self).__name__}::{request.node.name}"
            command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(root), name]
            done = subprocess.run(command, env=env, cwd=tmp_path, capture_output=True, text=True, timeout=300)
            assert done.returncode == 0 and "1 passed" in done.stdout, done.stdout[-3000:] + done.stderr[-1000:]
            return
        client, (mine, theirs) = request.getfixturevalue("client"), request.getfixturevalue("experiments")
        assert _call(client, ALICE, "get_experiment", path="/ml/mcp", experiment_id=mine)[0]
        assert not _call(client, ALICE, "get_experiment", path="/ml/mcp", experiment_id=theirs)[0]

    def test_a_preflight_is_refused_as_documented(self, tracking, monkeypatch):
        monkeypatch.setenv("MLFLOW_SERVER_CORS_ALLOWED_ORIGINS", "https://ui.example")
        with TestClient(_app(monkeypatch), base_url="http://localhost") as client:
            headers = {"origin": "https://ui.example", "access-control-request-method": "POST", "access-control-request-headers": "authorization"}
            response = client.options("/mcp", headers=headers)
        assert response.status_code == 401 and "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("workspaces", [True], indirect=True)
class TestWorkspaces:
    @pytest.fixture
    def names(self, tracking, auth_store):
        from mlflow.utils.workspace_context import ServerWorkspaceContext

        for workspace, name in (("team-a", "in-a"), ("team-b", "in-b")):
            with ServerWorkspaceContext(workspace):
                tracking.create_experiment(name)
        auth_store.create_workspace_permission("team-a", ALICE, "READ")
        auth_store.create_workspace_permission("team-b", BOB, "READ")

    @pytest.mark.parametrize("how", ["header", "argument"])
    def test_a_tool_works_in_the_workspace_named(self, client, names, how):
        def search(user, workspace):
            named = {"headers": {"x-mlflow-workspace": workspace}} if how == "header" else {"workspace": workspace}
            return _call(client, user, "search_experiments", **named)[1]

        assert "in-a" in search(ALICE, "team-a")
        assert "in-b" in search(BOB, "team-b")
        for text in (search(ALICE, "team-b"), search(BOB, "team-a")):
            assert "in-a" not in text and "in-b" not in text

    def test_the_argument_cannot_borrow_the_headers_workspace(self, client, names):
        _, text = _call(client, ALICE, "search_experiments", headers={"x-mlflow-workspace": "team-a"}, workspace="team-b")
        assert "in-b" not in text and "in-a" not in text

    def test_a_tool_call_does_not_hold_up_demo_generation(self, client, names, monkeypatch):
        """Its own request takes a place in the gate; the outer one must not hold a second."""
        seen = []
        original = type(REQUEST_GATE).enter_shared

        async def enter(self):
            seen.append(self._shared)
            await original(self)

        monkeypatch.setattr(type(REQUEST_GATE), "enter_shared", enter)
        assert _call(client, ALICE, "search_experiments", headers={"x-mlflow-workspace": "team-a"})[0]
        assert seen and set(seen) == {0}


class TestServing:
    def test_off_by_default(self, tracking, monkeypatch):
        app = _app(monkeypatch, enabled=False)
        assert not any(getattr(route, "path", None) == "/mcp" for route in app.routes)
        with TestClient(app, headers=MCP_HEADERS, base_url="http://localhost") as client:
            assert _rpc(client, "tools/list", user=ALICE).status_code == 404
        assert not bypasses_gate({"type": "http", "app": app, "path": "/mcp", "root_path": ""})

    def test_the_route_has_a_validator(self, tracking, monkeypatch):
        app = _app(monkeypatch)
        assert _find_fastapi_validator("/mcp") is not None
        assert "/mcp" not in dict(unvalidated_routes(app))
        assert _find_fastapi_validator("/mcp/x") is None and _find_fastapi_validator("/mcpx") is None

    @pytest.mark.parametrize("failure", [ImportError("fastmcp"), ValueError("bad setting")])
    def test_a_server_that_cannot_offer_it_still_starts(self, tracking, monkeypatch, caplog, failure):
        def fail(*_):
            raise failure

        monkeypatch.setattr("mlflow.mcp.http_server.create_server_mcp_app", fail)
        monkeypatch.setattr("mlflow_oidc_auth.middleware.mcp_http.logger.propagate", True, raising=False)
        app = _app(monkeypatch)
        with TestClient(app, headers=MCP_HEADERS, base_url="http://localhost") as client:
            assert _rpc(client, "tools/list", user=ALICE).status_code == 404
        assert "/mcp is not served" in caplog.text

    def test_an_invalid_forwarded_header_setting_is_not_served(self, tracking, monkeypatch):
        monkeypatch.setenv("MLFLOW_SERVER_MCP_EXTRA_FORWARDED_HEADERS", "cookie")
        assert not any(getattr(route, "path", None) == "/mcp" for route in _app(monkeypatch).routes)
