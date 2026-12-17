"""The interactive login runs the group-detection plugin off the event loop, under the bearer path's deadline."""

import asyncio
import threading

import pytest

from mlflow_oidc_auth.middleware import auth_middleware
from mlflow_oidc_auth.routers import auth as auth_router

PLUGIN = "mlflow_oidc_auth_test_login_group_plugin"


@pytest.fixture
def plugin(monkeypatch):
    calls = []

    def fake_call(plugin_path, access_token, token_response):
        calls.append((plugin_path, access_token, threading.current_thread().name))
        return behaviour["result"](access_token)

    behaviour = {"result": lambda token: ["mlflow-users"]}
    monkeypatch.setattr(auth_router, "call_group_detection_plugin", fake_call)
    monkeypatch.setattr(auth_router.config, "OIDC_GROUP_DETECTION_PLUGIN", PLUGIN, raising=False)
    return calls, behaviour


def test_the_plugin_runs_on_its_own_thread_with_the_token_and_response(plugin):
    calls, _ = plugin

    groups = asyncio.run(auth_router._detect_login_groups("tok-1", {"access_token": "tok-1"}))

    assert groups == ["mlflow-users"]
    assert calls == [(PLUGIN, "tok-1", "mlflow-oidc-group-plugin")]


def test_a_plugin_that_raises_refuses_the_login_and_logs_only_the_type(plugin, caplog):
    _, behaviour = plugin

    def boom(token):
        raise ValueError(f"bad token {token}")

    behaviour["result"] = boom

    with caplog.at_level("ERROR"):
        assert asyncio.run(auth_router._detect_login_groups("tok-secret", {})) is None

    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "ValueError" in messages and "tok-secret" not in messages


def test_a_hung_plugin_refuses_the_login_after_the_deadline_without_blocking_the_loop(plugin, monkeypatch):
    _, behaviour = plugin
    release = threading.Event()
    behaviour["result"] = lambda token: release.wait(5) and ["late"]
    monkeypatch.setattr(auth_middleware, "PROVISION_WAIT_SECONDS", 0.3)

    async def scenario():
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        beat = asyncio.ensure_future(heartbeat())
        try:
            return await auth_router._detect_login_groups("tok", {}), ticks
        finally:
            beat.cancel()

    groups, ticks = asyncio.run(scenario())
    release.set()

    assert groups is auth_router.GROUP_DETECTION_UNAVAILABLE
    assert ticks >= 5, "the event loop was blocked while the plugin hung"


def test_a_plugin_returning_none_means_no_groups_not_a_failure(plugin):
    """``return claims.get("groups")`` for a user with none: the group gate refuses as usual, not as an error."""
    _, behaviour = plugin
    behaviour["result"] = lambda token: None

    assert asyncio.run(auth_router._detect_login_groups("tok", {})) == []


def test_a_lazy_result_is_read_on_the_plugins_thread(plugin):
    _, behaviour = plugin
    seen = []

    def lazy(token):
        def gen():
            seen.append(threading.current_thread().name)
            yield "mlflow-users"

        return gen()

    behaviour["result"] = lazy

    assert asyncio.run(auth_router._detect_login_groups("tok", {})) == ["mlflow-users"]
    assert seen == ["mlflow-oidc-group-plugin"]


def test_every_slot_taken_is_logged_as_that_not_as_a_timeout(plugin, monkeypatch, caplog):
    monkeypatch.setattr(auth_middleware, "_plugin_alive", auth_middleware._PLUGIN_MAX_ALIVE)
    monkeypatch.setattr(auth_middleware, "PROVISION_WAIT_SECONDS", 0.1)

    with caplog.at_level("ERROR"):
        assert asyncio.run(auth_router._detect_login_groups("tok", {})) is auth_router.GROUP_DETECTION_UNAVAILABLE

    assert any("too many group-detection calls" in r.getMessage() for r in caplog.records)
