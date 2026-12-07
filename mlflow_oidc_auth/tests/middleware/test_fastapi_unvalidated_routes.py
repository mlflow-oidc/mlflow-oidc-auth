"""FastAPI routes that are neither the plugin's own nor covered by a validator are refused.

MLflow's FastAPI routers are included in the plugin's application and never pass through the
Flask ``before_request_hook``. A route MLflow adds to one of them outside the path its validator
covers would otherwise reach its handler unchecked. These tests prove the middleware refuses
such a route to non-admins, and that the served application has none (the FastAPI twin of
``tests/hooks/test_validator_coverage_sweep.py``).
"""

import logging
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute
from starlette.requests import Request as StarletteRequest
from starlette.responses import JSONResponse
from starlette.routing import Match, Mount
from starlette.websockets import WebSocketDisconnect

from fastapi import APIRouter, FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from mlflow_oidc_auth.entities.auth_context import AUTH_CONTEXT_KEY, AuthContext
from mlflow_oidc_auth.middleware import fastapi_permission_middleware as permission_middleware
from mlflow_oidc_auth.middleware.fastapi_permission_middleware import (
    UnreadableRoute,
    _dispatched_route,
    _find_fastapi_validator,
    _is_unvalidated_route,
    add_fastapi_permission_middleware,
    expected_mlflow_routes,
    websocket_routes,
    is_plugin_route,
    iter_served_routes,
    missed_mlflow_routes,
    prime_unvalidated_routes,
    unvalidated_routes,
)

_FOREIGN_MODULE = "mlflow.server.some_future_api"


def _foreign(endpoint):
    """Make ``endpoint`` look like it was defined in MLflow rather than in the plugin."""
    endpoint.__module__ = _FOREIGN_MODULE
    return endpoint


def _app(username=None, is_admin=False, *, foreign_prefix="", plugin_first=False):
    app = FastAPI()
    router = APIRouter()

    if plugin_first:
        # A plugin route registered before an unvalidated MLflow route whose pattern also matches it.
        @app.get("/ajax-api/3.0/mlflow/future-thing/plugin")
        async def plugin_route_first():
            return {"plugin": True}

    async def unmapped_any(rest: str):
        return {"rest": rest}

    async def unmapped_head():
        return {}

    router.add_api_route("/ajax-api/3.0/mlflow/catch-all/{rest:path}", _foreign(unmapped_any), methods=["GET", "POST"], include_in_schema=False)
    router.add_api_route("/ajax-api/3.0/mlflow/heady", _foreign(unmapped_head), methods=["HEAD"])

    async def unmapped_list():
        return {"secrets": ["tenant-a", "tenant-b"]}

    async def unmapped_delete():
        return {"deleted": True}

    router.add_api_route("/ajax-api/3.0/mlflow/future-thing", _foreign(unmapped_list), methods=["GET"])
    router.add_api_route("/ajax-api/3.0/mlflow/future-thing/{name}", _foreign(unmapped_delete), methods=["DELETE"])
    app.include_router(router, prefix=foreign_prefix)

    async def validated_otel():
        return {"traces": []}

    app.add_api_route("/v1/traces", _foreign(validated_otel), methods=["GET"])

    @app.get("/oidc/plugin-own")
    async def plugin_own():
        # Defined in this test module, i.e. inside the plugin package: authorizes in its dependencies.
        return {"plugin": True}

    add_fastapi_permission_middleware(app)

    if username is not None:

        @app.middleware("http")
        async def inject(request: Request, call_next):
            request.state.username = username
            request.state.is_admin = is_admin
            request.scope[AUTH_CONTEXT_KEY] = AuthContext(username=username, is_admin=is_admin)
            return await call_next(request)

    return app


class TestUnvalidatedRoutesAreRefused:
    def test_non_admin_gets_403_and_the_handler_does_not_run(self):
        client = TestClient(_app("alice"))
        response = client.get("/ajax-api/3.0/mlflow/future-thing")
        assert response.status_code == 403
        assert "tenant-a" not in response.text
        assert response.json()["error_code"] == "PERMISSION_DENIED"

    def test_non_admin_write_is_refused(self):
        client = TestClient(_app("alice"))
        response = client.delete("/ajax-api/3.0/mlflow/future-thing/x")
        assert response.status_code == 403

    def test_route_under_a_router_prefix_is_refused(self):
        client = TestClient(_app("alice", foreign_prefix="/api/3.0"))
        assert client.get("/api/3.0/ajax-api/3.0/mlflow/future-thing").status_code == 403

    def test_unauthenticated_gets_401(self):
        client = TestClient(_app(None))
        assert client.get("/ajax-api/3.0/mlflow/future-thing").status_code == 401

    def test_admin_is_allowed(self):
        client = TestClient(_app("root", is_admin=True))
        response = client.get("/ajax-api/3.0/mlflow/future-thing")
        assert response.status_code == 200
        assert response.json() == {"secrets": ["tenant-a", "tenant-b"]}

    def test_plugin_routes_are_not_affected(self):
        client = TestClient(_app("alice"))
        assert client.get("/oidc/plugin-own").status_code == 200

    def test_an_unknown_path_is_not_turned_into_403(self):
        client = TestClient(_app("alice"))
        assert client.get("/ajax-api/3.0/mlflow/nothing-here").status_code == 404

    def test_method_not_served_by_the_unvalidated_route_is_not_refused_by_it(self):
        client = TestClient(_app("alice"))
        # Only DELETE is unvalidated at this path; GET falls through to the router (405).
        assert client.get("/ajax-api/3.0/mlflow/future-thing/x").status_code == 405

    def test_api_docs_stay_open_to_a_signed_in_non_admin(self):
        """FastAPI's docs routes are unprotected by policy (anonymous may open them)."""
        client = TestClient(_app("alice"))
        assert client.get("/openapi.json").status_code == 200

    def test_path_convertor_route_is_refused_at_any_depth(self):
        client = TestClient(_app("alice"))
        assert client.get("/ajax-api/3.0/mlflow/catch-all/a/b/c").status_code == 403
        assert client.post("/ajax-api/3.0/mlflow/catch-all/x").status_code == 403

    def test_head_route_is_refused(self):
        client = TestClient(_app("alice"))
        assert client.head("/ajax-api/3.0/mlflow/heady").status_code == 403

    def test_trailing_slash_never_reaches_the_handler(self):
        client = TestClient(_app("alice"))
        response = client.get("/ajax-api/3.0/mlflow/future-thing/", follow_redirects=True)
        assert response.status_code == 403
        assert "tenant-a" not in response.text

    def test_a_route_the_router_serves_first_is_not_refused(self):
        """Dispatch order decides: a plugin route registered earlier serves the request."""
        client = TestClient(_app("alice", plugin_first=True))
        assert client.get("/ajax-api/3.0/mlflow/future-thing/plugin").status_code == 200
        response = client.delete("/ajax-api/3.0/mlflow/future-thing/plugin")
        assert response.status_code == 403

    def test_without_an_application_in_scope_it_fails_closed(self):
        request = SimpleNamespace(scope={}, method="GET")
        assert _is_unvalidated_route(request, "/anything") is True

    def test_unvalidated_routes_lists_only_the_foreign_unmapped_ones(self):
        found = {(path, tuple(sorted(methods))) for path, methods in unvalidated_routes(_app("alice"))}
        assert found == {
            ("/ajax-api/3.0/mlflow/future-thing", ("GET",)),
            ("/ajax-api/3.0/mlflow/future-thing/{name}", ("DELETE",)),
            ("/ajax-api/3.0/mlflow/catch-all/{rest:path}", ("GET", "POST")),
            ("/ajax-api/3.0/mlflow/heady", ("HEAD",)),
        }

    def test_refused_routes_are_logged_once_at_priming(self, caplog):
        app = _app("alice")
        with caplog.at_level(logging.WARNING):
            prime_unvalidated_routes(app)
            prime_unvalidated_routes(app)
            TestClient(app).get("/ajax-api/3.0/mlflow/future-thing")
        messages = [r.getMessage() for r in caplog.records if "without a validator" in r.getMessage()]
        assert len(messages) == 1
        assert "GET /ajax-api/3.0/mlflow/future-thing" in messages[0]


class TestOtherRouteKinds:
    def test_a_foreign_mount_is_refused(self):
        app = _app("alice")
        sub = FastAPI()

        @sub.get("/x")
        async def sub_x():
            return {"sub": True}

        app.router.routes.insert(0, Mount("/ajax-api/3.0/mlflow/sub", app=sub))
        assert TestClient(app).get("/ajax-api/3.0/mlflow/sub/x").status_code == 403
        assert TestClient(_app("root", is_admin=True)).get("/oidc/plugin-own").status_code == 200

    def test_an_unreadable_route_refuses_what_it_would_serve(self):
        app = _app("alice")

        class OddRoute:
            """A route kind the walk cannot read, which claims every request."""

            def matches(self, scope):
                return Match.FULL, {}

            async def handle(self, scope, receive, send):
                await JSONResponse({"odd": True})(scope, receive, send)

        app.router.routes.insert(0, OddRoute())
        assert ("", None) in unvalidated_routes(app)
        assert TestClient(app).get("/oidc/plugin-own").status_code == 403

    def test_an_unreadable_route_that_does_not_match_is_not_blamed(self):
        app = _app("alice")

        class SilentRoute:
            def matches(self, scope):
                return Match.NONE, {}

        app.router.routes.insert(0, SilentRoute())
        assert TestClient(app).get("/oidc/plugin-own").status_code == 200

    def test_a_route_with_a_colliding_unprotected_prefix_is_still_refused(self):
        app = _app("alice")

        async def health_details():
            return {"secret": "x"}

        app.router.routes.insert(0, APIRoute("/health/details", _foreign(health_details), methods=["GET"]))
        assert TestClient(app).get("/health/details").status_code == 403

    def test_an_anonymous_request_on_an_unprotected_path_is_refused(self):
        """AuthMiddleware lets anonymous requests through on unprotected paths; the check still applies."""
        app = _app(None)

        async def health_details():
            return {"secret": "x"}

        app.router.routes.insert(0, APIRoute("/health/details", _foreign(health_details), methods=["GET"]))
        client = TestClient(app)
        response = client.get("/health/details")
        assert response.status_code == 401
        assert "secret" not in response.text
        assert client.get("/openapi.json").status_code == 200

    def test_a_route_added_to_an_included_router_after_the_first_request_is_judged(self):
        """The cache notices a routes list growing, the application's or a nested router's."""
        app = _app("alice")
        client = TestClient(app)
        prime_unvalidated_routes(app)
        assert client.get("/oidc/plugin-own").status_code == 200
        nested = [r.original_router for r in app.router.routes if getattr(r, "original_router", None) is not None]
        target = nested[0] if nested else app  # FastAPI >= 0.140 serves the included router live; earlier copies

        async def late():
            return {"late": True}

        target.add_api_route("/ajax-api/3.0/mlflow/late-nested", _foreign(late), methods=["GET"])
        assert client.get("/ajax-api/3.0/mlflow/late-nested").status_code == 403

    def test_a_route_added_after_the_first_request_is_judged(self):
        app = _app("alice")
        client = TestClient(app)
        assert client.get("/oidc/plugin-own").status_code == 200

        async def late():
            return {"late": True}

        app.add_api_route("/ajax-api/3.0/mlflow/late", _foreign(late), methods=["GET"])
        assert client.get("/ajax-api/3.0/mlflow/late").status_code == 403

    @staticmethod
    def _ws_app(*, nested=False, mounted=False, plugin=False):
        app = FastAPI()

        async def ws(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_text("tenant-data")
            await websocket.close()

        endpoint = ws if plugin else _foreign(ws)
        if mounted:
            sub = FastAPI()
            sub.add_api_websocket_route("/ws", endpoint)
            app.mount("/ajax-api/3.0/mlflow/sub", sub)
        elif nested:
            router = APIRouter()
            router.add_api_websocket_route("/ws", endpoint)
            app.include_router(router, prefix="/ajax-api/3.0/mlflow")
        else:
            app.add_api_websocket_route("/ajax-api/3.0/mlflow/ws", endpoint)
        add_fastapi_permission_middleware(app)
        return app

    @pytest.mark.parametrize("layout", ["direct", "nested", "mounted"])
    def test_a_foreign_websocket_handshake_is_refused(self, layout):
        app = self._ws_app(nested=layout == "nested", mounted=layout == "mounted")
        path = "/ajax-api/3.0/mlflow/sub/ws" if layout == "mounted" else "/ajax-api/3.0/mlflow/ws"
        with pytest.raises(WebSocketDisconnect) as refused:
            with TestClient(app).websocket_connect(path) as conn:
                conn.receive_text()
        assert refused.value.code == 1008

    def test_even_a_plugin_websocket_route_is_refused(self):
        """No layer authenticates websockets, so the plugin's own would be served to anyone."""
        with pytest.raises(WebSocketDisconnect) as refused:
            with TestClient(self._ws_app(plugin=True)).websocket_connect("/ajax-api/3.0/mlflow/ws") as conn:
                conn.receive_text()
        assert refused.value.code == 1008

    def test_a_refused_route_with_its_own_matching_is_resolved_precisely(self):
        """A pattern cannot predict a custom ``matches()``, so it must not short-circuit the check."""
        app = _app("alice")

        class EncodedRoute(APIRoute):
            def matches(self, scope):
                if scope.get("type") == "http" and scope.get("raw_path", b"").endswith(b"%2Fsecret"):
                    return Match.FULL, {"endpoint": self.endpoint, "path_params": {}}
                return Match.NONE, {}

        async def secret():
            return {"secret": True}

        app.router.routes.insert(0, EncodedRoute("/never-matches-this-pattern", _foreign(secret), methods=["GET"]))
        client = TestClient(app)
        assert client.get("/ajax-api/3.0/mlflow/x%2Fsecret").status_code == 403
        assert client.get("/oidc/plugin-own").status_code == 200

    def test_a_same_length_swap_is_noticed(self):
        app = _app("alice")
        client = TestClient(app)
        assert client.get("/oidc/plugin-own").status_code == 200
        index = next(i for i, r in enumerate(app.router.routes) if getattr(r, "path", None) == "/oidc/plugin-own")

        async def swapped():
            return {"swapped": True}

        app.router.routes[index] = APIRoute("/oidc/plugin-own", _foreign(swapped), methods=["GET"])
        assert client.get("/oidc/plugin-own").status_code == 403

    def test_unprotected_paths_keep_answering_when_the_routes_cannot_be_read(self, monkeypatch):
        """Degraded rule: login, callback and health probes stay open; everything else is refused."""
        anonymous = _app(None)

        @anonymous.get("/health/live")
        async def live():
            return {"ok": True}

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(permission_middleware, "_route_table", broken)
        assert TestClient(anonymous).get("/health/live").status_code == 200
        assert TestClient(anonymous).get("/openapi.json").status_code == 200
        alice = TestClient(_app("alice"))
        assert alice.get("/oidc/plugin-own").status_code == 200  # the plugin's own routes authorize themselves
        assert alice.get("/ajax-api/3.0/mlflow/future-thing").status_code == 403

    def test_degraded_mode_does_not_open_a_foreign_route_under_an_unprotected_prefix(self, monkeypatch):
        app = _app(None)

        async def diagnostics():
            return {"secret": "x"}

        app.router.routes.insert(0, APIRoute("/health/diagnostics", _foreign(diagnostics), methods=["GET"]))

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(permission_middleware, "_route_table", broken)
        assert TestClient(app).get("/health/diagnostics").status_code == 401

    def test_flask_bound_requests_keep_working_when_the_routes_cannot_be_read(self, monkeypatch):
        """The Flask mount authorizes on its own, so a broken table must not take MLflow's UI and API down."""
        from flask import Flask

        from mlflow_oidc_auth.middleware.auth_aware_wsgi_middleware import AuthAwareWSGIMiddleware

        app = _app("alice")
        flask_app = Flask("degraded-test")

        @flask_app.route("/api/2.0/mlflow/experiments/search")
        def search():
            return {"experiments": []}

        app.mount("/", AuthAwareWSGIMiddleware(flask_app))

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(permission_middleware, "_route_table", broken)
        client = TestClient(app)
        assert client.get("/api/2.0/mlflow/experiments/search").status_code == 200
        assert client.get("/ajax-api/3.0/mlflow/future-thing").status_code == 403

    def test_a_refused_route_whose_path_cannot_be_compiled_is_resolved_precisely(self, monkeypatch):
        def failing_compile(path):
            raise ValueError("unsupported convertor")

        monkeypatch.setattr(permission_middleware, "compile_path", failing_compile)
        client = TestClient(_app("alice"))
        assert client.get("/ajax-api/3.0/mlflow/future-thing").status_code == 403
        assert client.get("/oidc/plugin-own").status_code == 200

    def test_a_request_that_cannot_be_resolved_is_refused_alone(self, monkeypatch):
        app = _app("alice")
        client = TestClient(app)
        real = _dispatched_route

        def flaky(routes, scope, prefix=""):
            if scope.get("path", "").endswith("/boom"):
                raise ValueError("crafted path")
            return real(routes, scope, prefix)

        monkeypatch.setattr(permission_middleware, "_dispatched_route", flaky)
        assert client.get("/ajax-api/3.0/mlflow/catch-all/boom").status_code == 403
        assert client.get("/oidc/plugin-own").status_code == 200  # the server is not degraded
        assert getattr(app.state, "mlflow_oidc_auth_route_table_failed_at", None) is None

    def test_a_wrapped_plugin_endpoint_stays_the_plugins_and_a_wrapped_mlflow_one_stays_foreign(self):
        import functools as ft

        async def plugin_handler():
            return {}

        async def mlflow_handler():
            return {}

        _foreign(mlflow_handler)

        @ft.wraps(mlflow_handler)
        async def plugin_wrapper():  # defined here, in the plugin package, around an MLflow handler
            return await mlflow_handler()

        plugin_wrapper.__module__ = "mlflow_oidc_auth.some_wrapper"
        assert is_plugin_route(SimpleNamespace(endpoint=ft.partial(plugin_handler)))
        assert not is_plugin_route(SimpleNamespace(endpoint=plugin_wrapper))

    def test_a_failed_build_is_retried_at_most_once_a_minute_and_logged_once(self, monkeypatch, caplog):
        calls = []

        def broken(app):
            calls.append(app)
            raise RuntimeError("boom")

        monkeypatch.setattr(permission_middleware, "_route_table", broken)
        client = TestClient(_app("alice"))
        with caplog.at_level(logging.ERROR):
            for _ in range(5):
                response = client.get("/ajax-api/3.0/mlflow/future-thing")
                assert response.status_code == 403
        assert len(calls) == 1
        assert sum("Could not build the FastAPI route table" in r.getMessage() for r in caplog.records) == 1

    @pytest.mark.parametrize(
        "path",
        ["/v1/tracesX", "/ajax-api/3.0/jobsX/1", "/ajax-api/3.0/mlflow/assistant-admin", "/ajax-api/3.0/mlflow/assistants/x"],
    )
    def test_a_sibling_of_a_validated_family_is_not_covered(self, path):

        assert _find_fastapi_validator(path) is None

    @pytest.mark.parametrize("path", ["/v1/traces", "/ajax-api/3.0/jobs", "/ajax-api/3.0/jobs/", "/ajax-api/3.0/mlflow/assistant/config"])
    def test_the_validated_families_stay_covered(self, path):

        assert _find_fastapi_validator(path) is not None

    def test_a_refusal_is_logged_once_per_route(self, caplog):
        app = _app("alice")
        client = TestClient(app)
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                response = client.delete("/ajax-api/3.0/mlflow/future-thing/x")
        assert response.status_code == 403
        refusals = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Refusing non-admin requests")]
        assert refusals == ["Refusing non-admin requests to DELETE /ajax-api/3.0/mlflow/future-thing/{name}: no validator covers this FastAPI route"]


class TestPriming:
    def test_priming_never_stops_the_server_and_requests_fail_closed(self, caplog, monkeypatch):
        app = _app("alice")

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(permission_middleware, "_route_table", broken)
        with caplog.at_level(logging.ERROR):
            prime_unvalidated_routes(app)
        assert any("Could not build the FastAPI route table" in r.getMessage() for r in caplog.records)
        client = TestClient(app)
        assert client.get("/ajax-api/3.0/mlflow/future-thing").status_code == 403
        assert client.get("/oidc/plugin-own").status_code == 200

    def test_a_walk_that_misses_mlflow_routes_is_reported(self, caplog):
        app = FastAPI()  # API docs on, MLflow's routers importable but not included
        with caplog.at_level(logging.WARNING):
            prime_unvalidated_routes(app)
        assert any("Route walk missed" in r.getMessage() for r in caplog.records)

    def test_no_report_when_mlflow_has_no_fastapi_routers(self, caplog, monkeypatch):
        def missing(name):
            raise ImportError(name)

        monkeypatch.setattr(permission_middleware.importlib, "import_module", missing)
        with caplog.at_level(logging.WARNING):
            prime_unvalidated_routes(FastAPI())
        assert not any("Route walk missed" in r.getMessage() for r in caplog.records)


def _scope(app, path, method="GET", root_path=""):
    return {"type": "http", "path": path, "raw_path": path.encode(), "method": method, "root_path": root_path, "headers": [], "query_string": b"", "app": app}


class TestPrefixedIncludes:
    """Descending into an included router must agree with how FastAPI matches ``prefix + path``."""

    @staticmethod
    def _prefixed_app():
        app = FastAPI()
        router = APIRouter()

        async def by_id(item_id: str):
            return {"id": item_id}

        router.add_api_route("/{item_id}", _foreign(by_id), methods=["GET"])
        app.include_router(router, prefix="/ajax-api/3.0/mlflow/foo")
        return app

    def test_refused_behind_a_proxy_that_strips_the_forwarded_prefix(self):
        """root_path carries X-Forwarded-Prefix while path does not start with it."""
        app = self._prefixed_app()
        request = StarletteRequest(_scope(app, "/ajax-api/3.0/mlflow/foo/123", root_path="/mlflow"))
        assert _is_unvalidated_route(request, "/ajax-api/3.0/mlflow/foo/123") is True

    def test_refused_without_a_forwarded_prefix(self):
        app = self._prefixed_app()
        request = StarletteRequest(_scope(app, "/ajax-api/3.0/mlflow/foo/123"))
        assert _is_unvalidated_route(request, "/ajax-api/3.0/mlflow/foo/123") is True

    def test_a_path_running_past_the_prefix_is_not_attributed_to_the_router(self):

        app = self._prefixed_app()
        assert _dispatched_route(app.router.routes, _scope(app, "/ajax-api/3.0/mlflow/fooX/123")) is None
        served = _dispatched_route(app.router.routes, _scope(app, "/ajax-api/3.0/mlflow/foo/123"))
        assert served is not None and served[1] == "/ajax-api/3.0/mlflow/foo/{item_id}"


class TestIncludesTheWalkCannotFollow:
    def test_a_templated_include_prefix_is_refused(self):
        app = FastAPI()
        router = APIRouter()

        async def models(workspace: str):
            return {"workspace": workspace}

        router.add_api_route("/models", _foreign(models), methods=["GET"])
        app.include_router(router, prefix="/{workspace}")
        add_fastapi_permission_middleware(app)

        @app.middleware("http")
        async def inject(request: Request, call_next):
            request.state.username = "alice"
            request.state.is_admin = False
            return await call_next(request)

        assert TestClient(app).get("/ws1/models").status_code == 403

    def test_an_empty_nested_rest_is_not_normalised_to_slash(self):

        app = FastAPI()
        inner = APIRouter()

        @inner.get("/")
        async def plugin_root():
            return {}

        outer = APIRouter()
        outer.include_router(inner, prefix="")

        async def foreign_x():
            return {}

        app.include_router(outer, prefix="/x")
        app.add_api_route("/x", _foreign(foreign_x), methods=["GET"])
        served = _dispatched_route(app.router.routes, _scope(app, "/x"))
        assert served is not None and not is_plugin_route(served[0])


class TestRouteWalk:
    def test_real_nested_routers_get_their_full_prefix(self):
        """Whatever layout the installed FastAPI uses, nested include prefixes add up."""

        async def endpoint():
            return {}

        inner = APIRouter(prefix="/inner")
        inner.add_api_route("/leaf", _foreign(endpoint), methods=["GET"])
        middle = APIRouter()
        middle.include_router(inner, prefix="/middle")
        app = FastAPI()
        app.include_router(middle, prefix="/outer")
        paths = [path for route, path in iter_served_routes(app.router.routes) if not isinstance(route, UnreadableRoute) and not is_plugin_route(route)]
        assert "/outer/middle/inner/leaf" in paths
        assert ("/outer/middle/inner/leaf", frozenset({"GET"})) in unvalidated_routes(app)

    def test_nested_included_router_layout(self):
        """FastAPI >= 0.140 nests included routers; the walk must apply the include prefix."""

        async def endpoint():
            return {}

        inner = SimpleNamespace(routes=[SimpleNamespace(endpoint=_foreign(endpoint), path="/future", methods={"GET"})])
        nested = SimpleNamespace(original_router=inner, include_context=SimpleNamespace(prefix="/ajax-api/3.0/mlflow"))
        outer = SimpleNamespace(original_router=SimpleNamespace(routes=[nested]), include_context=SimpleNamespace(prefix=""))
        app = SimpleNamespace(router=SimpleNamespace(routes=[outer]))
        assert [path for _, path in iter_served_routes(app.router.routes)] == ["/ajax-api/3.0/mlflow/future"]
        assert unvalidated_routes(app) == [("/ajax-api/3.0/mlflow/future", frozenset({"GET"}))]

    def test_websocket_routes_are_reported(self):
        app = FastAPI()

        async def ws(websocket: WebSocket):
            await websocket.close()

        app.add_api_websocket_route("/ajax-api/3.0/mlflow/ws", _foreign(ws))
        assert websocket_routes(app) == ["/ajax-api/3.0/mlflow/ws"]
        assert unvalidated_routes(app) == []


class TestServedApplicationHasNoUnvalidatedRoute:
    """Every FastAPI route the plugin serves is the plugin's own or has a validator.

    When an MLflow release adds a route to one of its FastAPI routers outside its validator's path,
    this fails until the route is mapped in ``_find_fastapi_validator``. Until then the middleware
    refuses it to non-admins, so the failure means a broken feature, not an open route.
    """

    def test_no_route_reaches_mlflow_without_a_validator(self):
        from mlflow_oidc_auth.app import app

        assert unvalidated_routes(app) == []

    def test_no_websocket_route_bypasses_the_http_middleware(self):
        from mlflow_oidc_auth.app import app

        assert websocket_routes(app) == []

    def test_every_route_of_mlflows_routers_is_walked_at_its_real_path(self):
        """The walk reads the installed FastAPI's layout correctly for every MLflow router included."""
        from mlflow_oidc_auth.app import app

        assert expected_mlflow_routes()
        assert missed_mlflow_routes(app) == set()

    def test_the_real_app_refuses_an_unmapped_mlflow_route_and_nothing_else(self):
        """Against the real route table: an unmapped foreign route is refused, mapped ones are not."""
        from mlflow_oidc_auth.app import app

        async def future():
            return {}

        extra = APIRoute("/ajax-api/3.0/mlflow/not-yet-mapped", _foreign(future), methods=["GET"])
        app.router.routes.insert(0, extra)
        try:

            def refused(path, method="GET"):
                scope = {
                    "type": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "method": method,
                    "root_path": "",
                    "headers": [],
                    "query_string": b"",
                    "app": app,
                }
                return _is_unvalidated_route(StarletteRequest(scope), path)

            assert refused("/ajax-api/3.0/mlflow/not-yet-mapped") is True
            assert refused("/ajax-api/3.0/mlflow/not-yet-mapped", "POST") is False  # method mismatch: the Flask mount serves it
            assert refused("/api/2.0/mlflow/experiments/search") is False  # Flask mount
            assert refused("/gateway/openai/v1/chat/completions", "POST") is False  # validated family
            assert refused("/oidc/ui/config.json") is False  # plugin route
        finally:
            del app.router.routes[next(i for i, route in enumerate(app.router.routes) if route is extra)]
            for key in ("mlflow_oidc_auth_route_table", "mlflow_oidc_auth_route_table_failed_at"):
                if hasattr(app.state, key):
                    delattr(app.state, key)
        assert unvalidated_routes(app) == []

    def test_the_walk_sees_mlflow_routes(self):
        """Guard against the walk silently finding nothing (as it would on a FastAPI layout it misreads)."""
        from mlflow_oidc_auth.app import app

        mlflow_paths = [path for route, path in iter_served_routes(app.router.routes) if not is_plugin_route(route)]
        assert any(path.startswith("/gateway/") for path in mlflow_paths)
        assert any(path.startswith("/ajax-api/3.0/jobs") for path in mlflow_paths)
        plugin_paths = [path for route, path in iter_served_routes(app.router.routes) if is_plugin_route(route)]
        assert any(path.startswith("/api/2.0/mlflow/permissions") or path.startswith("/oidc/") for path in plugin_paths)
