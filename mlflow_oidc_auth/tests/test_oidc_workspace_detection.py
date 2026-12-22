"""Workspace detection at login: ``_assign_login_workspaces`` in ``routers/auth.py``.

Verifies, against the real function:
- Plugin-based workspace detection via OIDC_WORKSPACE_DETECTION_PLUGIN (and only it, when set)
- Claim fallback via OIDC_WORKSPACE_CLAIM_NAME: one string, or a list, each name once
- Assignment via store.create_workspace_permission, only on a workspace that exists
- Idempotent handling of existing permissions; other failures warned about
- Plugin error resilience: the warning names the error type only, the login continues
"""

import asyncio
import sys
import threading
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_ALREADY_EXISTS

from mlflow_oidc_auth.routers import auth as auth_router
from mlflow_oidc_auth.utils import grant_context

PLUGIN = "mlflow_oidc_auth_test_workspace_plugin"


@pytest.fixture
def assigned(monkeypatch):
    """Every workspace exists; returns the ``create_workspace_permission`` mock."""
    from mlflow.server import handlers

    import mlflow_oidc_auth.store as store_module

    monkeypatch.setattr(handlers, "_get_workspace_store", lambda *a, **k: SimpleNamespace(get_workspace=lambda name: SimpleNamespace(name=name)))
    plugin_store = MagicMock()
    monkeypatch.setattr(store_module, "store", plugin_store)
    # Nobody holds anything yet; what an existing permission changes is tested on a real store in
    # test_workspace_rules.py::TestLoginDefaultPermission.
    monkeypatch.setattr(grant_context, "resolve_workspace_permission", lambda username, workspace, **kwargs: (None, False))
    for name, value in {
        "OIDC_WORKSPACE_DETECTION_PLUGIN": None,
        "OIDC_WORKSPACE_CLAIM_NAME": "workspace",
        "OIDC_WORKSPACE_DEFAULT_PERMISSION": "NO_PERMISSIONS",
        "OIDC_WORKSPACE_AUTO_CREATE_LIMIT": 10,
    }.items():
        monkeypatch.setattr(auth_router.config, name, value, raising=False)
    return plugin_store.create_workspace_permission


@pytest.fixture
def plugin(monkeypatch):
    module = ModuleType(PLUGIN)
    module.get_user_workspaces = MagicMock(return_value=["ws-alpha", "ws-beta"])
    monkeypatch.setitem(sys.modules, PLUGIN, module)
    monkeypatch.setattr(auth_router.config, "OIDC_WORKSPACE_DETECTION_PLUGIN", PLUGIN, raising=False)
    return module


def _assign(userinfo=None, access_token="tok-123", username="alice@example.com"):
    """As the OIDC callback does it: the plugin (when configured) off the event loop first, then the assignment."""
    detected = None
    if auth_router.config.OIDC_WORKSPACE_DETECTION_PLUGIN:
        detected = asyncio.run(auth_router._detect_login_workspaces(access_token))
    auth_router._assign_login_workspaces(userinfo or {}, detected, username, actor="oidc:default")


class TestWorkspaceDetectionPlugin:
    def test_plugin_called_with_access_token(self, assigned, plugin):
        _assign({"workspace": ["ignored"]}, access_token="my-token")

        plugin.get_user_workspaces.assert_called_once_with("my-token")
        assert [c.args for c in assigned.call_args_list] == [
            ("ws-alpha", "alice@example.com", "NO_PERMISSIONS"),
            ("ws-beta", "alice@example.com", "NO_PERMISSIONS"),
        ]

    def test_without_an_access_token_the_plugin_assigns_nothing_and_the_claim_is_not_used(self, assigned, plugin):
        _assign({"workspace": ["claimed"]}, access_token=None)

        plugin.get_user_workspaces.assert_not_called()
        assigned.assert_not_called()

    def test_plugin_error_logged_as_a_warning_without_its_message(self, assigned, plugin, caplog):
        plugin.get_user_workspaces.side_effect = ValueError("bad token tok-123")

        with caplog.at_level("WARNING"):
            _assign()

        assigned.assert_not_called()
        [record] = [r for r in caplog.records if "Workspace detection plugin error" in r.getMessage()]
        assert "ValueError" in record.getMessage() and "tok-123" not in record.getMessage()

    def test_a_plugin_returning_one_string_is_one_workspace(self, assigned, plugin):
        plugin.get_user_workspaces.return_value = "acme"

        _assign()

        assigned.assert_called_once_with("acme", "alice@example.com", "NO_PERMISSIONS")

    @pytest.mark.parametrize("value", [None, 42, {"acme": 1}])
    def test_a_plugin_returning_anything_else_assigns_nothing(self, assigned, plugin, value):
        plugin.get_user_workspaces.return_value = value

        _assign()

        assigned.assert_not_called()

    def test_the_plugin_never_runs_on_the_event_loop_thread(self, assigned, plugin):
        seen = []
        plugin.get_user_workspaces.side_effect = lambda token: seen.append(threading.current_thread().name) or ["acme"]

        _assign()

        assert seen == ["mlflow-oidc-workspace-plugin"]
        assigned.assert_called_once_with("acme", "alice@example.com", "NO_PERMISSIONS")

    def test_a_hung_plugin_is_abandoned_and_the_login_goes_on_without_its_workspaces(self, assigned, plugin, monkeypatch, caplog):
        from mlflow_oidc_auth.middleware import auth_middleware

        release = threading.Event()
        plugin.get_user_workspaces.side_effect = lambda token: release.wait(5) and ["late"]
        monkeypatch.setattr(auth_middleware, "PROVISION_WAIT_SECONDS", 0.2)

        with caplog.at_level("WARNING"):
            _assign()
        release.set()

        assigned.assert_not_called()
        assert any("did not finish in time" in r.getMessage() for r in caplog.records)

    def test_a_result_that_fails_while_being_read_gives_no_workspaces_and_never_fails_the_login(self, assigned, plugin):
        def failing():
            yield "acme"
            raise ConnectionError("page 2 failed")

        plugin.get_user_workspaces.side_effect = lambda token: failing()

        _assign()

        assigned.assert_not_called()

    def test_a_full_workspace_budget_skips_the_plugin_and_never_takes_a_group_slot(self, assigned, plugin, monkeypatch, caplog):
        from mlflow_oidc_auth.middleware import auth_middleware

        monkeypatch.setattr(auth_middleware.WORKSPACE_PLUGIN_SLOTS, "alive", auth_middleware.WORKSPACE_PLUGIN_SLOTS.limit)
        group_slots_before = auth_middleware._plugin_alive

        with caplog.at_level("WARNING"):
            _assign()

        skipped = [r for r in caplog.records if "workspace-detection calls" in r.getMessage()]
        assert [r.levelname for r in skipped] == ["WARNING"], "logged once, as a warning: the login goes on"

        plugin.get_user_workspaces.assert_not_called()
        assigned.assert_not_called()
        assert auth_middleware._plugin_alive == group_slots_before

    def test_a_workspace_call_uses_its_own_budget(self, assigned, plugin):
        from mlflow_oidc_auth.middleware import auth_middleware

        seen = []
        plugin.get_user_workspaces.side_effect = lambda token: seen.append((auth_middleware._plugin_alive, auth_middleware.WORKSPACE_PLUGIN_SLOTS.alive)) or [
            "acme"
        ]

        _assign()

        assert seen == [(0, 1)]
        assert auth_middleware.WORKSPACE_PLUGIN_SLOTS.alive == 0

    def test_a_saml_login_with_a_plugin_configured_gets_no_workspaces(self, assigned, plugin):
        """SAML has no access token: the plugin is not run, and the claim is not used instead."""
        auth_router._assign_login_workspaces({"workspace": ["claimed"]}, None, "alice@example.com", actor="saml:default")

        plugin.get_user_workspaces.assert_not_called()
        assigned.assert_not_called()


class TestWorkspaceDetectionClaim:
    def test_string_claim_converted_to_list(self, assigned):
        _assign({"workspace": "single-ws"}, username="bob@example.com")

        assigned.assert_called_once_with("single-ws", "bob@example.com", "NO_PERMISSIONS")

    def test_list_claim_used_in_order_each_name_once(self, assigned):
        _assign({"workspace": ["ws-1", "ws-2", "ws-1"]})

        assert [c.args[0] for c in assigned.call_args_list] == ["ws-1", "ws-2"]

    def test_custom_claim_name(self, assigned, monkeypatch):
        monkeypatch.setattr(auth_router.config, "OIDC_WORKSPACE_CLAIM_NAME", "org", raising=False)

        _assign({"org": "my-org", "workspace": "other"})

        assigned.assert_called_once_with("my-org", "alice@example.com", "NO_PERMISSIONS")

    @pytest.mark.parametrize("userinfo", [{}, {"workspace": []}, {"workspace": ""}, {"workspace": ["", None]}])
    def test_no_names_no_workspaces(self, assigned, userinfo):
        _assign(userinfo)

        assigned.assert_not_called()


class TestWorkspaceAutoAssign:
    def test_default_permission_configurable(self, assigned, monkeypatch):
        monkeypatch.setattr(auth_router.config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", "READ", raising=False)

        _assign({"workspace": "ws-x"})

        assigned.assert_called_once_with("ws-x", "alice@example.com", "READ")

    def test_existing_permission_silently_ignored(self, assigned, caplog):
        assigned.side_effect = MlflowException("exists", RESOURCE_ALREADY_EXISTS)

        with caplog.at_level("WARNING"):
            _assign({"workspace": "ws-x"})

        assert not [r for r in caplog.records if "Could not assign" in r.getMessage()]

    def test_any_other_assignment_failure_is_warned_about(self, assigned, caplog):
        assigned.side_effect = RuntimeError("database is locked")

        with caplog.at_level("WARNING"):
            _assign({"workspace": "ws-x"})

        assert [r for r in caplog.records if "Could not assign" in r.getMessage()]

    def test_an_unreachable_workspace_store_assigns_nothing_and_says_so(self, assigned, monkeypatch, caplog):
        from mlflow.server import handlers

        def unreachable(*a, **k):
            raise RuntimeError("not configured")

        monkeypatch.setattr(handlers, "_get_workspace_store", unreachable)

        with caplog.at_level("WARNING"):
            _assign({"workspace": ["acme", "beta"]})

        assigned.assert_not_called()
        [record] = [r for r in caplog.records if "Cannot access MLflow's workspace store" in r.getMessage()]
        assert "do not exist" not in record.getMessage()


class TestConfigEntries:
    """Verify config entries exist with correct defaults."""

    def test_oidc_workspace_claim_name_default(self):
        from mlflow_oidc_auth.config import config

        assert config.OIDC_WORKSPACE_CLAIM_NAME == "workspace"

    def test_oidc_workspace_detection_plugin_default(self):
        from mlflow_oidc_auth.config import config

        assert config.OIDC_WORKSPACE_DETECTION_PLUGIN is None

    def test_oidc_workspace_default_permission_default(self):
        from mlflow_oidc_auth.config import config

        assert config.OIDC_WORKSPACE_DEFAULT_PERMISSION == "NO_PERMISSIONS"

    def test_oidc_workspace_auto_create_limit_default(self):
        from mlflow_oidc_auth.config import config

        assert config.OIDC_WORKSPACE_AUTO_CREATE_LIMIT == 10
