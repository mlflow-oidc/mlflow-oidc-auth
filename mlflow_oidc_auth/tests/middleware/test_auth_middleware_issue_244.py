"""Issue #244: bearer validation off the event loop, and failed basic-auth credentials audited."""

import asyncio
import base64
import logging
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from mlflow_oidc_auth.middleware import auth_middleware as mw
from mlflow_oidc_auth.middleware import AuthMiddleware
from mlflow_oidc_auth.repository.user_token import TokenCheck


@pytest.fixture
def middleware():
    return AuthMiddleware(MagicMock())


@pytest.fixture(autouse=True)
def _fresh_denial_cache():
    mw._denial_audit_seen.clear()
    yield
    mw._denial_audit_seen.clear()


def _basic(username, secret):
    return "Basic " + base64.b64encode(f"{username}:{secret}".encode()).decode()


class TestBearerValidationOffTheLoop:
    @pytest.mark.asyncio
    async def test_validation_runs_in_a_worker_thread(self, middleware):
        threads = []

        def validate(token):
            threads.append(threading.current_thread())
            raise ValueError("stop here")

        with patch.object(mw, "validate_token", validate):
            ok, _, _ = await middleware._authenticate_bearer_token("Bearer tok")
        assert ok is False
        assert threads and threads[0] is not threading.current_thread()

    @pytest.mark.asyncio
    async def test_a_slow_jwks_fetch_does_not_block_the_loop(self, middleware):
        def slow_validate(token):
            time.sleep(0.5)  # stands in for a synchronous JWKS fetch
            raise ValueError("stop here")

        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        task = asyncio.create_task(ticker())
        with patch.object(mw, "validate_token", slow_validate):
            await middleware._authenticate_bearer_token("Bearer tok")
        task.cancel()
        assert ticks >= 10, "the event loop stalled while the token was being validated"


class TestFailedBasicAuthCredentials:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", [TokenCheck.MALFORMED, TokenCheck.UNKNOWN, TokenCheck.MISMATCH, TokenCheck.EXPIRED, False])
    async def test_every_reason_gets_the_same_client_answer_and_its_own_audit_reason(self, middleware, outcome):
        store = MagicMock()
        store.check_user_token.return_value = outcome
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            result = await middleware._authenticate_basic_auth(_basic("Mallory@Example.com", "s3cr3t-value"))
        assert result == (False, None, "Invalid basic auth credentials")
        emit.assert_called_once()
        args, kwargs = emit.call_args
        assert args[0] == "auth.denied_bad_credentials"
        assert kwargs["actor"] == "mallory@example.com"
        assert kwargs["status"] == "denied"
        assert kwargs["detail"]["reason"] == (outcome.value if isinstance(outcome, TokenCheck) else "invalid")
        assert "s3cr3t-value" not in repr(emit.call_args)

    @pytest.mark.asyncio
    async def test_repeats_are_rate_limited_per_claimed_username(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for _ in range(5):
                await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
            await middleware._authenticate_basic_auth(_basic("b@example.com", "x"))
        assert emit.call_count == 2

    @pytest.mark.asyncio
    async def test_the_secret_is_never_logged(self, middleware, caplog):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        secret = "mlf_deadbeef_SUPERSECRETVALUE"
        with caplog.at_level(logging.DEBUG), patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            await middleware._authenticate_basic_auth(_basic("a@example.com", secret))
        assert secret not in caplog.text
        assert "SUPERSECRETVALUE" not in repr(emit.call_args)
        assert "hash_mismatch" in caplog.text

    @pytest.mark.asyncio
    async def test_success_emits_nothing(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.OK
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            ok, username, _ = await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert ok is True and username == "a@example.com"
        emit.assert_not_called()
