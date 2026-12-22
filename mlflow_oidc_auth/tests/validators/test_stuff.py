"""Tests for validators/stuff.py — gateway proxy, dataset search, promptlab, and bulk metric validators."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from mlflow_oidc_auth.models.permission import PermissionResult
from mlflow_oidc_auth.permissions import get_permission
from mlflow_oidc_auth.tests import test_workspace_scoped_grants as scoped_grants
from mlflow_oidc_auth.validators.stuff import (
    validate_can_create_gateway,
    validate_can_create_promptlab_run,
    validate_can_read_metric_history_bulk,
    validate_can_search_datasets,
    validate_gateway_proxy,
    validate_can_invoke_scorer,
    _may_use_any_gateway_endpoint,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


# Fixture: a SQLite auth store installed as the store singleton, with alice in group "team".
scoped_grants_store = scoped_grants.store


@pytest.fixture
def flask_app() -> Flask:
    """Minimal Flask application for request context."""
    return Flask(__name__)


# ---------------------------------------------------------------------------
# validate_can_create_gateway
# ---------------------------------------------------------------------------


class TestValidateCanCreateGateway:
    """Tests for the simple gateway creation validator."""

    def test_returns_true_for_any_user(self) -> None:
        """Any authenticated user should be allowed to create a gateway."""
        assert validate_can_create_gateway("alice") is True

    def test_returns_true_for_empty_username(self) -> None:
        """Even edge-case empty username returns True (auth is checked elsewhere)."""
        assert validate_can_create_gateway("") is True


# ---------------------------------------------------------------------------
# validate_gateway_proxy
# ---------------------------------------------------------------------------


class TestValidateGatewayProxy:
    """Tests for the gateway proxy request validator.

    These assert MLflow's ACTUAL contract (issue #288). ``gateway_proxy_handler`` reads

        args = request.args if request.method == "GET" else request.json
        gateway_path = args.get("gateway_path")

    so ``gateway_path`` is the only field that decides where the request is proxied,
    and the query string is ignored on a POST. ``_validate_gateway_path`` then requires
    ``gateway/{name}/invocations`` for POST and exactly ``api/2.0/endpoints`` for GET.
    The previous tests here asserted extraction from ``name``/``gateway``/``target``
    query params, none of which MLflow ever reads — they codified the bypass rather
    than a requirement.

    A deployments target is set for every test here unless the test removes it: without one
    MLflow answers a GET itself (issue #496), which ``TestNoDeploymentsTarget`` covers.
    """

    @pytest.fixture(autouse=True)
    def _deployments_target(self, monkeypatch) -> None:
        monkeypatch.setenv("MLFLOW_DEPLOYMENTS_TARGET", "http://deployments:7000")

    def test_post_resolves_the_endpoint_from_gateway_path(self, flask_app: Flask) -> None:
        """POST authorizes the endpoint named inside gateway_path."""
        with (
            flask_app.test_request_context("/", method="POST", json={"gateway_path": "gateway/my-endpoint/invocations"}),
            patch("mlflow_oidc_auth.utils.permissions.can_update_gateway_endpoint", return_value=True) as mock_upd,
        ):
            assert validate_gateway_proxy("alice") is True
        mock_upd.assert_called_once_with("my-endpoint", "alice")

    def test_post_denied_when_user_cannot_update_that_endpoint(self, flask_app: Flask) -> None:
        with (
            flask_app.test_request_context("/", method="POST", json={"gateway_path": "gateway/locked-ep/invocations"}),
            patch("mlflow_oidc_auth.utils.permissions.can_update_gateway_endpoint", return_value=False) as mock_upd,
        ):
            assert validate_gateway_proxy("bob") is False
        mock_upd.assert_called_once_with("locked-ep", "bob")

    def test_post_authorizes_the_body_endpoint_first(self, flask_app: Flask) -> None:
        """THE #288 BYPASS: MLflow ignores the query string entirely on a POST.

        Authorizing only a name from there let a caller point the query at an endpoint
        they own while MLflow proxied to the victim named in the body. The body's endpoint
        is decided first; the query's gateway_path is then checked too (union rule).
        Non-gateway_path keys name nothing MLflow reads and are not consulted.
        """
        with (
            flask_app.test_request_context(
                "/?name=my-own&gateway=my-own&target=my-own&gateway_path=gateway/my-own/invocations",
                method="POST",
                json={"gateway_path": "gateway/VICTIM/invocations"},
            ),
            patch("mlflow_oidc_auth.utils.permissions.can_update_gateway_endpoint", return_value=True) as mock_upd,
        ):
            assert validate_gateway_proxy("alice") is True
        assert [c.args for c in mock_upd.call_args_list] == [("VICTIM", "alice"), ("my-own", "alice")]

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_gateway_path_in_either_source_must_be_authorized(self, flask_app: Flask, method: str) -> None:
        """Union rule (#285/#288): denied on either endpoint means denied, whichever source MLflow reads."""
        allowed = {"my-own"}
        check = "can_use_gateway_endpoint" if method == "GET" else "can_update_gateway_endpoint"
        for query_name, body_name in (("my-own", "VICTIM"), ("VICTIM", "my-own")):
            with (
                flask_app.test_request_context(
                    f"/?gateway_path=gateway/{query_name}/invocations",
                    method=method,
                    json={"gateway_path": f"gateway/{body_name}/invocations"},
                ),
                patch(f"mlflow_oidc_auth.utils.permissions.{check}", side_effect=lambda name, user: name in allowed),
            ):
                assert validate_gateway_proxy("alice") is False, (method, query_name, body_name)

    def test_post_ignores_other_body_keys_in_favour_of_gateway_path(self, flask_app: Flask) -> None:
        """Second #288 vector: right source, wrong field. MLflow reads gateway_path only."""
        with (
            flask_app.test_request_context("/", method="POST", json={"gateway_name": "my-own", "name": "my-own", "gateway_path": "gateway/VICTIM/invocations"}),
            patch("mlflow_oidc_auth.utils.permissions.can_update_gateway_endpoint", return_value=True) as mock_upd,
        ):
            validate_gateway_proxy("alice")
        mock_upd.assert_called_once_with("VICTIM", "alice")

    @pytest.mark.parametrize("body", [{}, {"gateway_path": ""}, {"gateway_path": "not/a/valid/path"}, {"gateway_path": "gateway//invocations"}])
    def test_post_denies_when_no_endpoint_can_be_resolved(self, flask_app: Flask, body) -> None:
        """Unresolvable must mean deny, never "any endpoint the caller happens to own".

        The old any-endpoint fallback let a caller holding UPDATE on one endpoint of
        their own proxy a request naming somebody else's. MLflow rejects a missing or
        malformed gateway_path with 400 regardless.
        """
        # The user MUST hold UPDATE on an endpoint of their own here, otherwise the
        # assertion passes whether or not the fallback exists — the fallback would find
        # nothing to grant on. This is exactly the state that made the old code unsafe.
        perm = MagicMock()
        perm.permission = "MANAGE"
        with (
            flask_app.test_request_context("/", method="POST", json=body),
            patch("mlflow_oidc_auth.store.store") as mock_store,
        ):
            mock_store.list_gateway_endpoint_permissions.return_value = [perm]
            assert validate_gateway_proxy("alice") is False

    @pytest.mark.parametrize("query", ["?gateway_path=api/2.0/endpoints", "?gateway_path=api/2.0/endpoints/", ""])
    @pytest.mark.parametrize("may_use_any", [True, False])
    def test_get_names_no_endpoint_and_needs_use_on_any(self, flask_app: Flask, query: str, may_use_any: bool) -> None:
        """A GET is the endpoint listing; _validate_gateway_path forbids naming one."""
        with (
            flask_app.test_request_context(f"/{query}", method="GET"),
            patch("mlflow_oidc_auth.validators.stuff._may_use_any_gateway_endpoint", return_value=may_use_any) as mock_any,
        ):
            assert validate_gateway_proxy("alice") is may_use_any
        mock_any.assert_called_once_with("alice")


class TestNoDeploymentsTarget:
    """Without MLFLOW_DEPLOYMENTS_TARGET MLflow answers gateway-proxy itself (issue #496)."""

    @pytest.fixture(autouse=True, params=["unset", "empty"])
    def _no_target(self, request, monkeypatch) -> None:
        # MLflow treats an empty value as no target, like an unset one.
        if request.param == "unset":
            monkeypatch.delenv("MLFLOW_DEPLOYMENTS_TARGET", raising=False)
        else:
            monkeypatch.setenv("MLFLOW_DEPLOYMENTS_TARGET", "")

    def test_mlflow_answers_every_request_with_an_empty_list(self, flask_app: Flask) -> None:
        """Pins the MLflow behaviour the GET shortcut relies on: no proxying, no endpoint names.

        If an MLflow release starts serving something here without a target, this fails and
        the shortcut in validate_gateway_proxy has to be revisited.
        """
        import inspect

        from mlflow.server import app as mlflow_app
        from mlflow.server.handlers import gateway_proxy_handler

        # The route MLflow serves must still be the handler pinned here.
        (rule,) = [rule for rule in mlflow_app.url_map.iter_rules() if str(rule) == "/ajax-api/2.0/mlflow/gateway-proxy"]
        assert "return gateway_proxy_handler()" in inspect.getsource(mlflow_app.view_functions[rule.endpoint])

        for method, kwargs in (
            ("GET", {"query_string": {"gateway_path": "gateway/other/invocations"}}),
            ("GET", {"query_string": {"gateway_path": "api/2.0/endpoints"}}),
            ("POST", {"json": {"gateway_path": "gateway/other/invocations"}}),
        ):
            with (
                flask_app.test_request_context("/", method=method, **kwargs),
                # Any outbound connection fails the test, whatever HTTP client MLflow uses.
                patch("socket.socket.connect", side_effect=AssertionError("connected without a target")),
                patch("socket.create_connection", side_effect=AssertionError("connected without a target")),
                patch("requests.request", side_effect=AssertionError("proxied without a target")),
            ):
                assert gateway_proxy_handler() == {"endpoints": []}, method

    @pytest.mark.parametrize(
        "query",
        [
            "?gateway_path=api/2.0/endpoints",
            "?gateway_path=api/2.0/endpoints/",
            "",
            # MLflow ignores gateway_path without a target, so naming an endpoint changes nothing.
            "?gateway_path=gateway/other/invocations",
            "?gateway_path=api/2.0/endpoints&gateway_path=gateway/other/invocations",
        ],
    )
    def test_a_get_needs_no_grant(self, flask_app: Flask, query: str) -> None:
        with (
            flask_app.test_request_context(f"/{query}", method="GET"),
            patch("mlflow_oidc_auth.validators.stuff._may_use_any_gateway_endpoint", side_effect=AssertionError("checked")),
            patch("mlflow_oidc_auth.utils.permissions.can_use_gateway_endpoint", side_effect=AssertionError("checked")),
        ):
            assert validate_gateway_proxy("nobody") is True

    def test_a_post_is_still_checked(self, flask_app: Flask) -> None:
        """Only GETs are opened; an invocation still needs UPDATE on the endpoint it names."""
        with (
            flask_app.test_request_context("/", method="POST", json={"gateway_path": "gateway/secret/invocations"}),
            patch("mlflow_oidc_auth.utils.permissions.can_update_gateway_endpoint", return_value=False) as mock_upd,
        ):
            assert validate_gateway_proxy("nobody") is False
        mock_upd.assert_called_once_with("secret", "nobody")

    def test_a_post_naming_no_endpoint_is_still_refused(self, flask_app: Flask) -> None:
        with flask_app.test_request_context("/", method="POST", json={}):
            assert validate_gateway_proxy("nobody") is False


class TestMayUseAnyGatewayEndpoint:
    """The gateway-proxy listing's check counts every grant source, as a named endpoint does (#496).

    Grants are real rows in a SQLite auth store; the tracking store's endpoints are stubbed.
    """

    @pytest.fixture
    def endpoints(self, monkeypatch):
        names: list[str] = []
        tracking_store = SimpleNamespace(list_gateway_endpoints=lambda: [SimpleNamespace(name=n) for n in names])
        monkeypatch.setattr("mlflow_oidc_auth.validators.stuff._get_tracking_store", lambda: tracking_store)
        return names

    @staticmethod
    def _may_use_any(workspace="team-a") -> bool:
        scoped_grants._clear_cache()
        with scoped_grants.in_workspace(workspace):
            return _may_use_any_gateway_endpoint(scoped_grants.ALICE)

    def test_no_grant_means_no(self, scoped_grants_store, endpoints) -> None:
        endpoints.append("chat")
        assert self._may_use_any() is False

    @pytest.mark.parametrize(("permission", "expected"), [("READ", False), ("USE", True), ("MANAGE", True), ("NO_PERMISSIONS", False)])
    def test_a_direct_grant(self, scoped_grants_store, endpoints, permission, expected) -> None:
        endpoints.append("chat")
        with scoped_grants.in_workspace("team-a"):
            scoped_grants_store.create_gateway_endpoint_permission("chat", scoped_grants.ALICE, permission)
        assert self._may_use_any() is expected

    def test_a_group_grant_counts(self, scoped_grants_store, endpoints) -> None:
        endpoints.append("chat")
        with scoped_grants.in_workspace("team-a"):
            scoped_grants_store.create_group_gateway_endpoint_permission("team", "chat", "USE")
        assert self._may_use_any() is True

    @pytest.mark.parametrize("source", ["user", "group"])
    def test_a_grant_on_an_endpoint_only_the_target_serves_counts(self, scoped_grants_store, endpoints, monkeypatch, source) -> None:
        """With a target set, the listing's endpoints are on that server, not in the tracking store."""
        monkeypatch.setenv("MLFLOW_DEPLOYMENTS_TARGET", "http://deployments:7000")
        with scoped_grants.in_workspace("team-a"):
            if source == "user":
                scoped_grants_store.create_gateway_endpoint_permission("remote-chat", scoped_grants.ALICE, "USE")
            else:
                scoped_grants_store.create_group_gateway_endpoint_permission("team", "remote-chat", "USE")
        assert endpoints == []
        assert self._may_use_any() is True
        scoped_grants._clear_cache()
        with scoped_grants.in_workspace("team-a"), Flask(__name__).test_request_context("/?gateway_path=api/2.0/endpoints", method="GET"):
            assert validate_gateway_proxy(scoped_grants.ALICE) is True

    def test_granted_endpoints_are_tried_without_reading_the_tracking_store(self, scoped_grants_store, monkeypatch) -> None:
        monkeypatch.setattr("mlflow_oidc_auth.validators.stuff._get_tracking_store", MagicMock(side_effect=AssertionError("read the tracking store")))
        with scoped_grants.in_workspace("team-a"):
            scoped_grants_store.create_gateway_endpoint_permission("remote-chat", scoped_grants.ALICE, "USE")
        assert self._may_use_any() is True

    def test_probes_are_not_counted_as_default_permission_fallbacks(self, scoped_grants_store, endpoints, monkeypatch) -> None:
        """The caller named none of the probed endpoints, so the fallback counters stay put."""
        from mlflow_oidc_auth.config import config
        from mlflow_oidc_auth.utils.permissions import get_permission_fallback_counts, reset_permission_fallback_counts

        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
        monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "READ")
        endpoints.extend(["a", "b", "c"])
        reset_permission_fallback_counts()
        assert self._may_use_any(None) is False
        assert get_permission_fallback_counts().get("gateway_endpoint", 0) == 0

    def test_a_user_regex_grant_counts_for_an_existing_endpoint(self, scoped_grants_store, endpoints) -> None:
        with scoped_grants.in_workspace("team-a"):
            scoped_grants_store.create_gateway_endpoint_regex_permission("^chat", 1, "USE", scoped_grants.ALICE)
        assert self._may_use_any() is False, "a pattern alone names no endpoint"
        endpoints.append("chat-gpt")
        assert self._may_use_any() is True

    def test_a_group_regex_grant_counts(self, scoped_grants_store, endpoints) -> None:
        endpoints.append("chat-gpt")
        with scoped_grants.in_workspace("team-a"):
            scoped_grants_store.create_group_gateway_endpoint_regex_permission("team", "^chat", 1, "USE")
        assert self._may_use_any() is True

    def test_a_direct_deny_beats_a_group_use(self, scoped_grants_store, endpoints) -> None:
        """The effective permission decides, so a user-level NO_PERMISSIONS still wins (user before group)."""
        with scoped_grants.in_workspace("team-a"):
            scoped_grants_store.create_gateway_endpoint_permission("chat", scoped_grants.ALICE, "NO_PERMISSIONS")
            scoped_grants_store.create_group_gateway_endpoint_permission("team", "chat", "USE")
        assert self._may_use_any() is False

    def test_the_default_permission_counts_for_an_existing_endpoint(self, scoped_grants_store, endpoints, monkeypatch) -> None:
        from mlflow_oidc_auth.config import config

        # With workspaces enabled the workspace permission stands in for the default instead.
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
        monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "USE")
        assert self._may_use_any(None) is False, "no endpoint, nothing to use"
        endpoints.append("chat")
        assert self._may_use_any(None) is True

    def test_the_workspace_permission_counts_for_an_endpoint_in_it(self, scoped_grants_store, endpoints) -> None:
        endpoints.append("chat")
        scoped_grants_store.create_workspace_permission("team-a", scoped_grants.ALICE, "USE")
        assert self._may_use_any("team-a") is True

    def test_a_grant_in_another_workspace_does_not_count(self, scoped_grants_store, endpoints) -> None:
        endpoints.append("chat")
        with scoped_grants.in_workspace("team-b"):
            scoped_grants_store.create_group_gateway_endpoint_permission("team", "chat", "USE")
        assert self._may_use_any("team-a") is False
        assert self._may_use_any("team-b") is True

    @pytest.mark.parametrize("target", ["http://deployments:7000", None])
    def test_a_deployments_target_changes_nothing(self, scoped_grants_store, endpoints, monkeypatch, target) -> None:
        if target is None:
            monkeypatch.delenv("MLFLOW_DEPLOYMENTS_TARGET", raising=False)
        else:
            monkeypatch.setenv("MLFLOW_DEPLOYMENTS_TARGET", target)
        endpoints.append("chat")
        assert self._may_use_any() is False
        with scoped_grants.in_workspace("team-a"):
            scoped_grants_store.create_group_gateway_endpoint_permission("team", "chat", "USE")
        assert self._may_use_any() is True


# ---------------------------------------------------------------------------
# validate_can_read_metric_history_bulk
# ---------------------------------------------------------------------------


class TestValidateCanReadMetricHistoryBulk:
    """Tests for bulk metric history READ validation."""

    def test_allows_when_user_has_read(self, flask_app: Flask) -> None:
        """Should return True when user has READ on all referenced experiments."""
        mock_run = MagicMock()
        mock_run.info.experiment_id = "exp-1"

        with (
            flask_app.test_request_context("/?run_id=r1&run_id=r2", method="GET"),
            patch("mlflow_oidc_auth.validators.stuff._get_tracking_store") as mock_ts,
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_ts.return_value.get_run.return_value = mock_run
            mock_perm.return_value = PermissionResult(get_permission("READ"), "user")

            result = validate_can_read_metric_history_bulk("alice")

        assert result is True

    def test_denied_when_user_lacks_read(self, flask_app: Flask) -> None:
        """Should return False when user lacks READ on any experiment."""
        mock_run = MagicMock()
        mock_run.info.experiment_id = "exp-1"

        with (
            flask_app.test_request_context("/?run_id=r1", method="GET"),
            patch("mlflow_oidc_auth.validators.stuff._get_tracking_store") as mock_ts,
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_ts.return_value.get_run.return_value = mock_run
            mock_perm.return_value = PermissionResult(get_permission("NO_PERMISSIONS"), "user")

            result = validate_can_read_metric_history_bulk("bob")

        assert result is False

    def test_raises_when_no_run_ids(self, flask_app: Flask) -> None:
        """Should raise MlflowException when no run_ids provided."""
        from mlflow.exceptions import MlflowException

        with (
            flask_app.test_request_context("/", method="GET"),
            pytest.raises(MlflowException, match="must specify at least one run_id"),
        ):
            validate_can_read_metric_history_bulk("alice")

    def test_accepts_explicit_run_ids(self, flask_app: Flask) -> None:
        """Should accept explicit run_ids parameter (for unit tests)."""
        mock_run = MagicMock()
        mock_run.info.experiment_id = "exp-5"

        with (
            flask_app.test_request_context("/", method="GET"),
            patch("mlflow_oidc_auth.validators.stuff._get_tracking_store") as mock_ts,
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_ts.return_value.get_run.return_value = mock_run
            mock_perm.return_value = PermissionResult(get_permission("READ"), "user")

            result = validate_can_read_metric_history_bulk("alice", run_ids=["run-x"])

        assert result is True


# ---------------------------------------------------------------------------
# validate_can_search_datasets
# ---------------------------------------------------------------------------


class TestValidateCanSearchDatasets:
    """Tests for dataset search validation."""

    def test_allows_with_read_on_all_experiments(self, flask_app: Flask) -> None:
        """Should return True when user can read all requested experiments."""
        with (
            flask_app.test_request_context(
                "/",
                method="POST",
                json={"experiment_ids": ["e1", "e2"]},
                content_type="application/json",
            ),
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_perm.return_value = PermissionResult(get_permission("READ"), "user")
            result = validate_can_search_datasets("alice")

        assert result is True

    def test_denied_when_user_lacks_read(self, flask_app: Flask) -> None:
        """Should return False when user lacks READ on any experiment."""
        with (
            flask_app.test_request_context(
                "/",
                method="POST",
                json={"experiment_ids": ["e1"]},
                content_type="application/json",
            ),
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_perm.return_value = PermissionResult(get_permission("NO_PERMISSIONS"), "user")
            result = validate_can_search_datasets("bob")

        assert result is False

    def test_raises_when_no_experiment_ids(self, flask_app: Flask) -> None:
        """Should raise MlflowException when no experiment_ids provided."""
        from mlflow.exceptions import MlflowException

        with (
            flask_app.test_request_context(
                "/",
                method="POST",
                json={},
                content_type="application/json",
            ),
            pytest.raises(MlflowException, match="must specify at least one experiment_id"),
        ):
            validate_can_search_datasets("alice")

    def test_reads_experiment_ids_from_query_params(self, flask_app: Flask) -> None:
        """Should read experiment_ids from query params for GET requests."""
        with (
            flask_app.test_request_context("/?experiment_ids=e1", method="GET"),
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_perm.return_value = PermissionResult(get_permission("READ"), "user")
            result = validate_can_search_datasets("alice")

        assert result is True


# ---------------------------------------------------------------------------
# validate_can_create_promptlab_run
# ---------------------------------------------------------------------------


class TestValidateCanCreatePromptlabRun:
    """Tests for promptlab run creation validation."""

    def test_allows_with_update_permission(self, flask_app: Flask) -> None:
        """Should return True when user can UPDATE the experiment."""
        with (
            flask_app.test_request_context("/", method="POST", data={"experiment_id": "exp-1"}),
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_perm.return_value = PermissionResult(get_permission("EDIT"), "user")
            result = validate_can_create_promptlab_run("alice")

        assert result is True

    def test_denied_with_read_only(self, flask_app: Flask) -> None:
        """Should return False when user only has READ on the experiment."""
        with (
            flask_app.test_request_context("/", method="POST", data={"experiment_id": "exp-1"}),
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission") as mock_perm,
        ):
            mock_perm.return_value = PermissionResult(get_permission("READ"), "user")
            result = validate_can_create_promptlab_run("bob")

        assert result is False

    def test_raises_when_no_experiment_id(self, flask_app: Flask) -> None:
        """Should raise MlflowException when experiment_id is missing."""
        from mlflow.exceptions import MlflowException

        with (
            flask_app.test_request_context("/", method="POST"),
            pytest.raises(MlflowException, match="experiment_id"),
        ):
            validate_can_create_promptlab_run("alice")


# ---------------------------------------------------------------------------
# validate_can_invoke_scorer (issue #288)
# ---------------------------------------------------------------------------


class TestValidateCanInvokeScorer:
    """POST /mlflow/scorer/invoke is authorized on the experiment, not a gateway endpoint.

    This route used to share validate_gateway_proxy, which never matched what MLflow's
    _invoke_scorer_handler reads (experiment_id / serialized_scorer / trace_ids from the
    JSON body — no gateway endpoint anywhere). When that validator was tightened for
    #288 the mismatch became a hard 403 on every scorer invocation.
    """

    BODY = {"experiment_id": "exp-1", "serialized_scorer": "{}", "trace_ids": ["t1"]}

    @pytest.fixture(autouse=True)
    def traces(self):
        with patch("mlflow_oidc_auth.validators.stuff.trace_ids_permission", return_value=get_permission("EDIT")) as mock:
            yield mock

    @pytest.mark.parametrize(
        "on_traces, log_assessments, allowed", [("NO_PERMISSIONS", False, False), ("READ", False, True), ("READ", True, False), ("EDIT", True, True)]
    )
    def test_the_traces_need_the_permission_too(self, flask_app: Flask, traces, on_traces, log_assessments, allowed) -> None:
        traces.return_value = get_permission(on_traces)
        body = dict(self.BODY, trace_ids=["t1", "t2"], log_assessments=log_assessments)
        with flask_app.test_request_context("/?trace_ids=t3", method="POST", json=body), self._perm("EDIT"):
            assert validate_can_invoke_scorer("bob") is allowed
        assert set(traces.call_args.args[0]) == {"t1", "t2", "t3"}

    @pytest.mark.parametrize("trace_ids", ["t1", {"t1": 1}, [["t1"]], [1], [None]])
    def test_trace_ids_must_be_a_list_of_strings(self, flask_app: Flask, trace_ids) -> None:
        with flask_app.test_request_context("/", method="POST", json=dict(self.BODY, trace_ids=trace_ids)), self._perm("EDIT"):
            assert validate_can_invoke_scorer("bob") is False

    def _perm(self, name):
        return patch(
            "mlflow_oidc_auth.validators.stuff.effective_experiment_permission",
            return_value=PermissionResult(get_permission(name), "user"),
        )

    def test_read_permission_is_enough_without_log_assessments(self, flask_app: Flask) -> None:
        """THE REGRESSION: this shape returned False for every non-admin."""
        with flask_app.test_request_context("/", method="POST", json=self.BODY), self._perm("READ"):
            assert validate_can_invoke_scorer("bob") is True

    def test_logging_assessments_requires_update(self, flask_app: Flask) -> None:
        """The handler writes into the experiment only when log_assessments is set."""
        body = dict(self.BODY, log_assessments=True)
        with flask_app.test_request_context("/", method="POST", json=body), self._perm("READ"):
            assert validate_can_invoke_scorer("bob") is False
        with flask_app.test_request_context("/", method="POST", json=body), self._perm("EDIT"):
            assert validate_can_invoke_scorer("bob") is True

    def test_denied_without_experiment_permission(self, flask_app: Flask) -> None:
        with flask_app.test_request_context("/", method="POST", json=self.BODY), self._perm("NO_PERMISSIONS"):
            assert validate_can_invoke_scorer("bob") is False

    def test_authorizes_the_body_experiment_and_the_query_string(self, flask_app: Flask) -> None:
        """MLflow reads request.json here, so the body decides first; the query string is
        authorized as well (union rule), and denial on either denies."""
        seen = []

        def record(experiment_id, username):
            seen.append(experiment_id)
            return PermissionResult(get_permission("READ" if experiment_id == "MY-OWN" else "NO_PERMISSIONS"), "user")

        with (
            flask_app.test_request_context("/?experiment_id=MY-OWN", method="POST", json={"experiment_id": "VICTIM"}),
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission", side_effect=record),
        ):
            assert validate_can_invoke_scorer("bob") is False
        assert seen[0] == "VICTIM"

        seen.clear()
        with (
            flask_app.test_request_context("/?experiment_id=VICTIM", method="POST", json={"experiment_id": "MY-OWN"}),
            patch("mlflow_oidc_auth.validators.stuff.effective_experiment_permission", side_effect=record),
        ):
            assert validate_can_invoke_scorer("bob") is False
        assert seen == ["MY-OWN", "VICTIM"]

    def test_denies_when_experiment_id_is_absent(self, flask_app: Flask) -> None:
        """Unresolvable must never mean allow; MLflow rejects this with 400 anyway."""
        with flask_app.test_request_context("/", method="POST", json={"trace_ids": ["t1"]}):
            assert validate_can_invoke_scorer("bob") is False


# ---------------------------------------------------------------------------
# Hostile body types (issue #288)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("body", [[1, 2], "a string", 5, True])
@pytest.mark.parametrize("validator", [validate_gateway_proxy, validate_can_invoke_scorer])
def test_non_dict_json_body_denies_instead_of_raising(flask_app: Flask, validator, body) -> None:
    """A truthy non-dict body must not escape as an AttributeError.

    before_request_hook is wrapped in catch_mlflow_exception, which catches only
    MlflowException — so an AttributeError from `.get` on a list would surface as a 500
    rather than a denial.
    """
    with flask_app.test_request_context("/", method="POST", json=body):
        assert validator("alice") is False
