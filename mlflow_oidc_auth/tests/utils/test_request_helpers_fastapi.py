"""
Test cases for mlflow_oidc_auth.utils.request_helpers_fastapi module.

This module contains comprehensive tests for FastAPI request handling functionality
including parameter extraction, authentication, and user information retrieval.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import asyncio

from fastapi import HTTPException, Request
from fastapi.security import HTTPBasicCredentials, HTTPAuthorizationCredentials
from mlflow.exceptions import MlflowException

from mlflow_oidc_auth.repository.user_token import TokenCheck
from mlflow_oidc_auth.utils.request_helpers_fastapi import (
    get_username_from_session,
    get_username_from_basic_auth,
    get_username_from_bearer_token,
    get_authenticated_username,
    get_username,
    get_is_admin,
    get_base_path,
)


class TestRequestHelpersFastAPI(unittest.TestCase):
    """Test cases for FastAPI request helper utility functions."""

    def setUp(self) -> None:
        """Set up test environment."""

    def tearDown(self) -> None:
        """Clean up test environment."""

    def test_get_username_from_session_with_state(self):
        """Test username extraction from request state."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = "state_user"

            result = await get_username_from_session(mock_request)
            self.assertEqual(result, "state_user")

        asyncio.run(test_async())

    def test_get_username_from_session_ignores_a_deactivated_user(self):
        """``resolve`` reports the active flag rather than filtering on it, so the middleware can
        audit "deactivated" separately. This helper feeds ``is_authenticated``, which is a
        dependency of an endpoint on an unprotected prefix, and must apply the check itself."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = None
            mock_request.session = {"session_id": "sid-inactive"}

            with patch("mlflow_oidc_auth.store.store") as mock_store:
                mock_store.resolve_auth_session.return_value = SimpleNamespace(username="gone@example.com", is_active=False)
                result = await get_username_from_session(mock_request)
            self.assertIsNone(result)

        asyncio.run(test_async())

    def test_get_username_from_session_with_session_fallback(self):
        """Test username extraction from session fallback."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = None
            mock_request.session = {"session_id": "sid-1"}

            with patch("mlflow_oidc_auth.store.store") as mock_store:
                mock_store.resolve_auth_session.return_value = SimpleNamespace(username="session_user", is_active=True)
                result = await get_username_from_session(mock_request)
            self.assertEqual(result, "session_user")

        asyncio.run(test_async())

    def test_get_username_from_session_no_username(self):
        """Test username extraction when no username is found."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = None
            mock_request.session = {}

            result = await get_username_from_session(mock_request)
            self.assertIsNone(result)

        asyncio.run(test_async())

    def test_get_username_from_session_no_state_attr(self):
        """Test username extraction when state has no username attribute."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            # Remove username attribute
            if hasattr(mock_request.state, "username"):
                delattr(mock_request.state, "username")
            mock_request.session = {"session_id": "sid-1"}

            with patch("mlflow_oidc_auth.store.store") as mock_store:
                mock_store.resolve_auth_session.return_value = SimpleNamespace(username="session_user", is_active=True)
                result = await get_username_from_session(mock_request)
            self.assertEqual(result, "session_user")

        asyncio.run(test_async())

    def test_get_username_from_session_session_error(self):
        """Test username extraction when session access fails."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = None
            # Make session access raise an exception
            mock_request.session = MagicMock()
            mock_request.session.get.side_effect = Exception("Session error")

            result = await get_username_from_session(mock_request)
            self.assertIsNone(result)

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store")
    def test_get_username_from_basic_auth_success(self, mock_store):
        """Test username extraction from basic auth credentials."""

        async def test_async():
            mock_credentials = HTTPBasicCredentials(username="test_user", password="test_pass")
            mock_user = MagicMock()
            mock_user.username = "test_user"
            mock_store.get_user_profile.return_value = mock_user
            mock_store.check_user_token.return_value = TokenCheck.OK

            result = await get_username_from_basic_auth(mock_credentials)
            self.assertEqual(result, "test_user")
            mock_store.get_user_profile.assert_called_once_with("test_user")

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store")
    def test_get_username_from_basic_auth_no_credentials(self, mock_store):
        """Test username extraction when no basic auth credentials provided."""

        async def test_async():
            result = await get_username_from_basic_auth(None)
            self.assertIsNone(result)
            mock_store.get_user_profile.assert_not_called()

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store")
    def test_get_username_from_basic_auth_user_not_found(self, mock_store):
        """Test username extraction when user is not found."""

        async def test_async():
            mock_credentials = HTTPBasicCredentials(username="nonexistent", password="test_pass")
            mock_store.check_user_token.return_value = TokenCheck.UNKNOWN_USER
            mock_store.get_user_profile.side_effect = Exception("User not found")

            result = await get_username_from_basic_auth(mock_credentials)
            self.assertIsNone(result)

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store")
    def test_get_username_from_basic_auth_no_username(self, mock_store):
        """Test username extraction when user has no username."""

        async def test_async():
            mock_credentials = HTTPBasicCredentials(username="test_user", password="test_pass")
            mock_user = MagicMock()
            mock_user.username = None
            mock_store.get_user_profile.return_value = mock_user
            mock_store.check_user_token.return_value = TokenCheck.OK

            result = await get_username_from_basic_auth(mock_credentials)
            self.assertIsNone(result)

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token")
    def test_get_username_from_bearer_token_success(self, mock_validate_token):
        """Test username extraction from bearer token."""

        async def test_async():
            mock_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="test_token")
            mock_validate_token.return_value = {"email": "user@example.com"}

            result = await get_username_from_bearer_token(mock_credentials)
            self.assertEqual(result, "user@example.com")
            mock_validate_token.assert_called_once_with("test_token")

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token")
    def test_get_username_from_bearer_token_no_credentials(self, mock_validate_token):
        """Test username extraction when no bearer token provided."""

        async def test_async():
            result = await get_username_from_bearer_token(None)
            self.assertIsNone(result)
            mock_validate_token.assert_not_called()

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token")
    def test_get_username_from_bearer_token_no_email(self, mock_validate_token):
        """Test username extraction when token has no email."""

        async def test_async():
            mock_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="test_token")
            mock_validate_token.return_value = {"sub": "user123"}  # No email field

            result = await get_username_from_bearer_token(mock_credentials)
            self.assertIsNone(result)

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token")
    def test_get_username_from_bearer_token_uses_preferred_username_fallback(self, mock_validate_token):
        """Test that the preferred_username fallback (via extract_username) still works here."""

        async def test_async():
            mock_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="test_token")
            mock_validate_token.return_value = {"preferred_username": "User.Name"}

            result = await get_username_from_bearer_token(mock_credentials)
            self.assertEqual(result, "user.name")  # normalized to lowercase

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token")
    def test_get_username_from_bearer_token_validation_error(self, mock_validate_token):
        """Test username extraction when token validation fails."""

        async def test_async():
            mock_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid_token")
            mock_validate_token.side_effect = Exception("Invalid token")

            result = await get_username_from_bearer_token(mock_credentials)
            self.assertIsNone(result)

        asyncio.run(test_async())

    def test_get_authenticated_username_session_auth(self):
        """Test authenticated username retrieval using session auth."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = "session_user"

            result = await get_authenticated_username(mock_request, None, None)
            self.assertEqual(result, "session_user")

        asyncio.run(test_async())

    def test_get_authenticated_username_basic_auth(self):
        """Test authenticated username retrieval using basic auth."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = None
            mock_request.session = {}

            result = await get_authenticated_username(mock_request, "basic_user", None)
            self.assertEqual(result, "basic_user")

        asyncio.run(test_async())

    def test_get_authenticated_username_bearer_auth(self):
        """Test authenticated username retrieval using bearer token."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = None
            mock_request.session = {}

            result = await get_authenticated_username(mock_request, None, "bearer_user")
            self.assertEqual(result, "bearer_user")

        asyncio.run(test_async())

    def test_get_authenticated_username_no_auth(self):
        """Test authenticated username retrieval when no auth is provided."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = None
            mock_request.session = {}

            with self.assertRaises(HTTPException) as cm:
                await get_authenticated_username(mock_request, None, None)
            self.assertEqual(cm.exception.status_code, 401)
            self.assertIn("Authentication required", cm.exception.detail)

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_authenticated_username")
    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_basic_auth")
    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_bearer_token")
    def test_get_username_success(self, mock_bearer, mock_basic, mock_authenticated):
        """Test legacy get_username function success."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_bearer.return_value = None
            mock_basic.return_value = None
            mock_authenticated.return_value = "test_user"

            result = await get_username(mock_request)
            self.assertEqual(result, "test_user")

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_authenticated_username")
    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_basic_auth")
    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_bearer_token")
    def test_get_username_http_exception(self, mock_bearer, mock_basic, mock_authenticated):
        """Test legacy get_username function with HTTP exception."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_bearer.return_value = None
            mock_basic.return_value = None
            mock_authenticated.side_effect = HTTPException(status_code=401, detail="Auth required")

            with self.assertRaises(MlflowException) as cm:
                await get_username(mock_request)
            self.assertEqual(cm.exception.error_code, "INVALID_PARAMETER_VALUE")
            self.assertIn("Auth required", str(cm.exception))

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store")
    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username")
    def test_get_is_admin_true(self, mock_get_username, mock_store):
        """Test admin status retrieval when user is admin."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_get_username.return_value = "admin_user"
            mock_user = MagicMock()
            mock_user.is_admin = True
            mock_store.get_user_profile.return_value = mock_user

            result = await get_is_admin(mock_request)
            self.assertTrue(result)
            mock_store.get_user_profile.assert_called_once_with("admin_user")

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store")
    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username")
    def test_get_is_admin_false(self, mock_get_username, mock_store):
        """Test admin status retrieval when user is not admin."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_get_username.return_value = "regular_user"
            mock_user = MagicMock()
            mock_user.is_admin = False
            mock_store.get_user_profile.return_value = mock_user

            result = await get_is_admin(mock_request)
            self.assertFalse(result)

        asyncio.run(test_async())

    def test_get_base_path_uses_root_path(self):
        """The prefix recorded in the scope's root_path is the base path."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.headers = {}
            mock_request.scope = {"root_path": "/my-app/"}
            mock_request.base_url = MagicMock()
            mock_request.base_url.path = ""

            result = await get_base_path(mock_request)
            self.assertEqual(result, "/my-app")

        asyncio.run(test_async())

    def test_get_base_path_ignores_forwarded_prefix_header(self):
        """The raw X-Forwarded-Prefix header is not read; only what the proxy middleware recorded counts."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.headers = {"x-forwarded-prefix": "/my-app/"}
            mock_request.scope = {"root_path": ""}
            mock_request.base_url = MagicMock()
            mock_request.base_url.path = ""

            result = await get_base_path(mock_request)
            self.assertEqual(result, "")

        asyncio.run(test_async())

    def test_get_base_path_drops_non_path_prefix(self):
        """A prefix that does not start with a single slash is dropped."""

        async def test_async():
            for value in ("//other.example", "//", "my-app", "///x"):
                mock_request = MagicMock(spec=Request)
                mock_request.headers = {}
                mock_request.scope = {"root_path": value}
                mock_request.base_url = MagicMock()
                mock_request.base_url.path = ""

                result = await get_base_path(mock_request)
                self.assertEqual(result, "", value)

        asyncio.run(test_async())

    def test_get_base_path_with_base_url_path(self):
        """Test base path extraction with base URL path."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.headers = {}
            mock_request.base_url = MagicMock()
            mock_request.base_url.path = "/api/v1/"

            result = await get_base_path(mock_request)
            self.assertEqual(result, "/api/v1")

        asyncio.run(test_async())

    def test_get_base_path_empty(self):
        """Test base path extraction when no path is available."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.headers = {}
            mock_request.base_url = MagicMock()
            mock_request.base_url.path = ""

            result = await get_base_path(mock_request)
            self.assertEqual(result, "")

        asyncio.run(test_async())


class TestBasicAuthDependencyNeverTrustsATypedUsername:
    def _app(self):
        from fastapi import Depends, FastAPI

        from mlflow_oidc_auth.utils.request_helpers_fastapi import get_authenticated_username

        app = FastAPI()

        @app.get("/unprotected/who")
        async def who(username: str = Depends(get_authenticated_username)):
            return {"username": username}

        return app

    def test_a_wrong_secret_for_an_existing_admin_is_not_authenticated(self):
        from fastapi.testclient import TestClient

        with patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store") as store:
            store.check_user_token.return_value = TokenCheck.MISMATCH
            store.get_user_profile.return_value = MagicMock(username="admin@corp", active=True)
            response = TestClient(self._app()).get("/unprotected/who", auth=("admin@corp", "wrong"))
        assert response.status_code == 401
        store.get_user_profile.assert_not_called()

    def test_a_valid_token_authenticates(self):
        from fastapi.testclient import TestClient

        with patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store") as store:
            store.check_user_token.return_value = TokenCheck.OK
            store.get_user_profile.return_value = MagicMock(username="admin@corp", active=True)
            response = TestClient(self._app()).get("/unprotected/who", auth=("Admin@Corp", "good"))
        assert response.status_code == 200 and response.json() == {"username": "admin@corp"}
        store.check_user_token.assert_called_once_with("admin@corp", "good")

    def test_a_deactivated_account_with_a_valid_token_is_not_authenticated(self):
        from fastapi.testclient import TestClient

        with patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store") as store:
            store.check_user_token.return_value = TokenCheck.OK
            store.get_user_profile.return_value = MagicMock(username="admin@corp", active=False)
            response = TestClient(self._app()).get("/unprotected/who", auth=("admin@corp", "good"))
        assert response.status_code == 401

    def test_the_identity_the_middleware_established_is_used_without_re_verifying(self):
        async def run():
            request = MagicMock(spec=Request)
            request.state = MagicMock(username="established@example.com")
            with (
                patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store") as store,
                patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token_async") as validate,
            ):
                basic = await get_username_from_basic_auth(HTTPBasicCredentials(username="x", password="y"), request)
                bearer = await get_username_from_bearer_token(HTTPAuthorizationCredentials(scheme="Bearer", credentials="t"), request)
            assert basic == bearer == "established@example.com"
            store.check_user_token.assert_not_called()
            validate.assert_not_called()

        asyncio.run(run())


class TestSessionWinsOverBearer:
    def test_a_valid_session_is_used_and_the_bearer_is_not_validated(self):
        from fastapi import Depends, FastAPI
        from fastapi.testclient import TestClient

        from mlflow_oidc_auth.auth import JwksUnavailable
        from mlflow_oidc_auth.utils.request_helpers_fastapi import get_authenticated_username

        app = FastAPI()

        @app.get("/unprotected/who")
        async def who(username: str = Depends(get_authenticated_username)):
            return {"username": username}

        calls = []

        async def unavailable(token, validator=None):
            calls.append(token)
            raise JwksUnavailable("idp down")

        with (
            patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_session", return_value="session-user@example.com"),
            patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token_async", unavailable),
        ):
            response = TestClient(app).get("/unprotected/who", headers={"Authorization": "Bearer tok"})
        assert response.status_code == 200 and response.json() == {"username": "session-user@example.com"}
        assert calls == [], "a request that is already authenticated must not wait on the IdP"

    def test_without_a_session_an_unavailable_idp_is_a_503(self):
        from fastapi import Depends, FastAPI
        from fastapi.testclient import TestClient

        from mlflow_oidc_auth.auth import JwksUnavailable
        from mlflow_oidc_auth.utils.request_helpers_fastapi import get_authenticated_username

        app = FastAPI()

        @app.get("/unprotected/who")
        async def who(username: str = Depends(get_authenticated_username)):
            return {"username": username}

        async def unavailable(token, validator=None):
            raise JwksUnavailable("idp down")

        with (
            patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_session", return_value=None),
            patch("mlflow_oidc_auth.utils.request_helpers_fastapi.validate_token_async", unavailable),
        ):
            response = TestClient(app).get("/unprotected/who", headers={"Authorization": "Bearer tok"})
        assert response.status_code == 503 and "Retry-After" in response.headers

    def test_the_identity_parameters_cannot_be_set_from_the_query_string(self):
        from fastapi import Depends, FastAPI
        from fastapi.testclient import TestClient

        from mlflow_oidc_auth.utils.request_helpers_fastapi import get_authenticated_username

        app = FastAPI()

        @app.get("/unprotected/who")
        async def who(username: str = Depends(get_authenticated_username)):
            return {"username": username}

        with patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_session", return_value=None):
            response = TestClient(app).get("/unprotected/who?basic_username=admin@corp&bearer_username=admin@corp")
        assert response.status_code == 401


if __name__ == "__main__":
    unittest.main()
