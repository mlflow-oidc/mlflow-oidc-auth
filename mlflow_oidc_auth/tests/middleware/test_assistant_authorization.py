"""MLflow's assistant API: server-wide changes are admin-only, a message needs READ on its experiment (#537).

Driven through the real middleware over MLflow's own assistant router, so a route MLflow adds or
moves is judged at its real path. The handlers are replaced: only the decision is under test.
"""

import asyncio
import re
from unittest.mock import patch
from urllib.parse import quote

import pytest
from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from mlflow.server.assistant.api import assistant_router

from mlflow_oidc_auth.entities.auth_context import AUTH_CONTEXT_KEY, AuthContext
from mlflow_oidc_auth.middleware.fastapi_permission_middleware import add_fastapi_permission_middleware
from mlflow_oidc_auth.permissions import NO_PERMISSIONS, READ

PREFIX = "/ajax-api/3.0/mlflow/assistant"
CONFIG = f"{PREFIX}/config"
SKILLS_INSTALL = f"{PREFIX}/skills/install"
MESSAGE = f"{PREFIX}/message"
READABLE = "1"

ROUTES = sorted((method, route.path) for route in assistant_router.routes if isinstance(route, APIRoute) for method in route.methods)
ADMIN_ONLY = {("PUT", CONFIG), ("POST", SKILLS_INSTALL)}


def _client(is_admin: bool) -> TestClient:
    app = FastAPI()

    async def served():
        return {"served": True, "projects": {}, "models": []}

    for method, path in ROUTES:
        app.add_api_route(re.sub(r"\{(\w+)\}", "x", path), served, methods=[method])
    # Stands in for a route MLflow may add under these prefixes later.
    app.add_api_route(f"{PREFIX}/{{rest:path}}", served, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    add_fastapi_permission_middleware(app)

    @app.middleware("http")
    async def inject_auth_context(request: Request, call_next):
        request.state.username = "user@example.com"
        request.state.is_admin = is_admin
        request.scope[AUTH_CONTEXT_KEY] = AuthContext(username="user@example.com", is_admin=is_admin, workspace=None)
        return await call_next(request)

    return TestClient(app)


@pytest.fixture(autouse=True)
def experiment_permissions():
    def permission(experiment_id, username):
        return READ if experiment_id == READABLE else NO_PERMISSIONS

    with patch("mlflow_oidc_auth.validators._referenced.referenced_experiment_permission", side_effect=permission) as mock:
        yield mock


def _call(client, method, path, body=None):
    return client.request(method, re.sub(r"\{(\w+)\}", "x", path), json={} if body is None and method != "GET" else body)


def test_the_admin_only_routes_exist_in_mlflow():
    assert ADMIN_ONLY <= set(ROUTES)


@pytest.mark.parametrize("method, path", ROUTES)
def test_only_server_wide_changes_are_refused_to_a_non_admin(method, path):
    expected = 403 if (method, path) in ADMIN_ONLY else 200
    assert _call(_client(is_admin=False), method, path).status_code == expected


@pytest.mark.parametrize("method, path", ROUTES)
def test_an_admin_may_use_every_route(method, path):
    assert _call(_client(is_admin=True), method, path).status_code == 200


@pytest.mark.parametrize("path", [CONFIG, f"{CONFIG}/x", f"{PREFIX}/skills", f"{PREFIX}/skills/x", f"{PREFIX}/anything-new", f"{MESSAGE}/x"])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_change_mlflow_may_add_later_is_refused_too(method, path):
    assert _client(is_admin=False).request(method, path, json={}).status_code == 403


@pytest.mark.parametrize(
    "body, status",
    [
        ({"message": "hi"}, 200),
        ({"message": "hi", "experiment_id": None}, 200),
        ({"message": "hi", "experiment_id": ""}, 200),
        ({"message": "hi", "experiment_id": READABLE}, 200),
        ({"message": "hi", "experiment_id": "2"}, 403),
        ({"message": "hi", "experiment_id": 2}, 403),
        ([], 403),
    ],
)
def test_a_message_needs_read_on_the_experiment_it_names(body, status):
    assert _call(_client(is_admin=False), "POST", MESSAGE, body).status_code == status


def test_a_message_body_that_cannot_be_read_is_refused():
    response = _client(is_admin=False).post(MESSAGE, content=b"{", headers={"Content-Type": "application/json"})
    assert response.status_code == 403


def test_a_permission_lookup_that_fails_refuses_the_message(experiment_permissions):
    experiment_permissions.side_effect = RuntimeError("database is locked")
    assert _call(_client(is_admin=False), "POST", MESSAGE, {"message": "hi", "experiment_id": READABLE}).status_code == 403


def test_the_handler_still_receives_the_body_the_check_read():
    """The check reads the request body; MLflow's handler must read the same one after it."""
    app = FastAPI()

    @app.post(MESSAGE)
    async def echo(request: Request):
        return await request.json()

    add_fastapi_permission_middleware(app)

    @app.middleware("http")
    async def inject_auth_context(request: Request, call_next):
        request.state.username, request.state.is_admin = "user@example.com", False
        request.scope[AUTH_CONTEXT_KEY] = AuthContext(username="user@example.com", is_admin=False, workspace=None)
        return await call_next(request)

    body = {"message": "hi", "experiment_id": READABLE}
    assert TestClient(app).post(MESSAGE, json=body).json() == body


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_only_posting_a_message_is_open(method):
    assert _client(is_admin=False).request(method, MESSAGE, json={}).status_code == 403


@pytest.mark.parametrize("query", ["base_url=https://elsewhere.example", "base_url=", "base_url=a&base_url=b", "x=1&base%5Furl=b"])
def test_naming_a_provider_address_is_admin_only(query):
    path = f"{PREFIX}/providers/openai/models"
    assert _client(is_admin=False).get(f"{path}?{query}").status_code == 403
    assert _client(is_admin=True).get(f"{path}?{query}").status_code == 200
    assert _client(is_admin=False).get(path).status_code == 200


def _config_client(is_admin: bool, content, path: str = CONFIG) -> TestClient:
    app = FastAPI()

    @app.get(path)
    async def config():
        return content

    add_fastapi_permission_middleware(app)

    @app.middleware("http")
    async def inject_auth_context(request: Request, call_next):
        request.state.username, request.state.is_admin = "user@example.com", is_admin
        request.scope[AUTH_CONTEXT_KEY] = AuthContext(username="user@example.com", is_admin=is_admin, workspace=None)
        return await call_next(request)

    return TestClient(app)


SETTINGS = {
    "providers": {"p": {"selected": True}},
    "projects": {READABLE: {"type": "local", "location": "/srv/a"}, "2": {"type": "local", "location": "/srv/b"}},
}


def test_the_settings_show_only_readable_projects_without_their_paths():
    response = _config_client(False, SETTINGS).get(CONFIG)
    assert response.json() == {"providers": SETTINGS["providers"], "projects": {READABLE: {"type": "local"}}}


def test_an_admin_sees_the_settings_unchanged():
    assert _config_client(True, SETTINGS).get(CONFIG).json() == SETTINGS


def test_a_project_that_cannot_be_checked_is_left_out(experiment_permissions):
    experiment_permissions.side_effect = RuntimeError("database is locked")
    assert _config_client(False, SETTINGS).get(CONFIG).json()["projects"] == {}


@pytest.mark.parametrize("content", [[], {"providers": {}}, {"projects": ["2"]}])
def test_settings_in_an_unknown_shape_are_not_passed_on(content):
    assert _config_client(False, content).get(CONFIG).status_code == 500


def _status_of(app, path: str) -> int:
    """GET ``path`` (decoded) straight on the app: no route is spelled so, so there is no contract to check."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http", "path": path}
    scope |= {"raw_path": quote(path).encode(), "query_string": b"", "root_path": "", "client": ("127.0.0.1", 1), "server": ("testserver", 80)}
    scope["headers"] = [(b"host", b"testserver"), (b"x-mlflow-experiment-id", b"42")]
    asyncio.run(app(scope, receive, send))
    return next(m["status"] for m in sent if m["type"] == "http.response.start")


@pytest.mark.parametrize("suffix", ["\n", " ", "\r"])
@pytest.mark.parametrize("path", [CONFIG, f"{PREFIX}/providers/mlflow_gateway/models"])
def test_a_path_mlflow_does_not_have_is_not_served_unfiltered(path, suffix):
    assert _status_of(_config_client(False, SETTINGS, path).app, path + suffix) == 403


GATEWAY_MODELS = f"{PREFIX}/providers/mlflow_gateway/models"


def test_the_assistant_lists_only_usable_gateway_endpoints():
    def usable(name, username):
        if name == "broken":
            raise RuntimeError("database is locked")
        return name == "mine"

    with patch("mlflow_oidc_auth.middleware.fastapi_permission_middleware.can_use_gateway_endpoint", side_effect=usable):
        content = {"models": ["mine", "theirs", "broken"]}
        assert _config_client(False, content, GATEWAY_MODELS).get(GATEWAY_MODELS).json() == {"models": ["mine"]}
        assert _config_client(True, content, GATEWAY_MODELS).get(GATEWAY_MODELS).json() == content
        assert _config_client(False, {"models": "x"}, GATEWAY_MODELS).get(GATEWAY_MODELS).status_code == 500


def test_the_gateway_provider_is_called_as_mlflow_calls_it():
    from mlflow.assistant.providers.mlflow_gateway import MlflowGatewayProvider

    assert MlflowGatewayProvider().name == "mlflow_gateway"
