"""Artifact downloads served by MLflow's FastAPI router meet the same check as on Flask (issue #551).

From MLflow 3.19 its FastAPI router serves proxied downloads. The danger of serving it is
two frameworks disagreeing about which experiment a path names, so one table of paths runs through
the real Flask hook and the real permission middleware, against a real permission store and a real
artifact root, and every decision must match.
"""

import asyncio
import threading
from urllib.parse import unquote

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from mlflow.server import app as mlflow_app

from mlflow_oidc_auth.artifact_downloads import artifact_download_router
from mlflow_oidc_auth.entities.auth_context import AUTH_CONTEXT_KEY, AuthContext
from mlflow_oidc_auth.exceptions import register_exception_handlers, register_skill_registry_exception_handlers
from mlflow_oidc_auth.hooks.before_request import before_request_hook
from mlflow_oidc_auth.middleware import AuthAwareWSGIMiddleware
from mlflow_oidc_auth.middleware.auth_aware_wsgi_middleware import STREAMED_RESPONSE_THRESHOLD_BYTES
from mlflow_oidc_auth.middleware.fastapi_permission_middleware import _find_fastapi_validator, add_fastapi_permission_middleware
from mlflow_oidc_auth.middleware.route_path import artifact_download_prefixes, artifact_transfer_path
from mlflow_oidc_auth.tests.hooks.test_artifact_fail_closed import (  # noqa: F401 - the fixtures are used by name
    ADMIN,
    ALIASED,
    EDITOR,
    OUTSIDER,
    OWN,
    OWNER,
    READER,
    VICTIM,
    artifact_root,
    permission_store,
)

HAS_ROUTER = artifact_download_router is not None
needs_router = pytest.mark.skipif(not HAS_ROUTER, reason="MLflow before 3.19 serves downloads through Flask")

BASES = ("/api/2.0/mlflow-artifacts/artifacts/", "/ajax-api/2.0/mlflow-artifacts/artifacts/")
FILE = "r1/artifacts/model.pkl"

# As sent on the wire (one percent-encoding layer is removed by the server).
PATHS = [
    f"{VICTIM}/{FILE}",
    f"{OWN}/{FILE}",
    f"{ALIASED}/{FILE}",
    # an experiment root
    VICTIM,
    f"{VICTIM}/",
    f"{VICTIM}/.",
    OWN,
    # repeated percent-encoding
    f"%31/{FILE}",
    f"%2531/{FILE}",
    f"%252531/{FILE}",
    f"%2532/{FILE}",
    f"{VICTIM}%2Fr1%2Fartifacts%2Fmodel.pkl",
    f"{VICTIM}%252Fr1",
    # "." and ".." segments
    f"./{VICTIM}/{FILE}",
    f"{OWN}/../{VICTIM}/{FILE}",
    f"{OWN}/%2e%2e/{VICTIM}/{FILE}",
    f"{OWN}/%252e%252e/{VICTIM}/{FILE}",
    f"{OWN}/./{FILE}",
    ".",
    "..",
    "%2e",
    "%252e",
    # file: schemes
    f"file:{VICTIM}/{FILE}",
    f"file:{OWN}/{FILE}",
    f"FILE:{VICTIM}/{FILE}",
    f"%66ile:{VICTIM}/{FILE}",
    f"file:///{VICTIM}/{FILE}",
    f"file://[x/{VICTIM}",
    # workspaces
    "workspaces/ws1",
    f"workspaces/ws1/{VICTIM}/{FILE}",
    f"workspaces/ws1/{OWN}/{FILE}",
    "workspaces/ws1/not-a-number",
    # backslashes, control characters, separators MLflow treats specially
    f"{OWN}\\..\\{VICTIM}\\r1",
    f"{OWN}%5C..%5C{VICTIM}",
    f"{VICTIM}/a%09b",
    f"{OWN}/a%09b",
    f"{OWN}/a%23b",
    f"{OWN}/a%3Fb",
    f"{OWN}/a;b",
    # names no experiment
    "999/r1",
    "012/r1/artifacts/model.pkl",
    "%C2%B2/r1",
    "models/foo",
    # skill uploads: no such skill
    "skills/tool/abc/SKILL.md",
    "skills/@org/tool/abc/SKILL.md",
    "skills",
    f"skills/../{VICTIM}/{FILE}",
    f"skills/%2e%2e/{VICTIM}/{FILE}",
]
USERS = (OWNER, READER, EDITOR, OUTSIDER)


@pytest.fixture(autouse=True)
def _artifact_destination(artifact_root, monkeypatch):  # noqa: F811
    monkeypatch.setenv("_MLFLOW_SERVER_ARTIFACT_DESTINATION", str(artifact_root))


def _context(username):
    return AuthContext(username=username, is_admin=username == ADMIN, workspace=None)


def _app(static_prefix=""):
    """The permission middleware in front of the download routes and MLflow's Flask app, as in ``create_app``."""
    app = FastAPI()
    register_exception_handlers(app)
    register_skill_registry_exception_handlers(app)
    if HAS_ROUTER:
        for prefix in artifact_download_prefixes():
            app.include_router(artifact_download_router, prefix=prefix)

    def flask_reached(environ, start_response):
        start_response("299 Flask", [("Content-Type", "text/plain")])
        return [environ["REQUEST_METHOD"].encode()]

    app.mount("/", AuthAwareWSGIMiddleware(flask_reached))
    add_fastapi_permission_middleware(app)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        username = request.headers.get("x-test-user")
        if username:
            request.state.username, request.state.is_admin = username, username == ADMIN
            request.scope[AUTH_CONTEXT_KEY] = _context(username)
        return await call_next(request)

    return app


def _status(app, method, raw_path, username):
    """The status the app answers, with the path decoded once as uvicorn does and otherwise untouched."""
    sent = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": unquote(raw_path),
        "raw_path": raw_path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"x-test-user", username.encode())],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
        "state": {},
    }
    messages = [{"type": "http.request", "body": b"", "more_body": False}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return next(m["status"] for m in sent if m["type"] == "http.response.start")


def _flask_allows(method, raw_path, username):
    with mlflow_app.test_request_context(raw_path, method=method, environ_base={AUTH_CONTEXT_KEY: _context(username)}):
        denied = before_request_hook()
    assert denied is None or denied.status_code == 403
    return denied is None


@needs_router
@pytest.mark.parametrize("artifact_path", PATHS)
def test_flask_and_fastapi_decide_alike(artifact_root, artifact_path):  # noqa: F811
    app = _app()
    for base in BASES:
        for user in USERS:
            allowed = _flask_allows("GET", base + artifact_path, user)
            status = _status(app, "GET", base + artifact_path, user)
            assert status != 299, "precondition: the FastAPI router serves this"
            # Past the check MLflow may still refuse the path itself, with 400 or 404 but never 403.
            assert (status != 403) == allowed, f"{artifact_path!r} for {user}: Flask allows={allowed}, FastAPI answered {status}"


@needs_router
def test_the_table_exercises_both_outcomes(artifact_root):  # noqa: F811
    app = _app()
    statuses = [_status(app, "GET", BASES[0] + path, user) for path in PATHS for user in USERS]
    assert statuses.count(200) >= 10 and statuses.count(403) >= 10


@needs_router
class TestDownloads:
    @pytest.fixture
    def client(self, artifact_root):  # noqa: F811
        return TestClient(_app(), raise_server_exceptions=False)

    @pytest.mark.parametrize("base", BASES)
    def test_a_reader_downloads(self, client, base):
        response = client.get(f"{base}{VICTIM}/{FILE}", headers={"x-test-user": READER})
        assert (response.status_code, response.text) == (200, "secret")

    @pytest.mark.parametrize("base", BASES)
    def test_without_a_grant_nothing_is_served(self, client, base):
        refused = client.get(f"{base}{VICTIM}/{FILE}", headers={"x-test-user": OUTSIDER})
        assert refused.status_code == 403 and "secret" not in refused.text

    def test_a_download_needs_no_flask_thread(self, client):
        """Every thread that serves Flask is held, as clients that read slowly would hold them."""
        from mlflow_oidc_auth.config import config
        from mlflow_oidc_auth.middleware.auth_aware_wsgi_middleware import _WSGI_EXECUTOR

        release = threading.Event()
        held = [_WSGI_EXECUTOR.submit(release.wait, 30) for _ in range(config.WSGI_THREADS)]
        try:
            assert client.get(f"{BASES[0]}{VICTIM}/{FILE}", headers={"x-test-user": READER}).text == "secret"
            assert not any(thread.done() for thread in held)
        finally:
            release.set()

    @pytest.mark.parametrize("extra, declared", [(1, False), (0, True)])
    def test_a_large_download_is_framed_as_on_flask(self, client, artifact_root, extra, declared):  # noqa: F811
        """Without ``Content-Length``, which some proxies refuse above a size."""
        content = b"x" * (STREAMED_RESPONSE_THRESHOLD_BYTES + extra)
        (artifact_root / VICTIM / "big.bin").write_bytes(content)
        url, headers = f"{BASES[0]}{VICTIM}/big.bin", {"x-test-user": READER}
        response = client.get(url, headers=headers)
        assert response.content == content
        assert ("content-length" in response.headers) is declared
        part = client.get(url, headers={**headers, "range": "bytes=0-9"})
        assert (part.status_code, part.headers["content-length"]) == (206, "10")

    def test_an_anonymous_caller_is_refused(self, client):
        assert client.get(f"{BASES[0]}{VICTIM}/{FILE}").status_code == 401

    def test_an_admin_is_not_checked(self, client):
        assert client.get(f"{BASES[0]}{VICTIM}/{FILE}", headers={"x-test-user": ADMIN}).text == "secret"

    def test_under_the_static_prefix(self, artifact_root, monkeypatch):  # noqa: F811
        monkeypatch.setenv("_MLFLOW_STATIC_PREFIX", "/ml")
        client = TestClient(_app())
        for prefix in ("", "/ml"):
            url = f"{prefix}{BASES[1]}{VICTIM}/{FILE}"
            assert client.get(url, headers={"x-test-user": READER}).text == "secret"
            assert client.get(url, headers={"x-test-user": OUTSIDER}).status_code == 403

    def test_presigned_only_mode_keeps_the_field_clients_read(self, client, monkeypatch):
        monkeypatch.setenv("MLFLOW_ARTIFACTS_PRESIGNED_ONLY", "true")
        response = client.get(f"{BASES[0]}{VICTIM}/{FILE}", headers={"x-test-user": READER})
        assert response.status_code == 403
        assert response.json()["artifacts_presigned_only"] is True

    def test_a_trailing_newline_is_refused(self, client):
        """The router would drop it, and serve a path other than the one judged."""
        assert _status(_app(), "GET", f"{BASES[0]}{VICTIM}/{FILE}%0A", READER) == 403


@pytest.mark.parametrize("method", ["PUT", "DELETE", "HEAD", *([] if HAS_ROUTER else ["GET"])])
def test_what_the_router_does_not_serve_is_left_to_the_flask_hook(artifact_root, method):  # noqa: F811
    path = f"{BASES[0]}{VICTIM}/{FILE}"
    assert _status(_app(), method, path, OUTSIDER) == 299, "it must reach the Flask mount, whose hook decides"
    assert not _flask_allows(method, path, OUTSIDER)


def test_a_reader_cannot_upload_and_an_editor_can():
    path = f"{BASES[0]}{VICTIM}/{FILE}"
    assert [_flask_allows("PUT", path, user) for user in (READER, OUTSIDER, EDITOR)] == [False, False, True]


def test_listing_multipart_and_presigned_routes_have_no_fastapi_validator():
    for prefix in ("/api", "/ajax-api"):
        for route in ("artifacts", "mpu/create/1/x", "presigned/1/x"):
            assert _find_fastapi_validator(f"{prefix}/2.0/mlflow-artifacts/{route}") is None


@needs_router
def test_another_method_served_outside_flask_is_refused():
    app = FastAPI()

    @app.post(BASES[0] + "{artifact_path:path}")
    async def later(artifact_path: str):
        return "served"

    app.mount("/", _app())
    add_fastapi_permission_middleware(app)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.username, request.state.is_admin = OWNER, False
        request.scope[AUTH_CONTEXT_KEY] = _context(OWNER)
        return await call_next(request)

    assert TestClient(app).post(f"{BASES[0]}{OWN}/x").status_code == 403


@needs_router
def test_range_requests_work_on_a_remote_store(monkeypatch):
    """Resumed and partial downloads, as Flask serves them."""
    from pathlib import Path

    class Remote:
        def get_local_path(self, path):
            return None

        def download_artifacts(self, path, destination):
            target = Path(destination) / "model.pkl"
            target.write_text("secret")
            return str(target)

    monkeypatch.setattr("mlflow.server.handlers._artifact_repo", Remote())
    response = TestClient(_app()).get(f"{BASES[0]}{VICTIM}/{FILE}", headers={"x-test-user": READER, "range": "bytes=1-3"})
    assert (response.status_code, response.text) == (206, "ecr")


def test_an_older_mlflow_keeps_downloads_on_flask(monkeypatch):
    monkeypatch.setattr("mlflow_oidc_auth.middleware.route_path._SERVES_DOWNLOADS", False)
    assert artifact_download_prefixes() == ()
    assert _find_fastapi_validator(f"{BASES[0]}{VICTIM}/{FILE}") is None


@needs_router
@pytest.mark.parametrize(
    "path, expected",
    [
        (BASES[0] + "1/x", "1/x"),
        (BASES[1] + "", ""),
        (BASES[0].rstrip("/"), None),
        ("/api/2.0/mlflow-artifacts/artifactsx/1", None),
        ("/ml" + BASES[0] + "1/x", None),
    ],
)
def test_artifact_transfer_path(path, expected):
    assert artifact_transfer_path(path) == expected
