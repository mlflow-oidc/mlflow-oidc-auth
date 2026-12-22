"""Tests for OIDC workspace auto-create on login (WSOIDC-04).

Verifies that the OIDC callback auto-creates workspaces that don't exist before assigning
membership, refuses names MLflow's validator would let through as look-alikes, grants nothing on a
workspace it could not confirm or create, and respects the feature flag.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INTERNAL_ERROR, INVALID_PARAMETER_VALUE, RESOURCE_ALREADY_EXISTS, RESOURCE_DOES_NOT_EXIST


def _missing(name="ws"):
    return MlflowException(f"Workspace '{name}' not found", RESOURCE_DOES_NOT_EXIST)


class TestOidcWorkspaceAutoCreate:
    """Test workspace auto-creation during OIDC callback."""

    def _make_request_and_session(self, state="test-state"):
        """Create mock request and session for _process_oidc_callback_fastapi."""
        request = MagicMock()
        request.query_params = {
            "state": state,
            "code": "auth-code",
        }
        session = {
            "oauth_state": state,
        }
        return request, session

    def _make_config_mock(self, enable_workspaces=True, plugin=None, claim="workspace"):
        """Create mock config for workspace tests."""
        config_mock = MagicMock()
        config_mock.MLFLOW_ENABLE_WORKSPACES = enable_workspaces
        config_mock.OIDC_WORKSPACE_DETECTION_PLUGIN = plugin
        config_mock.OIDC_WORKSPACE_CLAIM_NAME = claim
        config_mock.OIDC_WORKSPACE_DEFAULT_PERMISSION = "READ"
        config_mock.OIDC_WORKSPACE_AUTO_CREATE_LIMIT = 10
        # A real registry: the callback looks the provider up here since #316 and then uses its
        # id, which a MagicMock cannot stand in for.
        from mlflow_oidc_auth.provider_registry import ProviderConfig, RegistryLoadResult

        config_mock.AUTH_PROVIDERS = RegistryLoadResult(providers=[ProviderConfig(id="default", type="oidc", audience="mlflow")], errors=[], source="legacy")
        config_mock.OIDC_GROUP_DETECTION_PLUGIN = None
        config_mock.OIDC_GROUPS_ATTRIBUTE = "groups"
        config_mock.OIDC_ADMIN_GROUP_NAME = ["admin-group"]
        config_mock.OIDC_GROUP_NAME = ["user-group"]
        config_mock.OIDC_REDIRECT_URI = "http://localhost:8000/callback"
        config_mock.OIDC_DISCOVERY_URL = "https://provider.com/.well-known/openid_configuration"
        return config_mock

    async def _login(self, mock_config_obj, mock_oauth, mock_get_ws_store, workspace_claim, mlflow_ws_store, limit=10, perm_error=None):
        """Run the callback with ``workspace_claim``; return (email, errors, plugin store mock)."""
        from mlflow_oidc_auth.routers.auth import _process_oidc_callback_fastapi

        config_mock = self._make_config_mock(enable_workspaces=True)
        config_mock.OIDC_WORKSPACE_AUTO_CREATE_LIMIT = limit
        for attr in dir(config_mock):
            if not attr.startswith("_"):
                setattr(mock_config_obj, attr, getattr(config_mock, attr))
        mock_oauth.oidc.authorize_access_token = AsyncMock(
            return_value={
                "access_token": "token",
                "id_token": "id-token",
                "userinfo": {"email": "user@example.com", "name": "Test User", "groups": ["user-group"], "workspace": workspace_claim},
            }
        )
        mock_get_ws_store.return_value = mlflow_ws_store
        request, session = self._make_request_and_session()
        with (
            patch("mlflow_oidc_auth.store.store") as mock_plugin_store,
            patch("mlflow_oidc_auth.utils.grant_context.resolve_workspace_permission", return_value=(None, False)),
            patch("mlflow_oidc_auth.user.create_user"),
            patch("mlflow_oidc_auth.user.populate_groups"),
            patch("mlflow_oidc_auth.user.update_user"),
        ):
            mock_plugin_store.create_workspace_permission.side_effect = perm_error
            email, errors = await _process_oidc_callback_fastapi(request, session)
        return email, errors, mock_plugin_store

    @pytest.mark.asyncio
    @patch("mlflow_oidc_auth.routers.auth.emit_audit_event_after_commit")
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_auto_creates_nonexistent_workspace(self, mock_config_obj, mock_oauth, mock_get_ws_store, mock_audit):
        """When OIDC callback detects a workspace that doesn't exist, it auto-creates it, audits it and grants on it."""
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.side_effect = _missing("new-ws")

        email, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, "new-ws", mlflow_ws_store)

        mlflow_ws_store.create_workspace.assert_called_once()
        ws_arg = mlflow_ws_store.create_workspace.call_args[0][0]
        assert ws_arg.name == "new-ws"
        assert ws_arg.description == ""
        plugin_store.create_workspace_permission.assert_called_once_with("new-ws", "user@example.com", "READ")
        mock_audit.assert_called_once()
        assert mock_audit.call_args.args == ("workspace.provisioned", "oidc:default")
        assert mock_audit.call_args.kwargs["resource_id"] == "new-ws"
        assert mock_audit.call_args.kwargs["detail"] == {"source": "workspace claim", "user": "user@example.com"}
        assert (email, errors) == ("user@example.com", [])

    @pytest.mark.asyncio
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_does_not_create_existing_workspace(self, mock_config_obj, mock_oauth, mock_get_ws_store):
        """When OIDC callback detects a workspace that already exists, no creation is attempted."""
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.return_value = MagicMock(name="existing-ws")

        email, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, "existing-ws", mlflow_ws_store)

        mlflow_ws_store.create_workspace.assert_not_called()
        plugin_store.create_workspace_permission.assert_called_once_with("existing-ws", "user@example.com", "READ")
        assert (email, errors) == ("user@example.com", [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "create_error",
        [MlflowException("Invalid workspace name", INVALID_PARAMETER_VALUE), MlflowException("database is locked", INTERNAL_ERROR), NotImplementedError()],
    )
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_a_failed_creation_grants_nothing_and_does_not_block_login(self, mock_config_obj, mock_oauth, mock_get_ws_store, create_error):
        """A workspace that could not be created gets no grant: it would take effect for whoever creates it later."""
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.side_effect = _missing("bad--name")
        mlflow_ws_store.create_workspace.side_effect = create_error

        email, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, "bad--name", mlflow_ws_store)

        plugin_store.create_workspace_permission.assert_not_called()
        assert (email, errors) == ("user@example.com", [])

    @pytest.mark.asyncio
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_losing_a_creation_race_still_grants(self, mock_config_obj, mock_oauth, mock_get_ws_store):
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.side_effect = _missing("new-ws")
        mlflow_ws_store.create_workspace.side_effect = MlflowException("already exists", RESOURCE_ALREADY_EXISTS)

        _, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, "new-ws", mlflow_ws_store)

        plugin_store.create_workspace_permission.assert_called_once_with("new-ws", "user@example.com", "READ")
        assert errors == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lookup_error", [MlflowException("database is locked", INTERNAL_ERROR), RuntimeError("connection refused")])
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_a_store_that_cannot_answer_creates_and_grants_nothing(self, mock_config_obj, mock_oauth, mock_get_ws_store, lookup_error):
        """An outage is not "the workspace is missing": nothing is created, nothing granted, the login goes on."""
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.side_effect = lookup_error

        _, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, "new-ws", mlflow_ws_store)

        mlflow_ws_store.create_workspace.assert_not_called()
        plugin_store.create_workspace_permission.assert_not_called()
        assert errors == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["Acme", "ac_me", "ac.me", "néw", "a" * 64])
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_a_name_with_anything_but_lowercase_letters_digits_and_hyphens_is_never_created(self, mock_config_obj, mock_oauth, mock_get_ws_store, name):
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.side_effect = _missing(name)

        _, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, name, mlflow_ws_store)

        mlflow_ws_store.create_workspace.assert_not_called()
        plugin_store.create_workspace_permission.assert_not_called()
        assert errors == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["default\n", "acme\n", " acme", "ac me", "acme\x00", "a" * 256])
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_a_name_with_whitespace_or_a_control_character_is_never_even_looked_up(self, mock_config_obj, mock_oauth, mock_get_ws_store, name):
        """MLflow's validator accepts a trailing newline, so ``default\\n`` would list like ``default``; a NUL is a driver error."""
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.return_value = MagicMock()

        _, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, name, mlflow_ws_store)

        mlflow_ws_store.get_workspace.assert_not_called()
        mlflow_ws_store.create_workspace.assert_not_called()
        plugin_store.create_workspace_permission.assert_not_called()
        assert errors == []

    @pytest.mark.asyncio
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_an_existing_workspace_a_custom_provider_names_freely_is_still_joined(self, mock_config_obj, mock_oauth, mock_get_ws_store):
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.return_value = MagicMock()

        _, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, "Team_A", mlflow_ws_store)

        plugin_store.create_workspace_permission.assert_called_once_with("Team_A", "user@example.com", "READ")
        mlflow_ws_store.create_workspace.assert_not_called()
        assert errors == []

    @pytest.mark.asyncio
    @patch("mlflow.server.handlers._get_workspace_store")
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_a_failed_creation_counts_against_the_limit(self, mock_config_obj, mock_oauth, mock_get_ws_store):
        mlflow_ws_store = MagicMock()
        mlflow_ws_store.get_workspace.side_effect = _missing()
        mlflow_ws_store.create_workspace.side_effect = MlflowException("database is locked", INTERNAL_ERROR)

        await self._login(mock_config_obj, mock_oauth, mock_get_ws_store, ["aaa", "bbb", "ccc", "ddd"], mlflow_ws_store, limit=2)

        assert mlflow_ws_store.create_workspace.call_count == 2

    @pytest.mark.asyncio
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_an_unreachable_workspace_store_grants_nothing(self, mock_config_obj, mock_oauth):
        with patch("mlflow.server.handlers._get_workspace_store", side_effect=RuntimeError("not configured")) as mock_get_ws:
            _, errors, plugin_store = await self._login(mock_config_obj, mock_oauth, mock_get_ws, "new-ws", None)

        plugin_store.create_workspace_permission.assert_not_called()
        assert errors == []

    @pytest.mark.asyncio
    @patch("mlflow_oidc_auth.routers.auth.oauth")
    @patch("mlflow_oidc_auth.routers.auth.config")
    async def test_no_auto_create_when_workspaces_disabled(self, mock_config_obj, mock_oauth):
        """When MLFLOW_ENABLE_WORKSPACES is false, no workspace auto-creation happens."""
        from mlflow_oidc_auth.routers.auth import _process_oidc_callback_fastapi

        config_mock = self._make_config_mock(enable_workspaces=False)
        for attr in dir(config_mock):
            if not attr.startswith("_"):
                setattr(mock_config_obj, attr, getattr(config_mock, attr))

        mock_oauth.oidc.authorize_access_token = AsyncMock(
            return_value={
                "access_token": "token",
                "id_token": "id-token",
                "userinfo": {
                    "email": "user@example.com",
                    "name": "Test User",
                    "groups": ["user-group"],
                    "workspace": "some-ws",
                },
            }
        )

        request, session = self._make_request_and_session()

        with (
            patch("mlflow_oidc_auth.store.store"),
            patch("mlflow_oidc_auth.user.create_user"),
            patch("mlflow_oidc_auth.user.populate_groups"),
            patch("mlflow_oidc_auth.user.update_user"),
        ):
            # _get_workspace_store should never be called since workspaces are disabled
            with patch("mlflow.server.handlers._get_workspace_store") as mock_get_ws:
                email, errors = await _process_oidc_callback_fastapi(request, session)
                mock_get_ws.assert_not_called()

        assert email == "user@example.com"
        assert errors == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("groups", "admitted"), [(["other-group"], False), (["user-group"], True)])
async def test_the_workspace_plugin_runs_only_for_an_admitted_login(monkeypatch, groups, admitted):
    """It may call out over the network: a login the group gate refuses never reaches it."""
    from mlflow_oidc_auth.routers import auth as auth_router

    calls = []

    async def detect(token):
        calls.append(token)
        return []

    monkeypatch.setattr(auth_router, "_detect_login_workspaces", detect)
    case = TestOidcWorkspaceAutoCreate()
    config_mock = case._make_config_mock(enable_workspaces=True, plugin="some.plugin")
    with patch("mlflow_oidc_auth.routers.auth.config") as mock_config_obj, patch("mlflow_oidc_auth.routers.auth.oauth") as mock_oauth:
        for attr in dir(config_mock):
            if not attr.startswith("_"):
                setattr(mock_config_obj, attr, getattr(config_mock, attr))
        mock_config_obj.OIDC_GROUP_NAME_PATTERN = None
        mock_oauth.oidc.authorize_access_token = AsyncMock(
            return_value={"access_token": "token", "id_token": "id-token", "userinfo": {"email": "user@example.com", "name": "U", "groups": groups}}
        )
        request, session = case._make_request_and_session()
        with (
            patch("mlflow_oidc_auth.store.store"),
            patch("mlflow_oidc_auth.user.create_user"),
            patch("mlflow_oidc_auth.user.populate_groups"),
            patch("mlflow_oidc_auth.user.update_user"),
        ):
            email, errors = await auth_router._process_oidc_callback_fastapi(request, session)

    assert (email is not None) is admitted, errors
    assert calls == (["token"] if admitted else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "message"),
    [("raised", "Failed to update user/groups"), ("unavailable", "Sign-in is busy right now; please try again in a moment")],
)
async def test_a_group_plugin_that_fails_refuses_the_login_before_anything_is_written(monkeypatch, answer, message):
    """Groups decide admission: a plugin that raises, hangs or finds no slot never lets the login through."""
    from mlflow_oidc_auth.routers import auth as auth_router

    async def failing(access_token, token_response):
        return None if answer == "raised" else auth_router.GROUP_DETECTION_UNAVAILABLE

    monkeypatch.setattr(auth_router, "_detect_login_groups", failing)
    provision = MagicMock()
    monkeypatch.setattr(auth_router, "_provision_login", provision)
    case = TestOidcWorkspaceAutoCreate()
    config_mock = case._make_config_mock(enable_workspaces=True)
    with patch("mlflow_oidc_auth.routers.auth.config") as mock_config_obj, patch("mlflow_oidc_auth.routers.auth.oauth") as mock_oauth:
        for attr in dir(config_mock):
            if not attr.startswith("_"):
                setattr(mock_config_obj, attr, getattr(config_mock, attr))
        mock_config_obj.OIDC_GROUP_DETECTION_PLUGIN = "some.group.plugin"
        mock_oauth.oidc.authorize_access_token = AsyncMock(
            return_value={"access_token": "token", "id_token": "id-token", "userinfo": {"email": "user@example.com", "name": "U", "groups": ["user-group"]}}
        )
        request, session = case._make_request_and_session()
        with patch("mlflow_oidc_auth.user.create_user") as create_user:
            email, errors = await auth_router._process_oidc_callback_fastapi(request, session)

    assert (email, errors) == (None, [message])
    provision.assert_not_called()
    create_user.assert_not_called()


@pytest.mark.parametrize(
    ("value", "names"),
    [
        ("acme", ["acme"]),
        (["acme", "beta"], ["acme", "beta"]),
        (("acme",), ["acme"]),
        ([42, None], ["42"]),
        ((w for w in ["acme", "beta"]), ["acme", "beta"]),
        ({"beta", "acme"}, ["acme", "beta"]),
        ({"acme": 1}.keys(), ["acme"]),
        (None, []),
        (42, []),
        ({"a": 1}, []),
        (b"acme", []),
    ],
)
def test_a_claim_or_plugin_value_becomes_a_list_of_names(value, names):
    """A plain string is one name, never its characters; anything else that is not a list is ignored."""
    from mlflow_oidc_auth.routers.auth import _workspace_names

    assert _workspace_names(value, "workspace claim") == names


def test_a_login_considers_at_most_max_login_workspaces_names():
    from mlflow_oidc_auth.routers.auth import MAX_LOGIN_WORKSPACES, _workspace_names

    assert _workspace_names([f"ws-{i}" for i in range(MAX_LOGIN_WORKSPACES + 50)], "workspace claim") == [f"ws-{i}" for i in range(MAX_LOGIN_WORKSPACES)]


def test_the_grant_goes_on_the_name_the_store_gives():
    """A store matching names case-insensitively answers for ``Team-A`` with ``team-a``: that is the workspace."""
    from types import SimpleNamespace

    from mlflow_oidc_auth.routers.auth import ClaimedWorkspace, _ensure_claimed_workspace

    store = MagicMock()
    store.get_workspace.return_value = SimpleNamespace(name="team-a")

    assert _ensure_claimed_workspace(store, "Team-A", may_create=True, actor="oidc:default", username="u") == (ClaimedWorkspace.EXISTS, "team-a")


def test_the_default_workspace_from_a_claim_is_joined_but_never_created():
    from mlflow_oidc_auth.routers.auth import ClaimedWorkspace, _ensure_claimed_workspace

    present = MagicMock()
    assert _ensure_claimed_workspace(present, "default", may_create=True, actor="oidc:default", username="u")[0] is ClaimedWorkspace.EXISTS

    missing = MagicMock()
    missing.get_workspace.side_effect = _missing("default")
    assert _ensure_claimed_workspace(missing, "default", may_create=True, actor="oidc:default", username="u")[0] is ClaimedWorkspace.MISSING
    missing.create_workspace.assert_not_called()


@pytest.fixture(autouse=True)
def artifact_root_available(monkeypatch):
    """MLflow's create-handler check reads the tracking store's artifact root; these tests have none."""
    from mlflow.server import handlers

    monkeypatch.setattr(handlers, "_ensure_artifact_root_available", lambda root: None)


@pytest.fixture(autouse=True)
def in_flight_login_attempt(monkeypatch):
    """Stand in for the ``auth_state`` row the callback consumes (#316)."""
    from mlflow_oidc_auth.routers import auth as auth_router_mod
    from mlflow_oidc_auth.provider_registry import ProviderConfig, RegistryLoadResult
    from mlflow_oidc_auth.repository.auth_state import AuthAttempt

    monkeypatch.setattr(
        auth_router_mod.store,
        "consume_auth_state",
        lambda state: AuthAttempt(state=state, provider_id="default") if state else None,
        raising=False,
    )
    monkeypatch.setattr(
        auth_router_mod.config,
        "AUTH_PROVIDERS",
        RegistryLoadResult(providers=[ProviderConfig(id="default", type="oidc", audience="mlflow")], errors=[], source="legacy"),
        raising=False,
    )

    # Identity resolution and provisioning policy (#318) run inside the callback now, so the
    # store has to answer two questions: is this username taken, and is this identity bound.
    # A fresh principal at a jit provider — which is what these cases describe.
    class _Identities:
        def __init__(self):
            self.bound = {}

        def get_username_by_identity(self, provider_id, subject):
            return self.bound.get((provider_id, subject))

        def link(self, provider_id, subject, username, **kwargs):
            self.bound[(provider_id, subject)] = username
            return True

    monkeypatch.setattr(auth_router_mod.store, "user_identity_repo", _Identities(), raising=False)
    monkeypatch.setattr(auth_router_mod.store, "has_user", lambda username: False, raising=False)
    monkeypatch.setattr(auth_router_mod.store, "get_groups_for_user", lambda username: [], raising=False)
