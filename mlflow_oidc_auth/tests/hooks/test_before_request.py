import pytest
from unittest.mock import patch, MagicMock
from flask import Flask, Response
from mlflow_oidc_auth.hooks.before_request import (
    before_request_hook,
    _find_validator,
    _is_proxy_artifact_path,
    _get_proxy_artifact_validator,
    _re_compile_path,
    _stash_gateway_context,
    _deny_non_admin,
    BEFORE_REQUEST_VALIDATORS,
    LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS,
)

app = Flask(__name__)
app.secret_key = "test_secret_key"


@pytest.fixture
def client():
    with app.test_client() as client:
        yield client


@pytest.fixture
def mock_bridge():
    with (
        patch(
            "mlflow_oidc_auth.hooks.before_request.get_fastapi_username",
            return_value="test_user",
        ) as mock_username,
        patch(
            "mlflow_oidc_auth.hooks.before_request.get_fastapi_admin_status",
            return_value=False,
        ) as mock_is_admin,
    ):
        yield mock_username, mock_is_admin


def test_before_request_hook_admin_bypass(client, mock_bridge):
    """Test that admin users bypass authorization"""
    with app.test_request_context(path="/protected", method="GET"):
        with patch(
            "mlflow_oidc_auth.hooks.before_request.get_fastapi_admin_status",
            return_value=True,
        ):
            response = before_request_hook()
            assert response is None  # Admin should bypass authorization


def test_before_request_hook_no_validator(client, mock_bridge):
    """Test when no validator is found for a route"""
    with app.test_request_context(path="/unknown/route", method="GET"):
        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=None,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request._is_proxy_artifact_path",
                return_value=False,
            ),
        ):
            response = before_request_hook()
            assert response is None  # Not an artifact route: unmatched routes stay allowed


def test_before_request_hook_validator_success(client, mock_bridge):
    """Test successful authorization with validator"""
    mock_validator = MagicMock(return_value=True)

    with app.test_request_context(path="/protected", method="GET"):
        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=mock_validator,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request._is_proxy_artifact_path",
                return_value=False,
            ),
        ):
            response = before_request_hook()
            assert response is None  # Authorization succeeded
            mock_validator.assert_called_once_with("test_user")


def test_before_request_hook_validator_failure(client, mock_bridge):
    """Test authorization failure with validator"""
    mock_validator = MagicMock(return_value=False)

    with app.test_request_context(path="/protected", method="GET"):
        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=mock_validator,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request._is_proxy_artifact_path",
                return_value=False,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request.responses.make_forbidden_response",
                return_value=Response("Forbidden", status=403),
            ) as mock_forbidden,
        ):
            response = before_request_hook()
            assert response.status_code == 403  # type: ignore
            mock_validator.assert_called_once_with("test_user")
            mock_forbidden.assert_called_once()


def test_find_validator_logged_models():
    """Test _find_validator for logged model routes"""
    mock_request = MagicMock()
    mock_request.path = "/api/2.0/mlflow/logged-models/12345"
    mock_request.method = "GET"

    mock_pattern = MagicMock()
    mock_pattern.fullmatch.return_value = True
    mock_validator = lambda: True

    with patch(
        "mlflow_oidc_auth.hooks.before_request.LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS",
        {(mock_pattern, "GET"): mock_validator},
    ):
        result = _find_validator(mock_request)
        assert result == mock_validator
        mock_pattern.fullmatch.assert_called_once_with("/api/2.0/mlflow/logged-models/12345")


def test_find_validator_logged_models_no_match():
    """Test _find_validator for logged model routes with no match"""
    mock_request = MagicMock()
    mock_request.path = "/api/2.0/mlflow/logged-models/12345"
    mock_request.method = "GET"

    mock_pattern = MagicMock()
    mock_pattern.fullmatch.return_value = False
    mock_validator = lambda: True

    with patch(
        "mlflow_oidc_auth.hooks.before_request.LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS",
        {(mock_pattern, "GET"): mock_validator},
    ):
        result = _find_validator(mock_request)
        assert result is None
        mock_pattern.fullmatch.assert_called_once_with("/api/2.0/mlflow/logged-models/12345")


def test_find_validator_regular_routes():
    """Test _find_validator for regular routes"""
    mock_request = MagicMock()
    mock_request.path = "/api/2.0/mlflow/experiments/create"
    mock_request.method = "POST"

    mock_validator = lambda: True

    with patch(
        "mlflow_oidc_auth.hooks.before_request.BEFORE_REQUEST_VALIDATORS",
        {("/api/2.0/mlflow/experiments/create", "POST"): mock_validator},
    ):
        result = _find_validator(mock_request)
        assert result == mock_validator


def test_find_validator_no_match():
    """Test _find_validator when no validator is found"""
    mock_request = MagicMock()
    mock_request.path = "/unknown/path"
    mock_request.method = "GET"

    with (
        patch("mlflow_oidc_auth.hooks.before_request.BEFORE_REQUEST_VALIDATORS", {}),
        patch(
            "mlflow_oidc_auth.hooks.before_request.LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS",
            {},
        ),
    ):
        result = _find_validator(mock_request)
        assert result is None


def test_re_compile_path():
    """Test _re_compile_path function"""
    # Test path with angle brackets
    pattern = _re_compile_path("/api/2.0/experiments/<experiment_id>")
    assert pattern.pattern == "/api/2.0/experiments/([^/]+)"

    # Test path without angle brackets
    pattern = _re_compile_path("/api/2.0/experiments/search")
    assert pattern.pattern == "/api/2.0/experiments/search"

    # Test path with multiple parameters
    pattern = _re_compile_path("/api/2.0/experiments/<experiment_id>/runs/<run_id>")
    assert pattern.pattern == "/api/2.0/experiments/([^/]+)/runs/([^/]+)"


def test_re_compile_path_matching():
    """Test that _re_compile_path creates working regex patterns"""
    pattern = _re_compile_path("/api/2.0/experiments/<experiment_id>")

    # Should match valid paths
    assert pattern.fullmatch("/api/2.0/experiments/123") is not None
    assert pattern.fullmatch("/api/2.0/experiments/abc-def") is not None

    # Should not match invalid paths
    assert pattern.fullmatch("/api/2.0/experiments/") is None
    assert pattern.fullmatch("/api/2.0/experiments/123/extra") is None
    assert pattern.fullmatch("/api/2.0/other/123") is None


def test_is_proxy_artifact_path():
    """Test _is_proxy_artifact_path function"""
    # Test positive case
    assert _is_proxy_artifact_path("/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt") is True

    # Test negative case
    assert _is_proxy_artifact_path("/api/2.0/mlflow/experiments/search") is False

    # Test edge cases
    assert _is_proxy_artifact_path("/api/2.0/mlflow-artifacts/artifacts/") is True
    # Now recognised: every /mlflow-artifacts/ family is an artifact-proxy path, so an
    # unknown family reaches the validator lookup and is DENIED rather than skipped (#283).
    assert _is_proxy_artifact_path("/api/2.0/mlflow-artifacts/other") is True
    assert _is_proxy_artifact_path("/api/2.0/mlflow/experiments/get") is False


def test_get_proxy_artifact_validator_no_view_args():
    """Test _get_proxy_artifact_validator with no view_args (list operation)"""
    from mlflow_oidc_auth.validators import validate_can_read_experiment_artifact_proxy

    result = _get_proxy_artifact_validator("GET", None)
    assert result == validate_can_read_experiment_artifact_proxy


def test_get_proxy_artifact_validator_with_view_args():
    """Test _get_proxy_artifact_validator with view_args for different methods"""
    from mlflow_oidc_auth.validators import (
        validate_can_read_experiment_artifact_proxy,
        validate_can_update_experiment_artifact_proxy,
        validate_can_delete_experiment_artifact_proxy,
    )

    view_args = {"experiment_id": "123"}

    # Test GET (download)
    result = _get_proxy_artifact_validator("GET", view_args)
    assert result == validate_can_read_experiment_artifact_proxy

    # Test PUT (upload)
    result = _get_proxy_artifact_validator("PUT", view_args)
    assert result == validate_can_update_experiment_artifact_proxy

    # Test DELETE
    result = _get_proxy_artifact_validator("DELETE", view_args)
    assert result == validate_can_delete_experiment_artifact_proxy

    # Test unsupported method
    result = _get_proxy_artifact_validator("PATCH", view_args)
    assert result is None


def test_proxy_artifact_authorization_success(client, mock_bridge):
    """Test proxy artifact path authorization success"""
    with app.test_request_context(path="/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt", method="GET"):
        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=None,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request.validate_can_read_experiment_artifact_proxy",
                return_value=True,
            ) as mock_validator,
        ):
            response = before_request_hook()
            assert response is None  # Authorization succeeded
            mock_validator.assert_called_once_with("test_user")


def test_proxy_artifact_authorization_failure(client, mock_bridge):
    """Test proxy artifact path authorization failure"""
    with app.test_request_context(path="/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt", method="GET"):
        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=None,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request.validate_can_read_experiment_artifact_proxy",
                return_value=False,
            ) as mock_validator,
            patch(
                "mlflow_oidc_auth.hooks.before_request.responses.make_forbidden_response",
                return_value=Response("Forbidden", status=403),
            ) as mock_forbidden,
        ):
            response = before_request_hook()
            assert response.status_code == 403  # type: ignore
            mock_validator.assert_called_once_with("test_user")
            mock_forbidden.assert_called_once()


def test_proxy_artifact_no_validator(client, mock_bridge):
    """Test proxy artifact path when no validator is found"""
    with app.test_request_context(path="/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt", method="PATCH"):  # Unsupported method
        with patch(
            "mlflow_oidc_auth.hooks.before_request._get_proxy_artifact_validator",
            return_value=None,
        ):
            response = before_request_hook()
            # An artifact route with no validator must FAIL CLOSED: falling through
            # unchecked is how the mpu/presigned families went ungated (#283).
            assert response is not None
            assert response.status_code == 403


def test_proxy_artifact_upload_authorization(client, mock_bridge):
    """Test proxy artifact path authorization for upload (PUT)"""
    with app.test_request_context(path="/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt", method="PUT"):
        # Mock request.view_args to simulate Flask route matching
        with patch("mlflow_oidc_auth.hooks.before_request.request") as mock_request:
            mock_request.path = "/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt"
            mock_request.method = "PUT"
            mock_request.view_args = {"experiment_id": "experiment1"}

            with (
                patch(
                    "mlflow_oidc_auth.hooks.before_request._find_validator",
                    return_value=None,
                ),
                patch(
                    "mlflow_oidc_auth.hooks.before_request.validate_can_update_experiment_artifact_proxy",
                    return_value=True,
                ) as mock_validator,
            ):
                response = before_request_hook()
                assert response is None  # Authorization succeeded
                mock_validator.assert_called_once_with("test_user")


def test_proxy_artifact_delete_authorization(client, mock_bridge):
    """Test proxy artifact path authorization for delete"""
    with app.test_request_context(path="/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt", method="DELETE"):
        # Mock request.view_args to simulate Flask route matching
        with patch("mlflow_oidc_auth.hooks.before_request.request") as mock_request:
            mock_request.path = "/api/2.0/mlflow-artifacts/artifacts/experiment1/file.txt"
            mock_request.method = "DELETE"
            mock_request.view_args = {"experiment_id": "experiment1"}

            with (
                patch(
                    "mlflow_oidc_auth.hooks.before_request._find_validator",
                    return_value=None,
                ),
                patch(
                    "mlflow_oidc_auth.hooks.before_request.validate_can_delete_experiment_artifact_proxy",
                    return_value=True,
                ) as mock_validator,
            ):
                response = before_request_hook()
                assert response is None  # Authorization succeeded
                mock_validator.assert_called_once_with("test_user")


def test_logged_model_route_authorization(client, mock_bridge):
    """Test authorization for logged model routes"""
    with app.test_request_context(path="/api/2.0/mlflow/logged-models/12345", method="GET"):
        mock_validator = MagicMock(return_value=True)

        with patch(
            "mlflow_oidc_auth.hooks.before_request._find_validator",
            return_value=mock_validator,
        ):
            response = before_request_hook()
            assert response is None  # Authorization succeeded
            mock_validator.assert_called_once_with("test_user")


def test_logged_model_route_authorization_failure(client, mock_bridge):
    """Test authorization failure for logged model routes"""
    with app.test_request_context(path="/api/2.0/mlflow/logged-models/12345", method="GET"):
        mock_validator = MagicMock(return_value=False)

        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=mock_validator,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request.responses.make_forbidden_response",
                return_value=Response("Forbidden", status=403),
            ) as mock_forbidden,
        ):
            response = before_request_hook()
            assert response.status_code == 403  # type: ignore
            mock_validator.assert_called_once_with("test_user")
            mock_forbidden.assert_called_once()


def test_before_request_hook_debug_logging(client, mock_bridge):
    """Test that debug logging is called with correct parameters"""
    with app.test_request_context(path="/test/path", method="POST"):
        with (
            patch("mlflow_oidc_auth.hooks.before_request.logger.debug") as mock_debug,
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=None,
            ),
            patch(
                "mlflow_oidc_auth.hooks.before_request._is_proxy_artifact_path",
                return_value=False,
            ),
        ):
            before_request_hook()
            mock_debug.assert_called_once_with("Before request hook called for path: /test/path, method: POST, username: test_user, is admin: False")


def test_before_request_hook_execution_order(client, mock_bridge):
    """Test that hook execution follows the correct order: admin check -> validator -> proxy artifact"""
    with app.test_request_context(path="/test/path", method="GET"):
        mock_validator = MagicMock(return_value=True)

        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request.get_fastapi_admin_status",
                return_value=False,
            ) as mock_admin,
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=mock_validator,
            ) as mock_find_validator,
            patch(
                "mlflow_oidc_auth.hooks.before_request._is_proxy_artifact_path",
                return_value=False,
            ) as mock_is_proxy,
        ):
            before_request_hook()

            # Verify execution order by checking call order
            mock_admin.assert_called_once()
            mock_find_validator.assert_called_once()
            # _is_proxy_artifact_path should not be called since validator was found
            mock_is_proxy.assert_not_called()
            mock_validator.assert_called_once_with("test_user")


def test_before_request_hook_dependency_management(client, mock_bridge):
    """Test that hook properly manages dependencies between validators and proxy artifacts"""
    with app.test_request_context(path="/api/2.0/mlflow-artifacts/artifacts/exp1/file.txt", method="GET"):
        # When no regular validator is found, should check proxy artifacts
        with (
            patch(
                "mlflow_oidc_auth.hooks.before_request._find_validator",
                return_value=None,
            ) as mock_find_validator,
            patch(
                "mlflow_oidc_auth.hooks.before_request._is_proxy_artifact_path",
                return_value=True,
            ) as mock_is_proxy,
            patch(
                "mlflow_oidc_auth.hooks.before_request._get_proxy_artifact_validator",
                return_value=None,
            ) as mock_get_proxy_validator,
        ):
            response = before_request_hook()
            # Fail closed on an unclassifiable artifact route (#283).
            assert response is not None
            assert response.status_code == 403

            # Verify dependency chain
            mock_find_validator.assert_called_once()
            mock_is_proxy.assert_called_once_with("/api/2.0/mlflow-artifacts/artifacts/exp1/file.txt")
            # The path is now passed too, so the route family can be classified (#283).
            mock_get_proxy_validator.assert_called_once_with("GET", None, "/api/2.0/mlflow-artifacts/artifacts/exp1/file.txt")


def test_logged_model_before_request_validators_structure():
    """Test that LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS has correct structure"""
    # Verify that the validators dictionary contains compiled regex patterns
    assert len(LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS) > 0

    for (pattern, method), validator in LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS.items():
        # Pattern should be a compiled regex
        assert hasattr(pattern, "fullmatch"), f"Pattern {pattern} should be a compiled regex"
        # Method should be a string
        assert isinstance(method, str), f"Method {method} should be a string"
        # Validator should be callable or None (some endpoints may not have validators)
        assert validator is None or callable(validator), f"Validator {validator} should be callable or None"


def test_before_request_validators_structure():
    """Test that BEFORE_REQUEST_VALIDATORS has correct structure"""
    # Verify that the validators dictionary has the expected structure
    assert len(BEFORE_REQUEST_VALIDATORS) > 0

    for (path, method), validator in BEFORE_REQUEST_VALIDATORS.items():
        # Path should be a string
        assert isinstance(path, str), f"Path {path} should be a string"
        # Method should be a string
        assert isinstance(method, str), f"Method {method} should be a string"
        # Validator should be callable or None (some endpoints may not have validators)
        assert validator is None or callable(validator), f"Validator {validator} should be callable or None"


# ---------------------------------------------------------------------------
# _stash_gateway_context tests
# ---------------------------------------------------------------------------


class TestStashGatewayContext:
    """Tests for _stash_gateway_context which stashes gateway resource info in flask.g."""

    def test_noop_when_validator_is_none(self):
        """No stashing occurs when no validator matches the request."""
        with app.test_request_context(path="/some/random/path", method="GET"):
            from flask import g

            _stash_gateway_context(None)
            assert not hasattr(g, "_updating_gateway_endpoint_old_name")
            assert not hasattr(g, "_deleting_gateway_endpoint_name")
            assert not hasattr(g, "_deleting_gateway_secret_name")
            assert not hasattr(g, "_deleting_gateway_model_definition_name")

    def test_stash_update_endpoint_old_name(self):
        """Stashes old endpoint name on update via endpoint_id resolution."""
        from mlflow_oidc_auth.validators.gateway import (
            validate_can_update_gateway_endpoint,
        )

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/endpoints/update",
            method="POST",
            json={"endpoint_id": "ep-uuid-123", "name": "new-name"},
            content_type="application/json",
        ):
            from flask import g

            with patch(
                "mlflow_oidc_auth.validators.gateway._resolve_endpoint_name_from_id",
                return_value="old-endpoint-name",
            ):
                _stash_gateway_context(validate_can_update_gateway_endpoint)
                assert g._updating_gateway_endpoint_old_name == "old-endpoint-name"

    def test_stash_update_endpoint_old_name_for_the_update_endpoint_route(self):
        """UpdateGatewayEndpoint's own validator stashes the old name too (the rename cascade needs it)."""
        from mlflow_oidc_auth.hooks.before_request import BEFORE_REQUEST_HANDLERS
        from mlflow.protos.service_pb2 import UpdateGatewayEndpoint

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/endpoints/update",
            method="POST",
            json={"endpoint_id": "ep-uuid-123", "name": "new-name"},
            content_type="application/json",
        ):
            from flask import g

            with patch(
                "mlflow_oidc_auth.validators.gateway._resolve_endpoint_name_from_id",
                return_value="old-endpoint-name",
            ):
                _stash_gateway_context(BEFORE_REQUEST_HANDLERS[UpdateGatewayEndpoint])
                assert g._updating_gateway_endpoint_old_name == "old-endpoint-name"
                assert not hasattr(g, "_deleting_gateway_endpoint_name")

    def test_stash_update_model_definition_old_name(self):
        """UpdateGatewayModelDefinition stashes the current name for the rename cascade."""
        from mlflow_oidc_auth.hooks.before_request import BEFORE_REQUEST_HANDLERS
        from mlflow.protos.service_pb2 import UpdateGatewayModelDefinition

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/model-definitions/update",
            method="POST",
            json={"model_definition_id": "md-uuid-123", "name": "new-name"},
            content_type="application/json",
        ):
            from flask import g

            with patch(
                "mlflow_oidc_auth.validators.gateway._resolve_model_definition_name_from_id",
                return_value="old-model-def",
            ):
                _stash_gateway_context(BEFORE_REQUEST_HANDLERS[UpdateGatewayModelDefinition])
                assert g._updating_gateway_model_definition_old_name == "old-model-def"
                assert not hasattr(g, "_deleting_gateway_model_definition_name")

    def test_stash_delete_endpoint_name(self):
        """Stashes endpoint name on delete via endpoint_id resolution."""
        from mlflow_oidc_auth.validators.gateway import (
            validate_can_delete_gateway_endpoint,
        )

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/endpoints/delete",
            method="POST",
            json={"endpoint_id": "ep-uuid-456"},
            content_type="application/json",
        ):
            from flask import g

            with patch(
                "mlflow_oidc_auth.validators.gateway._resolve_endpoint_name_from_id",
                return_value="doomed-endpoint",
            ):
                _stash_gateway_context(validate_can_delete_gateway_endpoint)
                assert g._deleting_gateway_endpoint_name == "doomed-endpoint"

    def test_stash_delete_secret_uses_the_id_mlflow_deletes(self):
        """DeleteGatewaySecret carries only secret_id; a body secret_name must not pick another secret."""
        from mlflow_oidc_auth.validators.gateway import (
            validate_can_delete_gateway_secret,
        )

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/secrets/delete",
            method="POST",
            json={"secret_id": "s-uuid", "secret_name": "other-secret"},
            content_type="application/json",
        ):
            from flask import g

            with patch("mlflow_oidc_auth.validators.gateway._resolve_secret_name_from_id", return_value="deleted-secret"):
                _stash_gateway_context(validate_can_delete_gateway_secret)
            assert g._deleting_gateway_secret_name == "deleted-secret"

    def test_stash_delete_secret_ignores_a_name_without_an_id(self):
        from mlflow_oidc_auth.validators.gateway import (
            validate_can_delete_gateway_secret,
        )

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/secrets/delete",
            method="POST",
            json={"secret_name": "my-secret"},
            content_type="application/json",
        ):
            from flask import g

            _stash_gateway_context(validate_can_delete_gateway_secret)
            assert not hasattr(g, "_deleting_gateway_secret_name")

    def test_stash_delete_secret_name_from_id(self):
        """Stashes secret name on delete via secret_id resolution."""
        from mlflow_oidc_auth.validators.gateway import (
            validate_can_delete_gateway_secret,
        )

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/secrets/delete",
            method="POST",
            json={"secret_id": "secret-uuid-789"},
            content_type="application/json",
        ):
            from flask import g

            with patch(
                "mlflow_oidc_auth.validators.gateway._resolve_secret_name_from_id",
                return_value="resolved-secret",
            ):
                _stash_gateway_context(validate_can_delete_gateway_secret)
                assert g._deleting_gateway_secret_name == "resolved-secret"

    def test_stash_delete_model_definition_uses_the_id_mlflow_deletes(self):
        """DeleteGatewayModelDefinition carries only model_definition_id; a body name must not pick another."""
        from mlflow_oidc_auth.validators.gateway import (
            validate_can_delete_gateway_model_definition,
        )

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/model-definitions/delete",
            method="POST",
            json={"model_definition_id": "md-uuid", "name": "other-model-def"},
            content_type="application/json",
        ):
            from flask import g

            with patch("mlflow_oidc_auth.validators.gateway._resolve_model_definition_name_from_id", return_value="deleted-model-def"):
                _stash_gateway_context(validate_can_delete_gateway_model_definition)
            assert g._deleting_gateway_model_definition_name == "deleted-model-def"

    def test_stash_delete_model_definition_name_from_id(self):
        """Stashes model definition name on delete via model_definition_id resolution."""
        from mlflow_oidc_auth.validators.gateway import (
            validate_can_delete_gateway_model_definition,
        )

        with app.test_request_context(
            path="/api/3.0/mlflow/gateway/model-definitions/delete",
            method="POST",
            json={"model_definition_id": "md-uuid-101"},
            content_type="application/json",
        ):
            from flask import g

            with patch(
                "mlflow_oidc_auth.validators.gateway._resolve_model_definition_name_from_id",
                return_value="resolved-model-def",
            ):
                _stash_gateway_context(validate_can_delete_gateway_model_definition)
                assert g._deleting_gateway_model_definition_name == "resolved-model-def"

    def test_noop_for_unrelated_validator(self):
        """No stashing for validators not related to gateway operations."""
        unrelated_validator = MagicMock()
        with app.test_request_context(path="/api/2.0/mlflow/experiments/get", method="GET"):
            from flask import g

            _stash_gateway_context(unrelated_validator)
            assert not hasattr(g, "_updating_gateway_endpoint_old_name")
            assert not hasattr(g, "_deleting_gateway_endpoint_name")
            assert not hasattr(g, "_deleting_gateway_secret_name")
            assert not hasattr(g, "_deleting_gateway_model_definition_name")


# ---------------------------------------------------------------------------
# Phase 2: Missing security controls tests
# ---------------------------------------------------------------------------


class TestDenyNonAdmin:
    """Tests for _deny_non_admin sentinel validator."""

    def test_deny_non_admin_always_returns_false(self):
        """_deny_non_admin must always return False for any username."""
        assert _deny_non_admin("test_user") is False
        assert _deny_non_admin("admin_user") is False
        assert _deny_non_admin("") is False


class TestNewFlaskRouteValidators:
    """Tests for newly added Flask route validators (Phase 2 security controls)."""

    def test_invoke_scorer_has_no_get_binding(self):
        """MLflow registers /mlflow/scorer/invoke POST-only, so a GET entry is dead code."""
        from mlflow_oidc_auth.hooks.before_request import INVOKE_SCORER

        assert (INVOKE_SCORER, "GET") not in BEFORE_REQUEST_VALIDATORS

    def test_invoke_scorer_post_uses_its_own_validator(self):
        """Scorer invocation is authorized on the experiment, not on a gateway endpoint.

        It previously shared validate_gateway_proxy, whose parsing has nothing to do
        with what _invoke_scorer_handler reads (experiment_id / serialized_scorer /
        trace_ids from the JSON body). That mismatch became a hard 403 on every scorer
        invocation once the gateway validator was tightened for #288.
        """
        from mlflow_oidc_auth.hooks.before_request import INVOKE_SCORER
        from mlflow_oidc_auth.validators import validate_can_invoke_scorer

        assert BEFORE_REQUEST_VALIDATORS[(INVOKE_SCORER, "POST")] is validate_can_invoke_scorer

    def test_gateway_supported_providers_needs_use_on_any_endpoint(self):
        """GATEWAY_SUPPORTED_PROVIDERS GET route should use validate_can_use_any_gateway_endpoint."""
        from mlflow_oidc_auth.hooks.before_request import GATEWAY_SUPPORTED_PROVIDERS
        from mlflow_oidc_auth.validators import validate_can_use_any_gateway_endpoint

        assert (GATEWAY_SUPPORTED_PROVIDERS, "GET") in BEFORE_REQUEST_VALIDATORS
        assert BEFORE_REQUEST_VALIDATORS[(GATEWAY_SUPPORTED_PROVIDERS, "GET")] is validate_can_use_any_gateway_endpoint

    def test_gateway_supported_models_needs_use_on_any_endpoint(self):
        """GATEWAY_SUPPORTED_MODELS GET route should use validate_can_use_any_gateway_endpoint."""
        from mlflow_oidc_auth.hooks.before_request import GATEWAY_SUPPORTED_MODELS
        from mlflow_oidc_auth.validators import validate_can_use_any_gateway_endpoint

        assert (GATEWAY_SUPPORTED_MODELS, "GET") in BEFORE_REQUEST_VALIDATORS
        assert BEFORE_REQUEST_VALIDATORS[(GATEWAY_SUPPORTED_MODELS, "GET")] is validate_can_use_any_gateway_endpoint

    def test_gateway_provider_config_get_is_open_to_authenticated_users(self):
        """GATEWAY_PROVIDER_CONFIG GET is a static catalogue; any authenticated user may read it (#366)."""
        from mlflow_oidc_auth.hooks.before_request import (
            GATEWAY_PROVIDER_CONFIG,
            _allow_authenticated_gateway_config_read,
        )

        assert BEFORE_REQUEST_VALIDATORS[(GATEWAY_PROVIDER_CONFIG, "GET")] is _allow_authenticated_gateway_config_read

    def test_gateway_secrets_config_get_is_open_to_authenticated_users(self):
        """GATEWAY_SECRETS_CONFIG GET is open to authenticated users; after_request redacts it (#366)."""
        from mlflow_oidc_auth.hooks.before_request import (
            GATEWAY_SECRETS_CONFIG,
            _allow_authenticated_gateway_config_read,
        )

        assert BEFORE_REQUEST_VALIDATORS[(GATEWAY_SECRETS_CONFIG, "GET")] is _allow_authenticated_gateway_config_read

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    def test_gateway_config_writes_are_admin_only(self, method):
        """Every mutating verb on both gateway config routes is bound to _deny_non_admin."""
        from mlflow_oidc_auth.hooks.before_request import (
            GATEWAY_PROVIDER_CONFIG,
            GATEWAY_SECRETS_CONFIG,
        )

        assert BEFORE_REQUEST_VALIDATORS[(GATEWAY_PROVIDER_CONFIG, method)] is _deny_non_admin
        assert BEFORE_REQUEST_VALIDATORS[(GATEWAY_SECRETS_CONFIG, method)] is _deny_non_admin

    def test_admin_only_routes_deny_non_admin_users(self, client, mock_bridge):
        """Admin-only routes should return 403 for non-admin users."""
        from mlflow_oidc_auth.hooks.before_request import GATEWAY_PROVIDER_CONFIG

        with app.test_request_context(path=GATEWAY_PROVIDER_CONFIG, method="POST", json={}):
            with (
                patch(
                    "mlflow_oidc_auth.hooks.before_request._find_validator",
                    return_value=_deny_non_admin,
                ),
                patch(
                    "mlflow_oidc_auth.hooks.before_request.responses.make_forbidden_response",
                    return_value=Response("Forbidden", status=403),
                ) as mock_forbidden,
            ):
                response = before_request_hook()
                assert response.status_code == 403  # type: ignore
                mock_forbidden.assert_called_once()

    def test_admin_users_bypass_admin_only_routes(self, client, mock_bridge):
        """Admin users should bypass _deny_non_admin validators."""
        from mlflow_oidc_auth.hooks.before_request import GATEWAY_PROVIDER_CONFIG

        with app.test_request_context(path=GATEWAY_PROVIDER_CONFIG, method="POST", json={}):
            with patch(
                "mlflow_oidc_auth.hooks.before_request.get_fastapi_admin_status",
                return_value=True,
            ):
                response = before_request_hook()
                assert response is None  # Admin bypasses all validators


class TestGatewayConfigRoutesEndToEnd:
    """Issue #366: MLflow's gateway page loads both config routes; non-admins must not get 403.

    These drive before_request_hook through the real _find_validator, so they fail if the
    routing table binds the wrong validator, not just if a validator returns the wrong value.
    """

    @pytest.mark.parametrize("path_name", ["GATEWAY_PROVIDER_CONFIG", "GATEWAY_SECRETS_CONFIG"])
    @pytest.mark.parametrize("method", ["GET", "HEAD"])
    def test_non_admin_read_is_allowed(self, client, mock_bridge, path_name, method):
        from mlflow_oidc_auth.hooks import before_request as br

        path = getattr(br, path_name)
        query = "?provider=openai" if path_name == "GATEWAY_PROVIDER_CONFIG" else ""
        with app.test_request_context(path=path + query, method=method):
            assert before_request_hook() is None

    @pytest.mark.parametrize("path_name", ["GATEWAY_PROVIDER_CONFIG", "GATEWAY_SECRETS_CONFIG"])
    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    def test_non_admin_write_is_forbidden(self, client, mock_bridge, path_name, method):
        from mlflow_oidc_auth.hooks import before_request as br

        path = getattr(br, path_name)
        with app.test_request_context(path=path, method=method, json={"provider": "openai"}):
            response = before_request_hook()
            assert response is not None
            assert response.status_code == 403

    @pytest.mark.parametrize("path_name", ["GATEWAY_PROVIDER_CONFIG", "GATEWAY_SECRETS_CONFIG"])
    @pytest.mark.parametrize("method", ["POST", "DELETE"])
    def test_admin_write_is_not_blocked_by_the_hook(self, client, path_name, method):
        """Admins short-circuit validators; MLflow itself then answers 405 for an unregistered verb."""
        from mlflow_oidc_auth.hooks import before_request as br

        path = getattr(br, path_name)
        with (
            patch("mlflow_oidc_auth.hooks.before_request.get_fastapi_username", return_value="admin"),
            patch("mlflow_oidc_auth.hooks.before_request.get_fastapi_admin_status", return_value=True),
            app.test_request_context(path=path, method=method, json={}),
        ):
            assert before_request_hook() is None

    @pytest.mark.parametrize("path_name", ["GATEWAY_PROVIDER_CONFIG", "GATEWAY_SECRETS_CONFIG"])
    def test_unauthenticated_read_is_401(self, client, path_name):
        from mlflow_oidc_auth.hooks import before_request as br

        path = getattr(br, path_name)
        with (
            patch("mlflow_oidc_auth.hooks.before_request.get_fastapi_username", return_value=None),
            patch("mlflow_oidc_auth.hooks.before_request.get_fastapi_admin_status", return_value=False),
            app.test_request_context(path=path, method="GET"),
        ):
            response = before_request_hook()
            assert response is not None
            assert response.status_code == 401

    @pytest.mark.parametrize("path_name", ["GATEWAY_PROVIDER_CONFIG", "GATEWAY_SECRETS_CONFIG"])
    def test_unauthenticated_write_is_401(self, client, path_name):
        from mlflow_oidc_auth.hooks import before_request as br

        path = getattr(br, path_name)
        with (
            patch("mlflow_oidc_auth.hooks.before_request.get_fastapi_username", return_value=None),
            patch("mlflow_oidc_auth.hooks.before_request.get_fastapi_admin_status", return_value=False),
            app.test_request_context(path=path, method="POST", json={}),
        ):
            response = before_request_hook()
            assert response is not None
            assert response.status_code == 401

    def test_config_routes_are_bound_for_every_registered_verb(self):
        """Every verb MLflow registers on either config route has a validator; none falls through."""
        from mlflow.server import app as mlflow_flask_app

        rules = [r for r in mlflow_flask_app.url_map.iter_rules() if str(r).endswith(("mlflow/gateway/provider-config", "mlflow/gateway/secrets/config"))]
        assert len(rules) == 2
        for rule in rules:
            for method in (rule.methods or set()) - {"HEAD", "OPTIONS"}:
                assert BEFORE_REQUEST_VALIDATORS.get((str(rule), method)) is not None, f"{method} {rule} is unguarded"


class TestRoutePathConstants:
    """Tests that new route path constants are correctly defined."""

    def test_invoke_scorer_path(self):
        """INVOKE_SCORER must match the route MLflow actually registers, not a plausible string."""
        from mlflow.server import app as mlflow_flask_app

        from mlflow_oidc_auth.hooks.before_request import INVOKE_SCORER

        assert INVOKE_SCORER == "/ajax-api/3.0/mlflow/scorer/invoke"
        assert INVOKE_SCORER in {str(rule) for rule in mlflow_flask_app.url_map.iter_rules()}

    def test_gateway_supported_providers_path(self):
        """GATEWAY_SUPPORTED_PROVIDERS should point to the supported providers endpoint."""
        from mlflow_oidc_auth.hooks.before_request import GATEWAY_SUPPORTED_PROVIDERS

        assert "/mlflow/gateway/supported-providers" in GATEWAY_SUPPORTED_PROVIDERS

    def test_gateway_supported_models_path(self):
        """GATEWAY_SUPPORTED_MODELS should point to the supported models endpoint."""
        from mlflow_oidc_auth.hooks.before_request import GATEWAY_SUPPORTED_MODELS

        assert "/mlflow/gateway/supported-models" in GATEWAY_SUPPORTED_MODELS

    def test_gateway_provider_config_path(self):
        """GATEWAY_PROVIDER_CONFIG should point to the provider config endpoint."""
        from mlflow_oidc_auth.hooks.before_request import GATEWAY_PROVIDER_CONFIG

        assert "/mlflow/gateway/provider-config" in GATEWAY_PROVIDER_CONFIG

    def test_gateway_secrets_config_path(self):
        """GATEWAY_SECRETS_CONFIG must match the route MLflow actually registers."""
        from mlflow.server import app as mlflow_flask_app

        from mlflow_oidc_auth.hooks.before_request import GATEWAY_SECRETS_CONFIG

        assert GATEWAY_SECRETS_CONFIG == "/ajax-api/3.0/mlflow/gateway/secrets/config"
        assert GATEWAY_SECRETS_CONFIG in {str(rule) for rule in mlflow_flask_app.url_map.iter_rules()}


class TestBudgetPolicyForwardCompat:
    """Tests for Gateway Budget Policy forward-compatible imports."""

    def test_budget_policy_protos_list_exists(self):
        """_BUDGET_POLICY_PROTOS should be a list (possibly empty if protos unavailable)."""
        from mlflow_oidc_auth.hooks.before_request import _BUDGET_POLICY_PROTOS

        assert isinstance(_BUDGET_POLICY_PROTOS, list)

    def test_budget_policy_handlers_registered_if_protos_available(self):
        """If budget policy protos exist, they should be in BEFORE_REQUEST_HANDLERS."""
        from mlflow_oidc_auth.hooks.before_request import (
            _BUDGET_POLICY_PROTOS,
            BEFORE_REQUEST_HANDLERS,
        )

        for proto in _BUDGET_POLICY_PROTOS:
            assert proto in BEFORE_REQUEST_HANDLERS
            # The handler should deny non-admins (always return False)
            handler = BEFORE_REQUEST_HANDLERS[proto]
            assert handler("any_user") is False


class TestValidatorRouteCoverage:
    """Every validator must be keyed on a route MLflow actually serves, and be reachable."""

    def test_no_dead_validator_paths(self):
        """A validator on an unreachable path leaves the real endpoint unguarded."""
        from mlflow_oidc_auth.hooks.before_request import find_dead_validator_paths

        dead = find_dead_validator_paths()
        assert dead == [], f"validators keyed on paths that can never match a request: {dead}"

    def test_gateway_guardrail_routes_are_all_guarded(self):
        """Guardrails control content filtering, so every route must deny non-admins."""
        from mlflow.server import app as mlflow_flask_app

        from mlflow_oidc_auth.hooks.before_request import (
            BEFORE_REQUEST_VALIDATORS,
            _deny_non_admin,
        )

        guardrail_rules = [r for r in mlflow_flask_app.url_map.iter_rules() if "guardrail" in str(r)]
        assert guardrail_rules, "expected MLflow to register gateway guardrail routes"

        for rule in guardrail_rules:
            for method in rule.methods or set():
                if method in ("HEAD", "OPTIONS"):
                    continue
                assert BEFORE_REQUEST_VALIDATORS.get((str(rule), method)) is _deny_non_admin, f"{method} {rule} is not admin-guarded"

    def test_scorer_invoke_is_guarded(self):
        """Scorer invocation spends gateway budget, so it needs a permission check."""
        from mlflow_oidc_auth.hooks.before_request import (
            BEFORE_REQUEST_VALIDATORS,
            INVOKE_SCORER,
        )

        assert INVOKE_SCORER == "/ajax-api/3.0/mlflow/scorer/invoke"
        assert BEFORE_REQUEST_VALIDATORS.get((INVOKE_SCORER, "POST")) is not None

    def test_non_proto_flask_routes_are_guarded_under_every_spelling(self):
        """MLflow serves some of these under several prefixes, one of them malformed."""
        from mlflow.server import app as mlflow_flask_app

        from mlflow_oidc_auth.hooks.before_request import BEFORE_REQUEST_VALIDATORS

        sensitive = (
            "mlflow/experiments/search-datasets",
            "mlflow/get-trace-artifact",
            "mlflow/metrics/get-history-bulk",
            "mlflow/metrics/get-history-bulk-interval",
            "mlflow/upload-artifact",
            "mlflow/gateway-proxy",
            "mlflow/scorer/invoke",
        )
        guarded = {k[0] for k in BEFORE_REQUEST_VALIDATORS}
        unguarded = sorted(str(rule) for rule in mlflow_flask_app.url_map.iter_rules() if any(s in str(rule) for s in sensitive) and str(rule) not in guarded)
        assert unguarded == [], f"MLflow serves these without any permission check: {unguarded}"

    def test_parameterized_routes_resolve_for_concrete_paths(self):
        """Placeholder keys never equal a request path, so they need regex matching."""
        from mlflow_oidc_auth.hooks.before_request import _find_validator

        for path, method, expected in (
            ("/api/3.0/mlflow/prompt-optimization/jobs/abc123", "GET", "validate_can_read_prompt_optimization_job"),
            ("/api/3.0/mlflow/prompt-optimization/jobs/abc123", "DELETE", "validate_can_delete_prompt_optimization_job"),
            ("/ajax-api/3.0/mlflow/prompt-optimization/jobs/x/cancel", "POST", "validate_can_update_prompt_optimization_job"),
        ):
            validator = _find_validator(MagicMock(path=path, method=method))
            assert validator is not None, f"{method} {path} has no validator"
            assert validator.__name__ == expected

    def test_parameterized_pattern_does_not_match_deeper_paths(self):
        """<job_id> must match one segment, not swallow an arbitrary suffix."""
        from mlflow_oidc_auth.hooks.before_request import _find_validator

        req = MagicMock(path="/api/3.0/mlflow/prompt-optimization/jobs/abc/extra/deep", method="GET")
        assert _find_validator(req) is None


@pytest.mark.parametrize(
    "path, open_",
    [
        ("/custom-path/health", True),
        ("/custom-path/static-files/js/app.js", True),
        ("/custom-path/metrics", True),
        ("/custom-path/api/2.0/mlflow/users", False),
        # The prefix must end on a path boundary; a sibling directory is not the prefixed route.
        ("/custom-pathx/health", False),
        # The prefix is removed once, never repeatedly.
        ("/custom-path/custom-path/health", False),
    ],
)
def test_before_request_hook_honours_mlflow_static_prefix(monkeypatch, path, open_):
    """MLflow mounts /health under ``--static-prefix``; the probe must not require a session."""
    from mlflow.server.handlers import STATIC_PREFIX_ENV_VAR

    from mlflow_oidc_auth.hooks.before_request import before_request_hook

    monkeypatch.setenv(STATIC_PREFIX_ENV_VAR, "/custom-path")

    with (
        Flask(__name__).test_request_context(path),
        patch("mlflow_oidc_auth.hooks.before_request._get_auth_context", return_value=(None, False)),
        patch("mlflow_oidc_auth.hooks.before_request.responses.make_auth_required_response", return_value="auth-required"),
    ):
        assert before_request_hook() == (None if open_ else "auth-required")


@pytest.mark.parametrize("prefix", ["/healthcheck", "/static", "/metrics-ui", "/docs"])
def test_before_request_hook_static_prefix_overlapping_the_unprotected_list_opens_nothing(monkeypatch, prefix):
    """A static prefix beginning like an unprotected route must not open MLflow's routes in Flask."""
    from mlflow.server.handlers import STATIC_PREFIX_ENV_VAR

    from mlflow_oidc_auth.hooks.before_request import before_request_hook

    monkeypatch.setenv(STATIC_PREFIX_ENV_VAR, prefix)

    with (
        patch("mlflow_oidc_auth.hooks.before_request._get_auth_context", return_value=(None, False)),
        patch("mlflow_oidc_auth.hooks.before_request.responses.make_auth_required_response", return_value="auth-required"),
    ):
        for route in ("/api/2.0/mlflow/experiments/search", "/ajax-api/2.0/mlflow/users/current", "/graphql"):
            with Flask(__name__).test_request_context(f"{prefix}{route}"):
                assert before_request_hook() == "auth-required", f"{prefix}{route}"
        with Flask(__name__).test_request_context(f"{prefix}/health"):
            assert before_request_hook() is None
