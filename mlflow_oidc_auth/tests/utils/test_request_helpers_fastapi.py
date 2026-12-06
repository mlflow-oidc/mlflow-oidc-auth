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
from mlflow.exceptions import MlflowException

from mlflow_oidc_auth.utils.request_helpers_fastapi import (
    get_username_from_session,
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

    def test_a_credential_header_without_a_middleware_identity_authenticates_nothing(self):
        """Only the identity the middleware established (or the session) counts; a typed name or token is not one."""

        async def test_async():
            request = MagicMock(spec=Request)
            request.state = MagicMock(username=None)
            request.session = {}
            request.headers = {"authorization": "Bearer token"}
            with (
                patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store") as mock_store,
                patch("mlflow_oidc_auth.auth.validate_token") as validate,
                patch("mlflow_oidc_auth.auth.validate_token_async") as validate_async,
            ):
                with self.assertRaises(HTTPException):
                    await get_authenticated_username(request)
            mock_store.get_user_profile.assert_not_called()
            mock_store.check_user_token.assert_not_called()
            validate.assert_not_called()
            validate_async.assert_not_called()

        asyncio.run(test_async())

    def test_get_authenticated_username_session_auth(self):
        """Test authenticated username retrieval using session auth."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = "session_user"

            result = await get_authenticated_username(mock_request)
            self.assertEqual(result, "session_user")

        asyncio.run(test_async())

    def test_get_authenticated_username_basic_auth(self):
        """Test authenticated username retrieval using basic auth."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = "basic_user"
            mock_request.state.auth_method = "basic"

            result = await get_authenticated_username(mock_request)
            self.assertEqual(result, "basic_user")

        asyncio.run(test_async())

    def test_get_authenticated_username_bearer_auth(self):
        """Test authenticated username retrieval using bearer token."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_request.state = MagicMock()
            mock_request.state.username = "bearer_user"
            mock_request.state.auth_method = "bearer"

            result = await get_authenticated_username(mock_request)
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
                await get_authenticated_username(mock_request)
            self.assertEqual(cm.exception.status_code, 401)
            self.assertIn("Authentication required", cm.exception.detail)

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_authenticated_username")
    def test_get_username_success(self, mock_authenticated):
        """Test legacy get_username function success."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
            mock_authenticated.return_value = "test_user"

            result = await get_username(mock_request)
            self.assertEqual(result, "test_user")

        asyncio.run(test_async())

    @patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_authenticated_username")
    def test_get_username_http_exception(self, mock_authenticated):
        """Test legacy get_username function with HTTP exception."""

        async def test_async():
            mock_request = MagicMock(spec=Request)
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


class TestUnprotectedPrefixesAreNotAnAuthenticationPath:
    """Behind a prefix the middleware does not protect, a credential header authenticates nothing without the middleware's verification."""

    def _app(self):
        from fastapi import Depends, FastAPI

        from mlflow_oidc_auth.utils.request_helpers_fastapi import get_authenticated_username, is_authenticated

        app = FastAPI()

        @app.get("/unprotected/who")
        async def who(username: str = Depends(get_authenticated_username)):
            return {"username": username}

        @app.get("/unprotected/authed")
        async def authed(ok: bool = Depends(is_authenticated)):
            return {"ok": ok}

        return app

    def test_a_basic_header_on_an_unprotected_prefix_authenticates_nothing_without_middleware_verification(self):
        from fastapi.testclient import TestClient

        with (
            patch("mlflow_oidc_auth.utils.request_helpers_fastapi.store") as store,
            patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_session", return_value=None),
        ):
            client = TestClient(self._app())
            for creds in (("admin@corp", "wrong"), ("admin@corp:wrong", "x"), ("Admin@Corp", "good")):
                assert client.get("/unprotected/who", auth=creds).status_code == 401, creds
            assert client.get("/unprotected/authed", auth=("admin@corp", "wrong")).json() == {"ok": False}
        store.get_user_profile.assert_not_called()
        store.check_user_token.assert_not_called()

    def test_a_bearer_header_does_not_authenticate(self):
        from fastapi.testclient import TestClient

        with (
            patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_session", return_value=None),
            patch("mlflow_oidc_auth.auth.validate_token") as validate,
            patch("mlflow_oidc_auth.auth.validate_token_async") as validate_async,
        ):
            client = TestClient(self._app())
            assert client.get("/unprotected/who", headers={"Authorization": "Bearer tok"}).status_code == 401
            assert client.get("/unprotected/authed", headers={"Authorization": "Bearer tok"}).json() == {"ok": False}
        validate.assert_not_called()
        validate_async.assert_not_called()

    def test_the_identity_the_middleware_established_is_used(self):
        async def run():
            request = MagicMock(spec=Request)
            request.state = MagicMock(username="established@example.com", auth_method="basic")
            assert await get_authenticated_username(request) == "established@example.com"
            request.state = MagicMock(username="established@example.com", auth_method="bearer")
            assert await get_authenticated_username(request) == "established@example.com"

        asyncio.run(run())

    def test_get_username_and_is_authenticated_return_the_middleware_identity(self):
        from mlflow_oidc_auth.utils.request_helpers_fastapi import get_username, is_authenticated

        async def run():
            request = MagicMock(spec=Request)
            request.state = MagicMock(username="established@example.com")
            assert await get_username(request) == "established@example.com"
            assert await is_authenticated(request) is True

        asyncio.run(run())

    def test_a_valid_session_still_authenticates(self):
        from fastapi.testclient import TestClient

        with patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_session", return_value="session-user@example.com"):
            response = TestClient(self._app()).get("/unprotected/who")
        assert response.status_code == 200 and response.json() == {"username": "session-user@example.com"}

    def test_the_identity_parameters_cannot_be_set_from_the_query_string(self):
        from fastapi.testclient import TestClient

        with patch("mlflow_oidc_auth.utils.request_helpers_fastapi.get_username_from_session", return_value=None):
            response = TestClient(self._app()).get("/unprotected/who?basic_username=admin@corp&bearer_username=admin@corp")
        assert response.status_code == 401


class TestSessionFallbackRunsOffTheLoop:
    def test_the_lookup_goes_through_the_auth_pool_and_a_failure_is_no_session(self):
        from mlflow_oidc_auth.middleware import auth_middleware

        request = MagicMock(spec=Request)
        request.state = MagicMock(username=None)
        request.session = {"session_id": "sid"}
        calls = []

        async def run(fn, *args, timeout=None):
            calls.append((fn, args, timeout))
            return SimpleNamespace(username="alice", is_active=True)

        with patch.object(auth_middleware._AUTH_DB_POOL, "run", run), patch("mlflow_oidc_auth.store.store") as store:
            assert asyncio.run(get_username_from_session(request)) == "alice"
        assert calls and calls[0][2] is not None
        calls[0][0](*calls[0][1])  # the worker resolves the attribute itself
        store.resolve_auth_session.assert_called_once_with("sid")

        async def broken(fn, *args, timeout=None):
            raise RuntimeError("database down")

        with patch.object(auth_middleware._AUTH_DB_POOL, "run", broken):
            assert asyncio.run(get_username_from_session(request)) is None


class TestSessionFallbackOutageIsA503(unittest.TestCase):
    @staticmethod
    def _request():
        request = MagicMock(spec=Request)
        request.state = MagicMock(username=None)
        request.session = {"session_id": "sid"}
        return request

    def test_a_saturated_pool_is_a_503_with_retry_after(self):
        from mlflow_oidc_auth.auth import AuthUnavailable
        from mlflow_oidc_auth.middleware import auth_middleware

        async def full(fn, *args, timeout=None):
            raise AuthUnavailable("full")

        with patch.object(auth_middleware._AUTH_DB_POOL, "run", full):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(get_username_from_session(self._request()))
            assert caught.exception.status_code == 503 and "Retry-After" in caught.exception.headers
            with self.assertRaises(HTTPException) as caught:  # the legacy helpers keep it a 503
                asyncio.run(get_username(self._request()))
            assert caught.exception.status_code == 503
            from mlflow_oidc_auth.utils.request_helpers_fastapi import is_authenticated

            with self.assertRaises(HTTPException) as caught:  # what /oidc/ui/config.json depends on
                asyncio.run(is_authenticated(self._request()))
            assert caught.exception.status_code == 503

    def test_an_ordinary_error_is_still_no_session(self):
        from mlflow_oidc_auth.middleware import auth_middleware

        async def broken(fn, *args, timeout=None):
            raise RuntimeError("boom")

        with patch.object(auth_middleware._AUTH_DB_POOL, "run", broken):
            assert asyncio.run(get_username_from_session(self._request())) is None


if __name__ == "__main__":
    unittest.main()
