"""Issue #244: bearer validation off the event loop, and failed basic-auth credentials audited."""

import asyncio
import base64
import logging
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from mlflow_oidc_auth import auth as auth_module
from mlflow_oidc_auth.middleware import auth_middleware as mw
from mlflow_oidc_auth.middleware import AuthMiddleware
from mlflow_oidc_auth.repository.user_token import TokenCheck


@pytest.fixture
def middleware():
    return AuthMiddleware(MagicMock())


@pytest.fixture(autouse=True)
def _fresh_denial_cache():
    def reset():
        mw._denial_audit_seen.clear()
        mw._bad_credentials_state.update(known=mw._new_bad_credentials_state(), unknown=mw._new_bad_credentials_state())

    reset()
    yield
    reset()


def _basic(username, secret):
    return "Basic " + base64.b64encode(f"{username}:{secret}".encode()).decode()


def _needs_fetch_once(inner):
    """A validate_token double: refuses offline (as a cache miss does), then validates for real."""

    def validate(token):
        from mlflow_oidc_auth.auth import _jwks_offline, JwksNeedsFetch

        if _jwks_offline.get():
            raise JwksNeedsFetch("miss", lead=auth_module._JwksFlight())
        return inner(token)

    return validate


class TestBearerValidationOffTheLoop:
    @pytest.mark.asyncio
    async def test_a_cache_miss_is_validated_in_the_bearer_pool(self, middleware):
        names = []

        def inner(token):
            names.append(threading.current_thread().name)
            raise ValueError("stop here")

        with patch.object(mw, "validate_token", _needs_fetch_once(inner)):
            ok, _, _ = await middleware._authenticate_bearer_token("Bearer tok")
        assert ok is False
        assert names[0].startswith("mlflow-oidc-bearer-auth")
        assert auth_module._BEARER_AUTH_EXECUTOR._max_workers == 8

    @pytest.mark.asyncio
    async def test_cached_keys_validate_inline_even_with_the_pool_saturated(self, middleware):
        release = threading.Event()
        loop = asyncio.get_running_loop()
        blockers = [loop.run_in_executor(auth_module._BEARER_AUTH_EXECUTOR, release.wait, 10) for _ in range(8)]
        calls = []

        def cached(token):
            calls.append(threading.current_thread())
            raise ValueError("stop here")  # a cache hit: no JwksNeedsFetch

        try:
            with patch.object(mw, "validate_token", cached):
                await asyncio.wait_for(middleware._authenticate_bearer_token("Bearer tok"), timeout=2)
        finally:
            release.set()
            await asyncio.gather(*blockers)
        assert calls == [threading.current_thread()]

    @pytest.mark.asyncio
    async def test_a_slow_jwks_fetch_does_not_block_the_loop(self, middleware):
        def slow(token):
            time.sleep(0.5)  # stands in for a synchronous JWKS fetch
            raise ValueError("stop here")

        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        task = asyncio.create_task(ticker())
        with patch.object(mw, "validate_token", _needs_fetch_once(slow)):
            await middleware._authenticate_bearer_token("Bearer tok")
        task.cancel()
        assert ticks >= 10, "the event loop stalled while the token was being validated"


class TestFailedBasicAuthCredentials:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", [TokenCheck.MALFORMED, TokenCheck.UNKNOWN_USER, TokenCheck.UNKNOWN, TokenCheck.MISMATCH, TokenCheck.EXPIRED, False])
    async def test_every_reason_gets_the_same_client_answer_and_its_own_audit_reason(self, middleware, outcome):
        store = MagicMock()
        store.check_user_token.return_value = outcome
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            result = await middleware._authenticate_basic_auth(_basic("Mallory@Example.com", "s3cr3t-value"), "203.0.113.9")
        assert result == (False, None, "Invalid basic auth credentials")
        emit.assert_called_once()
        args, kwargs = emit.call_args
        assert args[0] == "auth.denied_bad_credentials"
        # The claimed name is data, never the actor: anyone could otherwise write audit events as any user.
        assert kwargs["actor"] == "anonymous"
        assert "resource_id" not in kwargs
        if outcome in (TokenCheck.UNKNOWN, TokenCheck.MISMATCH, TokenCheck.EXPIRED):
            assert kwargs["detail"]["claimed_username"] == "mallory@example.com"  # a real account: as typed
        else:
            assert kwargs["detail"]["claimed_username"] == "redacted(len=16-63)"
            assert "sha256" not in repr(kwargs)
            assert "mallory" not in repr(kwargs)
        assert kwargs["status"] == "denied"
        assert kwargs["detail"]["reason"] == (outcome.value if isinstance(outcome, TokenCheck) else "invalid")
        assert kwargs["detail"]["client"] == "203.0.113.9"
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

    @pytest.mark.asyncio
    async def test_a_different_reason_for_the_same_name_is_not_masked(self, middleware):
        store = MagicMock()
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for outcome in (TokenCheck.MALFORMED, TokenCheck.MISMATCH):
                store.check_user_token.return_value = outcome
                await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert [c.kwargs["detail"]["reason"] for c in emit.call_args_list] == ["malformed", "hash_mismatch"]

    @pytest.mark.asyncio
    async def test_rotating_usernames_hit_a_global_cap_and_never_touch_the_other_denial_cache(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.UNKNOWN_USER
        mw._denial_audit_seen[("victim", "inactive")] = True
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for i in range(mw.BAD_CREDENTIALS_AUDIT_BUDGET + 50):
                await middleware._authenticate_basic_auth(_basic(f"user{i}@example.com", "x"))
        events = [c for c in emit.call_args_list if c.args[0] == "auth.denied_bad_credentials"]
        assert len(events) == mw.BAD_CREDENTIALS_AUDIT_BUDGET
        assert ("victim", "inactive") in mw._denial_audit_seen
        assert len(mw._denial_audit_seen) == 1

    @pytest.mark.asyncio
    async def test_info_only_when_the_event_is_emitted(self, middleware, caplog):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        with caplog.at_level(logging.DEBUG, logger="uvicorn"), patch.object(mw, "store", store), patch.object(mw, "emit_audit_event"):
            for _ in range(3):
                await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        rejected = [r for r in caplog.records if "credentials rejected" in r.getMessage()]
        assert [r.levelno for r in rejected] == [logging.INFO, logging.DEBUG, logging.DEBUG]

    @pytest.mark.asyncio
    async def test_exhausting_the_budget_leaves_a_visible_marker_once_and_a_summary_later(self, middleware, caplog):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.UNKNOWN_USER
        with caplog.at_level(logging.WARNING, logger="uvicorn"), patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for i in range(mw.BAD_CREDENTIALS_AUDIT_BUDGET + 20):
                await middleware._authenticate_basic_auth(_basic(f"user{i}@example.com", "x"))
            markers = [c for c in emit.call_args_list if c.args[0] == mw.BAD_CREDENTIALS_SUPPRESSED_EVENT]
            assert len(markers) == 1 and markers[0].kwargs["detail"]["state"] == "budget_exceeded"
            assert "exceeded the audit budget" in caplog.text
            mw._bad_credentials_state["unknown"]["start"] -= mw.DENIAL_AUDIT_WINDOW_SECONDS + 1  # the window closes
            await middleware._authenticate_basic_auth(_basic("late@example.com", "x"))
        closed = [c.kwargs["detail"] for c in emit.call_args_list if c.args[0] == mw.BAD_CREDENTIALS_SUPPRESSED_EVENT][1:]
        assert closed == [{"state": "window_closed", "accounts": "unknown", "suppressed": 20, "budget": mw.BAD_CREDENTIALS_AUDIT_BUDGET}]

    @pytest.mark.asyncio
    async def test_a_store_returning_a_plain_bool_is_reported_as_invalid(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = False
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert emit.call_args.kwargs["detail"]["reason"] == "invalid"

    @pytest.mark.asyncio
    async def test_the_audited_client_is_the_trusted_proxy_aware_address(self, middleware):
        from mlflow_oidc_auth.middleware.proxy_headers_middleware import FORWARDED_CLIENT_SCOPE_KEY

        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        request = MagicMock()
        request.headers = {"authorization": _basic("a@example.com", "x")}
        request.scope = {"client": ("10.0.0.1", 1234), FORWARDED_CLIENT_SCOPE_KEY: "198.51.100.7"}
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            await middleware._authenticate_user(request)
        assert emit.call_args.kwargs["detail"]["client"] == "198.51.100.7"

    @pytest.mark.asyncio
    async def test_suppressed_repeats_are_counted_on_the_next_event_for_that_key(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for _ in range(5):  # one event, four suppressed repeats
                await middleware._authenticate_basic_auth(_basic("victim@example.com", "x"))
            mw._bad_credentials_state["known"]["seen"][("victim@example.com", "hash_mismatch")][0] -= mw.DENIAL_AUDIT_WINDOW_SECONDS + 1
            await middleware._authenticate_basic_auth(_basic("victim@example.com", "x"))
        details = [c.kwargs["detail"] for c in emit.call_args_list]
        assert "repeats" not in details[0]
        assert details[1]["repeats"] == 4

    @pytest.mark.asyncio
    async def test_a_secret_typed_as_the_username_is_never_recorded_in_clear(self, middleware, caplog):
        secrets = [
            "mlf_deadbeef_ThisIsTheWholeSecretValue0123456789",
            "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl",
            "AbCdEfGhIjKlMnOpQrStUvWx",  # a 24-character legacy token
            "hunter2",  # a short password
            "p@ssw0rd!",  # a secret containing '@'
            "a" * 300 + "@example.com",
        ]
        store = MagicMock()
        store.check_user_token.side_effect = lambda username, password: TokenCheck.UNKNOWN if username == "alice@example.com" else TokenCheck.UNKNOWN_USER
        with caplog.at_level(logging.DEBUG, logger="uvicorn"), patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for secret in secrets:
                await middleware._authenticate_basic_auth(_basic(secret, "x"))
            await middleware._authenticate_basic_auth(_basic("alice@example.com", "x"))
        recorded = (repr(emit.call_args_list) + caplog.text).lower()
        for secret in secrets:
            assert secret.lower() not in recorded
        assert "hunter" not in recorded and "p@ss" not in recorded and "abcd" not in recorded, "no leading characters either"
        assert "alice@example.com" in recorded, "a real account is recorded as typed"
        assert recorded.count("redacted(len=") >= len(secrets)

    @pytest.mark.asyncio
    async def test_an_audit_failure_does_not_change_the_answer(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event", side_effect=RuntimeError("audit sink down")):
            result = await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert result == (False, None, "Invalid basic auth credentials")

    def test_the_first_failure_starts_a_window_even_when_the_monotonic_clock_is_low(self):
        with patch.object(mw.time, "monotonic", return_value=5.0):
            emit, notices, _ = mw._should_audit_bad_credentials("a@example.com", "hash_mismatch")
            assert emit and not notices
            assert mw._bad_credentials_state["unknown"]["start"] == 5.0
            # ...and the budget then applies inside it, instead of a window that "never opened".
            for i in range(mw.BAD_CREDENTIALS_AUDIT_BUDGET - 1):
                mw._should_audit_bad_credentials(f"u{i}@example.com", "unknown_user")
            emit, notices, _ = mw._should_audit_bad_credentials("late@example.com", "unknown_user")
            assert not emit and notices[0]["state"] == "budget_exceeded"

    def test_the_sync_check_falls_back_to_authenticate_user_without_check_user_token(self):
        store = MagicMock(spec=["authenticate_user"])
        store.authenticate_user.return_value = False
        with patch.object(mw, "store", store):
            assert mw._authenticate_basic_auth_sync("a@example.com", "x") is False
        store.authenticate_user.return_value = True
        with patch.object(mw, "store", store):
            assert mw._authenticate_basic_auth_sync("a@example.com", "x") is True


class TestSaturationAnswersRetryable503:
    @pytest.mark.asyncio
    async def test_the_bearer_path_reports_unavailable_not_invalid(self, middleware):
        async def saturated(token, validator=None):
            raise auth_module.BearerAuthSaturated("full")

        with patch.object(mw, "validate_token_async", saturated):
            result = await middleware._authenticate_bearer_token("Bearer tok")
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)

    def test_the_response_is_503_with_retry_after_and_an_mlflow_error_body(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/api/2.0/mlflow/experiments/search")
        async def search():
            return {}

        async def saturated(token, validator=None):
            raise auth_module.BearerAuthSaturated("full")

        with patch.object(mw, "validate_token_async", saturated):
            response = TestClient(app).get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"})
        assert response.status_code == 503
        assert response.headers["Retry-After"] == str(mw._UNAVAILABLE_RETRY_AFTER_SECONDS)
        assert response.json()["error_code"] == "TEMPORARILY_UNAVAILABLE"


class TestNotJudgedAnswersRetryable503:
    @pytest.mark.asyncio
    async def test_a_failed_key_fetch_reports_unavailable_not_invalid(self, middleware):
        async def failing(token, validator=None):
            raise auth_module.JwksUnavailable("idp down")

        with patch.object(mw, "validate_token_async", failing):
            assert await middleware._authenticate_bearer_token("Bearer tok") == (False, None, mw._UNAVAILABLE_MESSAGE)

    @pytest.mark.asyncio
    async def test_a_bad_token_is_still_invalid(self, middleware):
        async def invalid(token, validator=None):
            raise ValueError("bad")

        with patch.object(mw, "validate_token_async", invalid):
            assert await middleware._authenticate_bearer_token("Bearer tok") == (False, None, "Invalid token")


class TestSeparateBudgetsForRealAndMadeUpAccounts:
    @pytest.mark.asyncio
    async def test_a_flood_of_made_up_names_cannot_use_up_the_budget_for_real_accounts(self, middleware):
        store = MagicMock()
        store.check_user_token.side_effect = lambda username, password: TokenCheck.MISMATCH if username == "alice@example.com" else TokenCheck.UNKNOWN_USER
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for i in range(mw.BAD_CREDENTIALS_AUDIT_BUDGET * 3):
                await middleware._authenticate_basic_auth(_basic(f"made-up-{i}", "x"))
            await middleware._authenticate_basic_auth(_basic("alice@example.com", "x"))
        details = [c.kwargs.get("detail", {}) for c in emit.call_args_list]
        assert {"reason": "hash_mismatch", "method": "basic", "claimed_username": "alice@example.com"}.items() <= details[-1].items()
        assert sum(1 for d in details if d.get("state") == "budget_exceeded" and d["accounts"] == "unknown") == 1

    @pytest.mark.asyncio
    async def test_failing_once_on_thirty_accounts_does_not_silence_the_next_account(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        accounts = [f"account{i}@example.com" for i in range(mw.BAD_CREDENTIALS_AUDIT_BUDGET + 1)]
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            for account in accounts:
                await middleware._authenticate_basic_auth(_basic(account, "x"))
        recorded = [c.kwargs["detail"]["claimed_username"] for c in emit.call_args_list]
        assert recorded == accounts, "every real account's first failure is recorded"


class TestBasicAuthVerificationIsBoundedAndNeverStarvedByDummies:
    @pytest.mark.asyncio
    async def test_a_full_queue_answers_503_not_401(self, middleware):
        from mlflow_oidc_auth import basic_auth_pool

        with patch.object(basic_auth_pool, "_pending", 1 + basic_auth_pool.config.BASIC_AUTH_MAX_QUEUED):
            result = await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)

    def test_the_503_response_reaches_the_client_with_retry_after(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from mlflow_oidc_auth import basic_auth_pool

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/api/2.0/mlflow/experiments/search")
        async def search():
            return {}

        with patch.object(basic_auth_pool, "_pending", 1 + basic_auth_pool.config.BASIC_AUTH_MAX_QUEUED):
            response = TestClient(app).get("/api/2.0/mlflow/experiments/search", auth=("a@example.com", "x"))
        assert response.status_code == 503 and response.headers["Retry-After"] and response.json()["error_code"] == "TEMPORARILY_UNAVAILABLE"

    def test_the_counter_is_released_after_each_verification(self):
        from mlflow_oidc_auth import basic_auth_pool

        async def run():
            await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.OK, "a", "b")

        before = basic_auth_pool._pending
        asyncio.run(run())
        assert basic_auth_pool._pending == before

    @pytest.mark.asyncio
    async def test_a_failure_is_padded_with_asyncio_sleep_only_while_legacy_secrets_exist(self):
        from mlflow_oidc_auth import basic_auth_pool

        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        with patch.object(basic_auth_pool.asyncio, "sleep", fake_sleep):
            with patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.0):
                assert await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.UNKNOWN_USER, "a", "b") is TokenCheck.UNKNOWN_USER
            assert sleeps == [], "nothing is padded when the flag is false"
            with patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.5):
                assert await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.OK, "a", "b") is TokenCheck.OK
                assert sleeps == [], "a success is never padded"
                await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.MISMATCH, "a", "b")
        assert len(sleeps) == 1 and 0.4 < sleeps[0] <= 0.5, "the remaining time to the measured legacy cost"

    @pytest.mark.asyncio
    async def test_a_failure_already_as_slow_as_a_legacy_verify_is_not_padded(self):
        from mlflow_oidc_auth import basic_auth_pool

        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        def slow(u, p):
            time.sleep(0.05)
            return TokenCheck.MISMATCH

        with patch.object(basic_auth_pool.asyncio, "sleep", fake_sleep), patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.01):
            await basic_auth_pool.verify_basic_credential(slow, "a", "b")
        assert sleeps == []

    @pytest.mark.asyncio
    async def test_the_padding_holds_no_thread_so_a_valid_verification_is_not_delayed(self):
        from mlflow_oidc_auth import basic_auth_pool

        with patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=1.5):
            failures = [asyncio.create_task(basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.UNKNOWN_USER, f"u{i}", "x")) for i in range(20)]
            await asyncio.sleep(0.1)  # every failure has been verified and is now sleeping on the loop
            started = time.perf_counter()
            assert await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.OK, "a", "b") is TokenCheck.OK
            assert time.perf_counter() - started < 0.5, "the single verification thread is free while failures are padded"
            for t in failures:
                t.cancel()
            await asyncio.gather(*failures, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_queue_delay_does_not_eat_the_padding(self):
        from mlflow_oidc_auth import basic_auth_pool

        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        release = threading.Event()
        blocker = asyncio.get_running_loop().run_in_executor(basic_auth_pool._BASIC_AUTH_EXECUTOR, release.wait, 10)
        with patch.object(basic_auth_pool.asyncio, "sleep", fake_sleep), patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.5):
            waiting = asyncio.ensure_future(basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.MISMATCH, "a", "b"))
            await asyncio.get_running_loop().run_in_executor(None, time.sleep, 0.3)  # it sits in the queue for 0.3s
            release.set()
            await blocker
            await waiting
        assert len(sleeps) == 1 and sleeps[0] > 0.4, f"the 0.3s queue wait must not be subtracted: {sleeps}"

    @pytest.mark.asyncio
    async def test_the_cap_is_a_setting_and_zero_never_sheds(self):
        from mlflow_oidc_auth import basic_auth_pool

        assert basic_auth_pool.config.BASIC_AUTH_MAX_QUEUED == 512
        with patch.object(basic_auth_pool.config, "BASIC_AUTH_MAX_QUEUED", 2), patch.object(basic_auth_pool, "_pending", 3):
            with pytest.raises(basic_auth_pool.BasicAuthSaturated):
                await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.OK, "a", "b")
        with patch.object(basic_auth_pool.config, "BASIC_AUTH_MAX_QUEUED", 0), patch.object(basic_auth_pool, "_pending", 10**6):
            assert await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.OK, "a", "b") is TokenCheck.OK
            basic_auth_pool._pending = 10**6  # the patched value is restored on exit; keep the counter honest


class TestWindowClosedNoticeText:
    def test_the_log_line_follows_the_notice_state(self, caplog):
        import logging

        middleware = AuthMiddleware(app=lambda *a: None)
        notice = {"state": "window_closed", "accounts": "unknown", "suppressed": 7, "budget": 30}
        with patch.object(mw, "_should_audit_bad_credentials", return_value=(False, [notice], 0)), caplog.at_level(logging.WARNING):
            middleware._record_bad_credentials("x", TokenCheck.UNKNOWN_USER, None)
        assert "dropped 7 events in the previous window" in caplog.text
        assert "exceeded the audit budget" not in caplog.text


class TestRefusalLogsAreRateLimited:
    def test_first_per_window_is_a_warning_the_rest_debug_with_a_suppressed_count(self, caplog):
        mw._refusal_log.clear()
        with caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            for _ in range(5):
                mw._log_refusal("basic", "queue full")
        levels = [r.levelno for r in caplog.records if "queue full" in r.getMessage()]
        assert levels == [logging.WARNING] + [logging.DEBUG] * 4
        mw._refusal_log["basic"]["start"] -= mw.DENIAL_AUDIT_WINDOW_SECONDS + 1
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            mw._log_refusal("basic", "queue full")
        assert caplog.records[-1].levelno == logging.WARNING and "4 similar refusals" in caplog.records[-1].getMessage()

    def test_kinds_have_their_own_windows(self, caplog):
        mw._refusal_log.clear()
        with caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            mw._log_refusal("basic", "a")
            mw._log_refusal("bearer", "b")
        assert [r.levelno for r in caplog.records if r.getMessage() in ("a", "b")] == [logging.WARNING, logging.WARNING]


class TestUnknownAccountRecordCarriesNoHash:
    @pytest.mark.parametrize("name,bucket", [("x" * 5, "<16"), ("x" * 20, "16-63"), ("x" * 80, "64+")])
    def test_only_a_length_bucket(self, name, bucket):
        recorded = mw._claimed_for_record(name, False)
        assert recorded == f"redacted(len={bucket})"
        assert "sha256" not in recorded and name not in recorded


def test_a_negative_queue_cap_is_rejected_at_start_up():
    from mlflow_oidc_auth.config import AppConfig

    with patch.dict("os.environ", {"BASIC_AUTH_MAX_QUEUED": "-1"}):
        with pytest.raises(ValueError, match="BASIC_AUTH_MAX_QUEUED"):
            AppConfig()
    with patch.dict("os.environ", {"BASIC_AUTH_MAX_QUEUED": "0"}):
        assert AppConfig().BASIC_AUTH_MAX_QUEUED == 0


class TestStoreErrorIsUnavailableNotACredentialFailure:
    @pytest.mark.asyncio
    async def test_an_operational_error_is_503_and_audited_as_unavailable(self, middleware):
        from sqlalchemy.exc import OperationalError

        mw._refusal_log.clear()
        mw._denial_audit_seen.clear()
        store = MagicMock()
        store.check_user_token.side_effect = OperationalError("select", {}, Exception("db down"))
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            result = await middleware._authenticate_basic_auth(_basic("a@example.com", "x"), "203.0.113.9")
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)
        assert emit.call_args.args[0] == "auth.unavailable_basic_store"
        assert emit.call_args.kwargs["detail"]["error_type"] == "OperationalError"
        assert "x" not in repr(emit.call_args.kwargs["detail"]).replace("OperationalError", "")

    @pytest.mark.asyncio
    async def test_real_credential_failures_and_malformed_headers_stay_401(self, middleware):
        store = MagicMock()
        store.check_user_token.return_value = TokenCheck.MISMATCH
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event"):
            assert await middleware._authenticate_basic_auth(_basic("a@example.com", "x")) == (False, None, "Invalid basic auth credentials")
        assert await middleware._authenticate_basic_auth("Basic !!!not-base64") == (False, None, "Invalid basic auth format")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", [ValueError("malformed stored hash"), None])
    async def test_a_data_error_or_a_bad_stored_hash_stays_a_401(self, middleware, error):
        from sqlalchemy.exc import DataError

        store = MagicMock()
        store.check_user_token.side_effect = error or DataError("select", {}, Exception("NUL byte"))
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event") as emit:
            result = await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert result == (False, None, "Invalid basic auth format")
        emit.assert_not_called()

    def test_only_infrastructure_errors_count_as_unavailable(self):
        from sqlalchemy.exc import DataError, InterfaceError, OperationalError
        from sqlalchemy.exc import TimeoutError as PoolTimeout

        for e in (OperationalError("s", {}, Exception()), InterfaceError("s", {}, Exception()), PoolTimeout("pool"), TimeoutError()):
            assert mw._is_store_unavailable(e), e
        for e in (DataError("s", {}, Exception()), ValueError("x"), RuntimeError("x")):
            assert not mw._is_store_unavailable(e), e
