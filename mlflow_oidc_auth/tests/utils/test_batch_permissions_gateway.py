"""Tests for gateway-related filter functions in batch_permissions module.

The existing test_batch_permissions.py covers experiments, models, and prompts.
These tests cover the gateway endpoint, secret, and model definition filter functions.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from mlflow_oidc_auth.models import PermissionResult
from mlflow_oidc_auth.permissions import MANAGE, READ
from mlflow_oidc_auth.utils import batch_permissions
from mlflow_oidc_auth.utils.batch_permissions import (
    filter_manageable_gateway_endpoints,
    filter_manageable_gateway_model_definitions,
    filter_manageable_gateway_secrets,
)

_CHECKS = {
    "gateway_endpoint": "can_manage_gateway_endpoint",
    "gateway_secret": "can_manage_gateway_secret",
    "gateway_model_definition": "can_manage_gateway_model_definition",
}


@pytest.fixture(autouse=True)
def _decide_through_the_check(monkeypatch):
    """Since issue #460 the filters resolve each row against one bulk grant context.

    The tests below state each row's outcome as the single-resource ``can_manage_*(name, user)``
    check; this routes the per-row decision through that (patched) check, so they keep stating
    exactly which rows are manageable. The context's own reads are covered by the statement-count
    test in ``tests/perf/test_query_counts.py``.
    """
    from mlflow_oidc_auth.utils import permissions

    monkeypatch.setattr(batch_permissions, "load_grant_context", lambda username, *args, **kwargs: SimpleNamespace(username=username, names_no_workspace=False))

    def decide(ctx, resource_type, name, **kwargs):
        allowed = getattr(permissions, _CHECKS[resource_type])(name, ctx.username)
        return PermissionResult(MANAGE if allowed else READ, "user")

    monkeypatch.setattr(batch_permissions, "resolve", decide)


class TestFilterManageableGatewayEndpoints:
    """Tests for filter_manageable_gateway_endpoints."""

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_endpoint")
    def test_returns_manageable_endpoints(self, mock_can_manage: MagicMock) -> None:
        """Should return only endpoints the user can manage."""
        mock_can_manage.side_effect = lambda name, user: name == "ep-allowed"

        endpoints = [
            {"name": "ep-allowed", "endpoint_type": "chat"},
            {"name": "ep-denied", "endpoint_type": "completions"},
        ]

        result = filter_manageable_gateway_endpoints("alice", endpoints)

        assert len(result) == 1
        assert result[0]["name"] == "ep-allowed"

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_endpoint")
    def test_returns_empty_when_none_manageable(self, mock_can_manage: MagicMock) -> None:
        """Should return empty list when no endpoints are manageable."""
        mock_can_manage.return_value = False

        endpoints = [{"name": "ep-1"}, {"name": "ep-2"}]
        result = filter_manageable_gateway_endpoints("alice", endpoints)

        assert result == []

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_endpoint")
    def test_returns_all_when_all_manageable(self, mock_can_manage: MagicMock) -> None:
        """Should return all endpoints when all are manageable."""
        mock_can_manage.return_value = True

        endpoints = [{"name": "ep-1"}, {"name": "ep-2"}]
        result = filter_manageable_gateway_endpoints("admin", endpoints)

        assert len(result) == 2

    def test_returns_empty_for_empty_input(self) -> None:
        """Should return empty list for empty input."""
        result = filter_manageable_gateway_endpoints("alice", [])
        assert result == []

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_endpoint")
    def test_skips_endpoints_without_name(self, mock_can_manage: MagicMock) -> None:
        """Should skip endpoints without a 'name' key."""
        mock_can_manage.return_value = True

        endpoints = [{"name": ""}, {"name": "valid-ep"}, {"type": "chat"}]
        result = filter_manageable_gateway_endpoints("alice", endpoints)

        assert len(result) == 1
        assert result[0]["name"] == "valid-ep"

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_endpoint")
    def test_handles_permission_check_exception(self, mock_can_manage: MagicMock) -> None:
        """Should skip endpoints that raise exceptions during permission check."""
        mock_can_manage.side_effect = [True, Exception("DB error"), True]

        endpoints = [{"name": "ep-1"}, {"name": "ep-2"}, {"name": "ep-3"}]
        result = filter_manageable_gateway_endpoints("alice", endpoints)

        assert len(result) == 2
        assert result[0]["name"] == "ep-1"
        assert result[1]["name"] == "ep-3"


class TestFilterManageableGatewaySecrets:
    """Tests for filter_manageable_gateway_secrets."""

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_secret")
    def test_returns_manageable_secrets(self, mock_can_manage: MagicMock) -> None:
        """Should return only secrets the user can manage."""
        mock_can_manage.side_effect = lambda name, user: name == "secret-ok"

        secrets = [
            {"secret_name": "secret-ok"},
            {"secret_name": "secret-nope"},
        ]

        result = filter_manageable_gateway_secrets("alice", secrets)

        assert len(result) == 1
        assert result[0]["secret_name"] == "secret-ok"

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_secret")
    def test_uses_name_when_secret_name_absent(self, mock_can_manage: MagicMock) -> None:
        """Should fall back to 'name' field when 'secret_name' is not present."""
        mock_can_manage.return_value = True

        secrets = [{"name": "my-name"}]
        result = filter_manageable_gateway_secrets("alice", secrets)

        assert len(result) == 1
        mock_can_manage.assert_called_once_with("my-name", "alice")

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_secret")
    def test_uses_key_when_secret_name_and_name_absent(self, mock_can_manage: MagicMock) -> None:
        """Should fall back to 'key' field when neither 'secret_name' nor 'name' is present."""
        mock_can_manage.return_value = True

        secrets = [{"key": "my-key"}]
        result = filter_manageable_gateway_secrets("alice", secrets)

        assert len(result) == 1
        mock_can_manage.assert_called_once_with("my-key", "alice")

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_secret")
    def test_skips_secrets_without_secret_name_or_key(self, mock_can_manage: MagicMock) -> None:
        """Should skip secrets that have neither 'secret_name', 'name', nor 'key'."""
        mock_can_manage.return_value = True

        secrets = [{"description": "orphan"}]
        result = filter_manageable_gateway_secrets("alice", secrets)

        assert result == []
        mock_can_manage.assert_not_called()

    def test_returns_empty_for_empty_input(self) -> None:
        """Should return empty list for empty input."""
        result = filter_manageable_gateway_secrets("alice", [])
        assert result == []

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_secret")
    def test_handles_exception_gracefully(self, mock_can_manage: MagicMock) -> None:
        """Should skip secrets that raise exceptions during permission check."""
        mock_can_manage.side_effect = Exception("DB error")

        secrets = [{"secret_name": "secret-1"}]
        result = filter_manageable_gateway_secrets("alice", secrets)

        assert result == []


class TestFilterManageableGatewayModelDefinitions:
    """Tests for filter_manageable_gateway_model_definitions."""

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_model_definition")
    def test_returns_manageable_model_definitions(self, mock_can_manage: MagicMock) -> None:
        """Should return only model definitions the user can manage."""
        mock_can_manage.side_effect = lambda name, user: name == "model-ok"

        models = [
            {"name": "model-ok", "source": "openai"},
            {"name": "model-no", "source": "anthropic"},
        ]

        result = filter_manageable_gateway_model_definitions("alice", models)

        assert len(result) == 1
        assert result[0]["name"] == "model-ok"

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_model_definition")
    def test_returns_empty_when_none_manageable(self, mock_can_manage: MagicMock) -> None:
        """Should return empty list when no model definitions are manageable."""
        mock_can_manage.return_value = False

        models = [{"name": "model-1"}, {"name": "model-2"}]
        result = filter_manageable_gateway_model_definitions("alice", models)

        assert result == []

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_model_definition")
    def test_skips_models_without_name(self, mock_can_manage: MagicMock) -> None:
        """Should skip model definitions without a 'name' key."""
        mock_can_manage.return_value = True

        models = [{"name": ""}, {"name": "valid"}, {"source": "openai"}]
        result = filter_manageable_gateway_model_definitions("alice", models)

        assert len(result) == 1
        assert result[0]["name"] == "valid"

    def test_returns_empty_for_empty_input(self) -> None:
        """Should return empty list for empty input."""
        result = filter_manageable_gateway_model_definitions("alice", [])
        assert result == []

    @patch("mlflow_oidc_auth.utils.permissions.can_manage_gateway_model_definition")
    def test_handles_exception_gracefully(self, mock_can_manage: MagicMock) -> None:
        """Should skip model definitions that raise exceptions during permission check."""
        mock_can_manage.side_effect = [True, Exception("Network error")]

        models = [{"name": "m-1"}, {"name": "m-2"}]
        result = filter_manageable_gateway_model_definitions("alice", models)

        assert len(result) == 1
        assert result[0]["name"] == "m-1"


class TestFailuresAreLoggedOncePerRequest:
    def test_a_failing_row_is_not_manageable_and_one_warning_names_the_exception_type(self, monkeypatch, caplog):
        import logging

        def decide(ctx, resource_type, name, **kwargs):
            raise RuntimeError("secret-name must not be logged")

        monkeypatch.setattr(batch_permissions, "resolve", decide)
        with caplog.at_level(logging.WARNING):
            result = filter_manageable_gateway_endpoints("alice", [{"name": "a"}, {"name": "b"}])
        assert result == []
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "Gateway permission check failed" in r.getMessage()]
        assert len(warnings) == 1
        assert "RuntimeError" in warnings[0].getMessage()
        assert "secret-name" not in warnings[0].getMessage()

    def test_the_count_is_of_failed_rows_and_missing_resources_log_only_at_debug(self, monkeypatch, caplog):
        import logging

        from mlflow.exceptions import MlflowException
        from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

        def decide(ctx, resource_type, name, **kwargs):
            if name == "gone":
                raise MlflowException("gone", RESOURCE_DOES_NOT_EXIST)
            return PermissionResult(MANAGE, "user")

        monkeypatch.setattr(batch_permissions, "resolve", decide)
        with caplog.at_level(logging.WARNING):
            result = filter_manageable_gateway_endpoints("alice", [{"name": "a"}, {"name": "gone"}, {"name": "b"}])
        assert [e["name"] for e in result] == ["a", "b"]
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_the_warning_counts_only_the_rows_that_failed(self, monkeypatch, caplog):
        import logging

        def decide(ctx, resource_type, name, **kwargs):
            if name == "bad":
                raise RuntimeError("boom")
            return PermissionResult(MANAGE, "user")

        monkeypatch.setattr(batch_permissions, "resolve", decide)
        with caplog.at_level(logging.WARNING):
            filter_manageable_gateway_endpoints("alice", [{"name": "a"}, {"name": "bad"}, {"name": "b"}])
        message = next(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
        assert "1 item(s)" in message and "RuntimeError" in message


class TestStrictRows:
    def test_strict_reraises_a_store_error_but_skips_a_missing_row(self, monkeypatch):
        from mlflow.exceptions import MlflowException
        from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

        def decide(ctx, resource_type, name, **kwargs):
            if name == "gone":
                raise MlflowException("gone", RESOURCE_DOES_NOT_EXIST)
            if name == "bad":
                raise RuntimeError("store error")
            return PermissionResult(MANAGE, "user")

        monkeypatch.setattr(batch_permissions, "resolve", decide)
        rows = batch_permissions.resolve_named_rows("alice", "gateway_endpoint", [{"name": "a"}, {"name": "gone"}], lambda e: e["name"], strict=True)
        assert [name for _, name, _ in rows] == ["a"]
        with pytest.raises(RuntimeError):
            batch_permissions.resolve_named_rows("alice", "gateway_endpoint", [{"name": "bad"}], lambda e: e["name"], strict=True)
        # The default mode fails closed per row.
        assert batch_permissions.resolve_named_rows("alice", "gateway_endpoint", [{"name": "bad"}], lambda e: e["name"]) == []
