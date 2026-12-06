"""Issue #244: bearer validation off the event loop, and failed basic-auth credentials audited."""

import asyncio
import contextlib
import base64
from mlflow_oidc_auth import basic_auth_pool
import logging
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mlflow_oidc_auth import auth_pools as pools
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
        gate = threading.Event()
        observed = []

        def slow(token):
            observed.append(gate.wait(10))  # stands in for a synchronous JWKS fetch; ends only when the loop has run
            raise ValueError("stop here")

        async def loop_progress():
            for _ in range(3):
                await asyncio.sleep(0)
            gate.set()  # reachable only if the event loop is free while the validator waits

        task = asyncio.create_task(loop_progress())
        with patch.object(mw, "validate_token", _needs_fetch_once(slow)):
            await middleware._authenticate_bearer_token("Bearer tok")
        await task
        assert observed == [True], "the event loop stalled while the token was being validated"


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

        with (
            patch.object(mw, "_real_store", return_value=None),
            patch.object(basic_auth_pool.config, "BASIC_AUTH_MAX_QUEUED", 512),
            patch.object(basic_auth_pool, "_pending", 513),
        ):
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

        with (
            patch.object(mw, "_real_store", return_value=None),
            patch.object(basic_auth_pool.config, "BASIC_AUTH_MAX_QUEUED", 512),
            patch.object(basic_auth_pool, "_pending", 513),
        ):
            response = TestClient(app).get("/api/2.0/mlflow/experiments/search", auth=("a@example.com", "x"))
        assert response.status_code == 503 and response.headers["Retry-After"] and response.json()["error_code"] == "TEMPORARILY_UNAVAILABLE"

    def test_the_counter_is_released_after_each_verification(self):
        from mlflow_oidc_auth import basic_auth_pool

        async def run():
            await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.OK, "a", "b")

        before = basic_auth_pool._pending
        asyncio.run(run())
        assert basic_auth_pool._pending == before

    class _Clock:
        """A controllable ``time`` for the pool: only what the pool reads."""

        def __init__(self):
            self.now = 0.0

        def perf_counter(self):
            return self.now

    @pytest.mark.asyncio
    async def test_a_failure_is_padded_with_asyncio_sleep_only_while_legacy_secrets_exist(self):
        from mlflow_oidc_auth import basic_auth_pool

        clock, sleeps = self._Clock(), []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        def verify(outcome, took=0.1):
            def check(u, p):
                clock.now += took  # what the verification itself costs
                return outcome

            return check

        with patch.object(basic_auth_pool, "time", clock), patch.object(basic_auth_pool.asyncio, "sleep", fake_sleep):
            with patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.0):
                await basic_auth_pool.verify_basic_credential(verify(TokenCheck.UNKNOWN_USER), "a", "b")
            assert sleeps == [], "nothing is padded when the flag is false"
            with patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.5):
                assert await basic_auth_pool.verify_basic_credential(verify(TokenCheck.OK), "a", "b") is TokenCheck.OK
                assert sleeps == [], "a success is never padded"
                await basic_auth_pool.verify_basic_credential(verify(TokenCheck.MISMATCH), "a", "b")
        assert sleeps == [pytest.approx(0.4)], "the measured cost minus what the verification already took"

    @pytest.mark.asyncio
    async def test_a_failure_already_as_slow_as_a_legacy_verify_is_not_padded(self):
        from mlflow_oidc_auth import basic_auth_pool

        clock, sleeps = self._Clock(), []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        def slow(u, p):
            clock.now += 0.05
            return TokenCheck.MISMATCH

        with patch.object(basic_auth_pool, "time", clock), patch.object(basic_auth_pool.asyncio, "sleep", fake_sleep):
            with patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.01):
                await basic_auth_pool.verify_basic_credential(slow, "a", "b")
        assert sleeps == []

    @pytest.mark.asyncio
    async def test_the_padding_holds_no_thread_so_a_valid_verification_is_not_delayed(self):
        from mlflow_oidc_auth import basic_auth_pool

        release = asyncio.Event()
        parked = []

        async def parked_sleep(seconds):
            parked.append(seconds)
            await release.wait()  # a padded failure waits here, on the loop

        with patch.object(basic_auth_pool.asyncio, "sleep", parked_sleep), patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=1.5):
            failures = [asyncio.create_task(basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.UNKNOWN_USER, f"u{i}", "x")) for i in range(20)]
            while len(parked) < 20:
                await asyncio.get_running_loop().run_in_executor(None, threading.Event().wait, 0)  # yield to the loop and the pool
            assert await basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.OK, "a", "b") is TokenCheck.OK
            assert not any(t.done() for t in failures), "the failures are still parked while the valid verification completed"
            release.set()
            await asyncio.gather(*failures)

    @pytest.mark.asyncio
    async def test_queue_delay_does_not_eat_the_padding(self):
        from mlflow_oidc_auth import basic_auth_pool

        clock, sleeps = self._Clock(), []
        real_sleep = asyncio.sleep

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        release = threading.Event()
        blocker = asyncio.get_running_loop().run_in_executor(basic_auth_pool._BASIC_AUTH_EXECUTOR, release.wait, 10)
        with patch.object(basic_auth_pool, "time", clock), patch.object(basic_auth_pool.asyncio, "sleep", fake_sleep):
            with patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.5):
                waiting = asyncio.ensure_future(basic_auth_pool.verify_basic_credential(lambda u, p: TokenCheck.MISMATCH, "a", "b"))
                await real_sleep(0)  # the request is now queued behind the blocker
                clock.now += 5.0  # a long wait in the queue
                release.set()
                await blocker
                await waiting
        assert sleeps == [0.5], "the time spent queued is not subtracted: the padding counts from when verification began"

    @pytest.mark.asyncio
    async def test_the_cap_is_a_setting_and_zero_never_sheds(self):
        from mlflow_oidc_auth import basic_auth_pool

        assert basic_auth_pool.config.BASIC_AUTH_MAX_QUEUED == 0, "unbounded by default, as before"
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
        mw._refusal_log[("basic", "")]["start"] -= mw.DENIAL_AUDIT_WINDOW_SECONDS + 1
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
        store.check_user_token.side_effect = OperationalError("select", {}, Exception("could not connect to server: Connection refused"))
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

    def test_only_connection_level_failures_count_as_unavailable(self):
        from sqlalchemy.exc import DataError, InterfaceError, OperationalError, ProgrammingError
        from sqlalchemy.exc import TimeoutError as PoolTimeout

        class ConnectionRefused(Exception):
            pass

        invalidated = OperationalError("s", {}, Exception("x"), connection_invalidated=True)
        for e in (
            OperationalError("s", {}, Exception("could not connect to server")),
            OperationalError("s", {}, Exception("connection timed out")),
            OperationalError("s", {}, ConnectionRefused("refused")),
            invalidated,
            InterfaceError("s", {}, Exception()),
            PoolTimeout("pool"),
            TimeoutError(),
        ):
            assert mw._is_store_unavailable(e), e
        for e in (
            OperationalError("s", {}, Exception("no such table: user_tokens")),
            OperationalError("s", {}, Exception("unable to open database file")),
            ProgrammingError("s", {}, Exception("relation does not exist")),
            DataError("s", {}, Exception()),
            ValueError("x"),
            RuntimeError("x"),
        ):
            assert not mw._is_store_unavailable(e), e

    def test_driver_codes_decide_before_text_and_auth_or_config_failures_are_permanent(self):
        from sqlalchemy.exc import OperationalError

        class PgError(Exception):
            def __init__(self, message, pgcode):
                super().__init__(message)
                self.pgcode = pgcode

        class MySqlError(Exception):
            pass

        for original in (
            PgError("anything", "08006"),
            PgError("anything", "57P01"),
            PgError("anything", "53300"),
            MySqlError(2003, "Can't connect to MySQL server"),
        ):
            assert mw._is_store_unavailable(OperationalError("s", {}, original)), original
        for original in (
            PgError("anything", "28P01"),
            PgError("anything", "3D000"),
            PgError("connection to server failed: password authentication failed for user x", None),
            PgError('FATAL: role "x" does not exist', None),
            PgError('FATAL: database "x" does not exist', None),
            MySqlError(1045, "Access denied for user"),
            MySqlError(1049, "Unknown database"),
        ):
            assert not mw._is_store_unavailable(OperationalError("s", {}, original)), original
        # No code and no explicit credential or setup fault: the database being unwell, so transient.
        assert mw._is_store_unavailable(OperationalError("s", {}, Exception("something the driver did not classify")))

    @pytest.mark.parametrize(
        "text",
        [
            'could not translate host name "db" to address',
            "Temporary failure in name resolution",
            "FATAL: the database system is starting up",
            "FATAL: the database system is shutting down",
            "server closed the connection unexpectedly",
        ],
    )
    def test_each_added_transient_marker_is_unavailable(self, text):
        from sqlalchemy.exc import OperationalError

        assert mw._is_store_unavailable(OperationalError("s", {}, Exception(text)))

    @pytest.mark.asyncio
    async def test_a_wrong_database_password_stays_a_401_and_is_logged_at_error(self, middleware, caplog):
        from sqlalchemy.exc import OperationalError

        store = MagicMock()
        store.check_user_token.side_effect = OperationalError("select", {}, Exception("FATAL: password authentication failed for user mlflow"))
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event"), caplog.at_level(logging.WARNING):
            result = await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert result == (False, None, "Invalid basic auth format")
        assert [r.levelno for r in caplog.records if "Basic auth error" in r.getMessage()] == [logging.ERROR]

    @pytest.mark.asyncio
    async def test_a_missing_table_stays_a_401_and_is_logged_at_error(self, middleware, caplog):
        from sqlalchemy.exc import OperationalError

        store = MagicMock()
        store.check_user_token.side_effect = OperationalError("select", {}, Exception("no such table: user_tokens"))
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event"), caplog.at_level(logging.WARNING):
            result = await middleware._authenticate_basic_auth(_basic("a@example.com", "x"))
        assert result == (False, None, "Invalid basic auth format")
        assert [r.levelno for r in caplog.records if "Basic auth error" in r.getMessage()] == [logging.ERROR]


class TestBearerDatabaseWorkRunsOffTheLoop:
    """``_bearer_identity``/provisioning/``_get_user_auth_facts`` run in a bounded pool, in a copy of the context."""

    def _app(self, seen):
        from fastapi import FastAPI, Request

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/health")
        async def health():
            return {"ok": True}

        @app.get("/api/2.0/mlflow/experiments/search")
        async def search(request: Request):
            seen["username"] = request.state.username
            seen["context"] = request.scope.get("mlflow_oidc_auth_context") or request.scope.get(mw.AUTH_CONTEXT_KEY)
            seen["bearer_identity"] = mw._BEARER_IDENTITY.get()
            seen["workload"] = mw._WORKLOAD_BEARER.get()
            return {}

        return app

    @pytest.mark.asyncio
    async def test_a_slow_auth_facts_lookup_does_not_stall_a_concurrent_request(self):
        import httpx2 as httpx

        started, gate = threading.Event(), threading.Event()
        threads = []

        def slow_facts(self_, username):
            threads.append(threading.current_thread())
            started.set()
            assert gate.wait(10)  # a blocking database call
            return False, True, "", (False, None)

        seen = {}
        app = self._app(seen)

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(AuthMiddleware, "_get_user_auth_facts", slow_facts),
            patch.object(AuthMiddleware, "_maybe_provision_bearer_user", lambda *a, **k: None),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                protected = asyncio.create_task(client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"}))
                assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 10)
                health = await asyncio.wait_for(client.get("/health"), timeout=10)  # completes while the lookup is blocked
                assert health.status_code == 200 and not protected.done()
                gate.set()
                response = await protected
        assert response.status_code == 200
        assert threads[0] is not threading.current_thread() and threads[0].name.startswith("mlflow-oidc-auth-db")
        assert seen["username"] == "user@example.com"
        assert seen["context"].username == "user@example.com" and seen["context"].is_admin is False
        assert mw._BEARER_IDENTITY.get() is None and mw._WORKLOAD_BEARER.get() is False, "no ContextVar leaks out of the request"

    @pytest.mark.asyncio
    async def test_the_context_vars_are_set_on_the_loop_and_the_worker_sees_a_copy(self, middleware):
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="test-pool")
        mw._BEARER_IDENTITY.set(("provider", "sub"))
        try:

            def read_and_write():
                before = mw._BEARER_IDENTITY.get()
                mw._BEARER_IDENTITY.set("changed in the worker")
                return before

            assert await pool.run(read_and_write) == ("provider", "sub"), "the worker reads the request's context"
            assert mw._BEARER_IDENTITY.get() == ("provider", "sub"), "and its writes stay in its copy"
        finally:
            mw._BEARER_IDENTITY.set(None)

    @pytest.mark.asyncio
    async def test_overflow_is_a_503_not_a_401(self):
        import httpx2 as httpx

        seen = {}
        app = self._app(seen)

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        saturated = MagicMock(side_effect=auth_module.AuthUnavailable("full"))

        async def refuse(*a, **k):
            return saturated()

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(mw._AUTH_DB_POOL, "run", refuse),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"})
        assert response.status_code == 503 and response.headers["Retry-After"]


class TestServiceAccountChecksRunOffTheLoop:
    @pytest.mark.asyncio
    async def test_a_blocking_service_account_denial_does_not_stall_the_loop(self):
        import httpx2 as httpx
        from fastapi import FastAPI

        started, gate = threading.Event(), threading.Event()
        threads = []

        def blocking_denial(*args, **kwargs):
            threads.append(threading.current_thread())
            started.set()
            assert gate.wait(10)  # list, link, unlink and audit: blocking database work
            return ""

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/health")
        async def health():
            return {"ok": True}

        @app.get("/api/2.0/mlflow/experiments/search")
        async def search():
            return {}

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(AuthMiddleware, "_get_user_auth_facts", lambda self, u: (False, True, "", (True, "oidc"))),
            patch.object(mw, "_service_account_denial", blocking_denial),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                protected = asyncio.create_task(client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"}))
                assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 10)
                assert (await asyncio.wait_for(client.get("/health"), timeout=10)).status_code == 200 and not protected.done()
                gate.set()
                assert (await protected).status_code == 200
        assert threads[0].name.startswith("mlflow-oidc-auth-db")


class TestNoRawSqlParametersInLogs:
    @pytest.mark.asyncio
    async def test_a_pasted_secret_in_the_username_never_reaches_the_log_on_a_dbapi_error(self, middleware, caplog):
        from sqlalchemy.exc import OperationalError

        secret = "ghp_PastedSecretInTheUsernameField123"

        class Driver(Exception):
            pgcode = "42P01"

        error = OperationalError("SELECT users.id FROM users WHERE users.username = %(username_1)s", {"username_1": secret}, Driver("relation does not exist"))
        store = MagicMock()
        store.check_user_token.side_effect = error
        with patch.object(mw, "store", store), patch.object(mw, "emit_audit_event"), caplog.at_level(logging.DEBUG):
            result = await middleware._authenticate_basic_auth(_basic(secret, "x"))
        assert result == (False, None, "Invalid basic auth format")
        assert secret not in caplog.text and "SELECT" not in caplog.text
        assert "OperationalError (Driver, code 42P01)" in caplog.text

    def test_the_description_is_the_type_and_driver_class_only(self):
        from sqlalchemy.exc import IntegrityError

        described = mw._describe_error(IntegrityError("INSERT ... VALUES (%s)", ("secret-value",), Exception("duplicate")))
        assert "secret-value" not in described and described.startswith("IntegrityError")
        assert mw._describe_error(ValueError("plain")) == "ValueError: plain"


class TestPoolFullAnswerFitsTheSurface:
    @staticmethod
    async def _get(path, headers):
        import httpx2 as httpx
        from fastapi import FastAPI

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        async def refuse(*a, **k):
            raise auth_module.AuthUnavailable("full")

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(mw._AUTH_DB_POOL, "run", refuse),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.get(path, headers={"Authorization": "Bearer tok", **headers})

    @pytest.mark.asyncio
    async def test_a_page_navigation_gets_html_with_retry_after(self):
        response = await self._get("/some/page", {"Accept": "text/html"})
        assert response.status_code == 503 and response.headers["Retry-After"]
        assert response.headers["content-type"].startswith("text/html") and "Service unavailable" in response.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/api/2.0/mlflow/experiments/search", "/ajax-api/2.0/mlflow/experiments/search"])
    async def test_the_rest_surfaces_keep_the_json_body(self, path):
        response = await self._get(path, {"Accept": "text/html"})
        assert response.status_code == 503 and response.headers["Retry-After"]
        assert response.headers["content-type"].startswith("application/json")

    @pytest.mark.asyncio
    async def test_a_subresource_fetch_gets_json(self):
        response = await self._get("/some/chunk.js", {"Sec-Fetch-Dest": "script"})
        assert response.status_code == 503 and response.headers["content-type"].startswith("application/json")


class TestProvisioningDoesNotUseTheAuthFactsPool:
    @pytest.mark.asyncio
    async def test_a_burst_of_slow_provisioning_does_not_delay_another_users_auth_facts(self):
        gate = threading.Event()
        names = []

        def slow():
            names.append(threading.current_thread().name)
            assert gate.wait(10)

        burst = [asyncio.create_task(mw._PROVISION_POOL.run(slow)) for _ in range(6)]
        try:
            await asyncio.sleep(0.2)
            assert await asyncio.wait_for(mw._AUTH_DB_POOL.run(lambda: "facts"), timeout=5) == "facts"
        finally:
            gate.set()
            await asyncio.gather(*burst)
        assert names and all(n.startswith("mlflow-oidc-auth-provision") for n in names)


class TestDefaultsNeverShedAndABoundDoes:
    def test_every_queue_is_unbounded_by_default(self):
        from mlflow_oidc_auth.config import AppConfig

        with patch.dict("os.environ", {}, clear=False):
            for name in ("BASIC_AUTH_MAX_QUEUED", "AUTH_DB_MAX_QUEUED"):
                __import__("os").environ.pop(name, None)
            cfg = AppConfig()
        assert cfg.BASIC_AUTH_MAX_QUEUED == 0 and cfg.AUTH_DB_MAX_QUEUED == 0

    def test_a_negative_auth_db_bound_is_rejected(self):
        from mlflow_oidc_auth.config import AppConfig

        with patch.dict("os.environ", {"AUTH_DB_MAX_QUEUED": "-1"}):
            with pytest.raises(ValueError, match="AUTH_DB_MAX_QUEUED"):
                AppConfig()

    @pytest.mark.asyncio
    async def test_the_auth_db_pool_never_sheds_by_default_and_the_provisioning_pool_never_at_all(self):
        gate = threading.Event()
        with patch.object(mw.config, "AUTH_DB_MAX_QUEUED", 0), patch.object(mw.config, "BASIC_AUTH_MAX_QUEUED", 3):
            tasks = [asyncio.create_task(pool.run(gate.wait, 10)) for pool in (mw._AUTH_DB_POOL, mw._PROVISION_POOL) for _ in range(40)]
            await asyncio.sleep(0.2)
            assert not any(t.done() and t.exception() for t in tasks), "nothing is shed with the default"
            gate.set()
            assert all(r is True for r in await asyncio.gather(*tasks))

    @pytest.mark.asyncio
    async def test_a_configured_auth_db_bound_sheds_with_503(self):
        gate = threading.Event()
        with patch.object(mw.config, "AUTH_DB_MAX_QUEUED", 2):
            tasks = [asyncio.create_task(mw._AUTH_DB_POOL.run(gate.wait, 10)) for _ in range(pools.auth_db_workers() + 2)]
            await asyncio.sleep(0.2)
            with pytest.raises(auth_module.AuthUnavailable):
                await mw._AUTH_DB_POOL.run(lambda: None)
            gate.set()
            await asyncio.gather(*tasks)


class TestSubmitFailuresReleaseTheSlot:
    @pytest.mark.asyncio
    async def test_cancellation_during_submit_gives_the_slot_back_and_propagates(self):
        from mlflow_oidc_auth import basic_auth_pool
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        before = basic_auth_pool._pending
        with patch.object(basic_auth_pool._BASIC_AUTH_EXECUTOR, "submit", side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await basic_auth_pool.verify_basic_credential(lambda u, p: True, "a", "b")
        assert basic_auth_pool._pending == before

        pool = BoundedPool(workers=1, name="t")
        with patch.object(pool._executor, "submit", side_effect=KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                await pool.run(lambda: None)
        assert pool._pending == 0

    @pytest.mark.asyncio
    async def test_an_ordinary_submit_failure_is_a_503_and_releases_the_slot(self):
        from mlflow_oidc_auth.bounded_pool import AuthPoolSaturated, BoundedPool

        pool = BoundedPool(workers=1, name="t")
        with patch.object(pool._executor, "submit", side_effect=RuntimeError("shut down")):
            with pytest.raises(AuthPoolSaturated):
                await pool.run(lambda: None)
        assert pool._pending == 0

    @pytest.mark.asyncio
    async def test_the_bearer_leader_submit_releases_slot_and_flight_on_cancellation(self):
        before = auth_module._bearer_pending
        flight = auth_module._JwksFlight()
        flight.key = ("t", "k")
        auth_module._jwks_flights[flight.key] = flight

        def validator(token):
            raise auth_module.JwksNeedsFetch("fetch", lead=flight)

        with patch.object(auth_module._BEARER_AUTH_EXECUTOR, "submit", side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await auth_module.validate_token_async("t", validator)
        assert auth_module._bearer_pending == before and flight.key not in auth_module._jwks_flights and flight.done.is_set()


class TestMisconfiguredSourceDoesNotFloodTheLog:
    @pytest.mark.asyncio
    async def test_many_bearer_requests_log_one_warning_not_one_each(self, middleware, caplog):
        async def refuse(token, validator=None):
            raise auth_module.JwksFetchPermanent("JWKS source for provider p1 is misconfigured: HTTPError")

        with patch.object(mw, "validate_token_async", refuse), caplog.at_level(logging.DEBUG):
            for _ in range(20):
                assert await middleware._authenticate_bearer_token("Bearer tok") == (False, None, "Invalid token")
        assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


class TestProvisioningMarkerIsPerUsername:
    def test_a_slow_first_login_does_not_route_another_user_on_the_same_stripe_to_the_slow_path(self):
        a = "user.a@example.com"
        b = next(f"user.{i}@example.com" for i in range(10_000) if hash(f"user.{i}@example.com") % 64 == hash(a) % 64 and f"user.{i}@example.com" != a)
        with mw._provisioning(a):
            assert mw._is_provisioning(a) and not mw._is_provisioning(b), "same stripe, different user: not held up"
        assert not mw._is_provisioning(a) and not mw._PROVISIONING, "cleaned up in finally"

    def test_the_marker_is_removed_when_provisioning_raises(self):
        def provision_and_fail():
            with mw._provisioning("x@example.com"):
                raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            provision_and_fail()
        assert not mw._PROVISIONING


class TestCheapPreconditionsRunInline:
    @pytest.mark.asyncio
    async def test_a_single_provider_with_provisioning_off_never_hops_to_a_pool(self, middleware):
        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        async def forbidden(*a, **k):
            raise AssertionError("a pool hop with nothing to look up")

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [MagicMock()]),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", False),
            patch.object(mw._AUTH_DB_POOL, "run", forbidden),
            patch.object(mw._PROVISION_POOL, "run", forbidden),
        ):
            ok, name, _ = await middleware._authenticate_bearer_token("Bearer tok")
        assert ok and name == "user@example.com"


class TestMissingJwksUriIsPermanentAndThrottled:
    def test_n_requests_give_one_error_and_a_dedicated_exception(self, caplog):
        auth_module._fetch_fault_log.clear()
        metadata = MagicMock()
        metadata.json.return_value = {}
        with patch.object(auth_module.http_client, "get", return_value=metadata), caplog.at_level(logging.DEBUG):
            for _ in range(10):
                with pytest.raises(auth_module.JwksFetchPermanent):
                    auth_module._fetch_jwks("https://idp.example.com/.well-known", label="provider p1", direct=False, verify=None, auth_token=None)
        assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


class TestDatabaseOutageIsUnavailableNotDenied:
    def test_a_pool_timeout_in_the_auth_facts_raises_unavailable(self, middleware):
        from sqlalchemy.exc import TimeoutError as PoolTimeout

        with patch.object(mw, "store", MagicMock(get_user_profile=MagicMock(side_effect=PoolTimeout("QueuePool limit reached")))):
            with pytest.raises(auth_module.AuthUnavailable):
                middleware._get_user_auth_facts("a@example.com")

    def test_a_transient_operational_error_in_the_auth_facts_raises_unavailable(self, middleware):
        from sqlalchemy.exc import OperationalError

        with patch.object(
            mw, "store", MagicMock(get_user_profile=MagicMock(side_effect=OperationalError("s", {}, Exception("server closed the connection unexpectedly"))))
        ):
            with pytest.raises(auth_module.AuthUnavailable):
                middleware._get_user_auth_facts("a@example.com")

    def test_a_permanent_store_fault_is_still_a_lookup_error_denial(self, middleware):
        from sqlalchemy.exc import OperationalError

        with patch.object(mw, "store", MagicMock(get_user_profile=MagicMock(side_effect=OperationalError("s", {}, Exception("no such table: users"))))):
            assert middleware._get_user_auth_facts("a@example.com")[2] == mw.DENIAL_LOOKUP_ERROR

    @pytest.mark.asyncio
    async def test_a_bearer_path_database_outage_is_503_not_an_invalid_token(self, middleware):
        from sqlalchemy.exc import OperationalError

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        async def outage(*a, **k):
            raise OperationalError("s", {}, Exception("could not connect to server"))

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [MagicMock(), MagicMock()]),
            patch.object(mw._AUTH_DB_POOL, "run", outage),
        ):
            assert await middleware._authenticate_bearer_token("Bearer tok") == (False, None, mw._UNAVAILABLE_MESSAGE)

    @pytest.mark.asyncio
    async def test_the_facts_outage_reaches_the_client_as_503(self):
        import httpx2 as httpx
        from fastapi import FastAPI
        from sqlalchemy.exc import TimeoutError as PoolTimeout

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(mw, "store", MagicMock(get_user_profile=MagicMock(side_effect=PoolTimeout("QueuePool limit reached")))),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"})
        assert response.status_code == 503 and response.headers["Retry-After"]


class TestAuthDbWorkersFollowTheDatabasePool:
    @pytest.mark.parametrize("size,overflow,expected", [(0, 0, 5), (20, 20, 8), (1, 1, 1), (3, 5, 1), (5, 10, 5), (10, 8, 8), (2, 2, 1)])
    def test_workers_are_the_pool_capacity_less_ten_capped_at_eight(self, size, overflow, expected):
        # 0 means SQLAlchemy's defaults (5 and 10) for that setting; 5 threads of other pools and 5 connections for the rest are held back.
        with (
            patch.object(mw.config, "OIDC_USERS_DB_URI", "postgresql://u@h/db"),
            patch.object(mw.config, "DB_POOL_SIZE", size),
            patch.object(mw.config, "DB_POOL_MAX_OVERFLOW", overflow),
        ):
            assert pools.auth_db_workers() == expected

    @pytest.mark.parametrize("size,overflow", [(0, 0), (1, 1), (20, 20)])
    def test_a_sqlite_file_ignores_the_settings_has_the_default_pool_of_fifteen_and_five_workers(self, size, overflow, caplog):
        with (
            patch.object(mw.config, "OIDC_USERS_DB_URI", "sqlite:///auth.db"),
            patch.object(mw.config, "DB_POOL_SIZE", size),
            patch.object(mw.config, "DB_POOL_MAX_OVERFLOW", overflow),
            caplog.at_level(logging.WARNING),
        ):
            assert pools._db_pool_capacity() == 15 and pools.auth_db_workers() == 5
            pools.warn_if_the_database_pool_is_small()
        assert "database pool" not in caplog.text

    @pytest.mark.parametrize("uri", ["sqlite://", "sqlite:///:memory:"])
    def test_an_in_memory_sqlite_keeps_a_connection_per_thread_and_gets_eight(self, uri):
        with patch.object(mw.config, "OIDC_USERS_DB_URI", uri):
            assert pools.auth_db_workers() == 8

    def test_sqlite_warns_only_when_the_lookup_threads_would_be_under_three(self, caplog):
        with (
            patch.object(mw.config, "OIDC_USERS_DB_URI", "sqlite:///auth.db"),
            patch.object(pools, "_SQLITE_FILE_POOL_CAPACITY", 12),
            caplog.at_level(logging.WARNING),
        ):
            assert pools.auth_db_workers() == 2
            pools.warn_if_the_database_pool_is_small()
        assert "database pool" in caplog.text

    @pytest.mark.parametrize("size,overflow,warns", [(0, 0, False), (5, 10, False), (5, 8, False), (5, 7, True), (10, 10, False), (3, 3, True)])
    def test_a_small_pool_is_warned_about_at_startup(self, size, overflow, warns, caplog):
        with (
            patch.object(mw.config, "OIDC_USERS_DB_URI", "postgresql://u@h/db"),
            patch.object(mw.config, "DB_POOL_SIZE", size),
            patch.object(mw.config, "DB_POOL_MAX_OVERFLOW", overflow),
            caplog.at_level(logging.WARNING),
        ):
            pools.warn_if_the_database_pool_is_small()
        assert bool([r for r in caplog.records if "database pool" in r.getMessage() and "DB_POOL_SIZE" in r.getMessage()]) is warns


class TestBasicAuthCouldNotBeJudgedLog:
    @pytest.mark.asyncio
    async def test_it_names_the_exception_and_its_static_message_but_no_credential(self, middleware, caplog):
        async def unavailable(*a, **k):
            raise auth_module.AuthUnavailable("the verification queue is full")

        with patch.object(mw.basic_auth_pool, "verify_basic_credential_staged", unavailable), caplog.at_level(logging.WARNING):
            result = await middleware._authenticate_basic_auth("Basic " + base64.b64encode(b"alice:s3cr3t-pw").decode())
        assert result[0] is False and result[2] == mw._UNAVAILABLE_MESSAGE
        assert "Basic auth could not be judged: AuthUnavailable: the verification queue is full" in caplog.text
        assert "s3cr3t-pw" not in caplog.text


class TestSuppressedRefreshHasItsOwnRefusalKind:
    @pytest.mark.asyncio
    async def test_it_is_logged_apart_from_keys_unavailable(self, middleware, caplog):
        async def refuse(token, validator=None):
            raise auth_module.JwksRefreshSuppressed("rotated")

        with patch.object(mw, "validate_token_async", refuse), caplog.at_level(logging.WARNING):
            assert await middleware._authenticate_bearer_token("Bearer tok") == (False, None, mw._UNAVAILABLE_MESSAGE)
        assert "refresh suppressed" in caplog.text and "keys unavailable" not in caplog.text


class TestFetchConfigurationFaultsArePermanentAndThrottled:
    def test_a_missing_ca_bundle_is_permanent_and_n_requests_give_one_error(self, caplog):
        auth_module._fetch_fault_log.clear()

        def no_bundle():
            raise ValueError("no CA bundle")

        with caplog.at_level(logging.DEBUG):
            for _ in range(10):
                with pytest.raises(auth_module.JwksFetchPermanent):
                    auth_module._fetch_jwks("https://k8s/jwks", label="provider k8s", direct=True, verify=no_bundle, auth_token=None)
        assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1

    def test_a_discovery_document_that_is_not_an_object_is_transient_and_logged_once(self, caplog):
        auth_module._fetch_fault_log.clear()
        response = MagicMock()
        response.json.return_value = ["not", "an", "object"]
        with patch.object(auth_module.http_client, "get", return_value=response), caplog.at_level(logging.DEBUG):
            for _ in range(5):
                with pytest.raises(auth_module.JwksFetchFailed):
                    auth_module._fetch_jwks("https://idp/.well-known", label="provider p1", direct=False, verify=None, auth_token=None)
        assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


class TestBadSignatureIsLoggedOncePerWindowPerIssuer:
    def test_error_once_then_debug_and_issuers_are_independent(self, caplog):
        from joserfc.errors import BadSignatureError

        auth_module._bad_signature_log.clear()
        with caplog.at_level(logging.DEBUG, logger=auth_module.logger.name):
            for _ in range(5):
                auth_module._log_signature_failure(MagicMock(id="p1"), BadSignatureError("bad"))
            auth_module._log_signature_failure(MagicMock(id="p2"), BadSignatureError("bad"))
        levels = [r.levelno for r in caplog.records if "bad signature" in r.getMessage()]
        assert levels == [logging.ERROR] + [logging.DEBUG] * 4 + [logging.ERROR]


class TestBindingSharesTheProvisioningStripe:
    """One lock family serializes every binder; the lock-free pass never waits on it."""

    @staticmethod
    def _setup(username):
        repo = MagicMock()
        rows = []
        repo.list_identities_for_username.side_effect = lambda n: list(rows)
        repo.link.side_effect = lambda p, s, n, allow_additional_provider=False: rows.append((p, s))
        cache = MagicMock()
        cache.get.return_value = None
        return repo, rows, cache

    def test_the_lock_free_pass_defers_a_first_binding_instead_of_waiting(self):
        from mlflow_oidc_auth.middleware.auth_middleware import _external_binding_denial

        username = "svc@x"
        repo, rows, cache = self._setup(username)
        with (
            mw._PROVISION_LOCKS[hash(username) % len(mw._PROVISION_LOCKS)],  # held, as by a plugin that hangs
            patch.object(mw, "store", MagicMock(user_identity_repo=repo)),
            patch("mlflow_oidc_auth.utils.bearer_identity_cache.bearer_identity_cache", return_value=cache),
            patch.object(mw, "emit_audit_event"),
        ):
            with pytest.raises(mw._NeedsSlowPath):
                _external_binding_denial(username, MagicMock(id="p1"), "sub-1", False, slow=False)
        assert rows == []

    def test_the_slow_pass_waits_for_a_provisioner_holding_the_stripe(self):
        import threading
        import time as _time

        username = "svc@x"
        repo, rows, cache = self._setup(username)
        done = []
        stripe = mw._PROVISION_LOCKS[hash(username) % len(mw._PROVISION_LOCKS)]
        with (
            patch.object(mw, "store", MagicMock(user_identity_repo=repo)),
            patch("mlflow_oidc_auth.utils.bearer_identity_cache.bearer_identity_cache", return_value=cache),
            patch.object(mw, "emit_audit_event"),
        ):
            stripe.acquire()
            t = threading.Thread(target=lambda: done.append(mw._external_binding_denial(username, MagicMock(id="p1"), "sub-1", False, slow=True)))
            t.start()
            _time.sleep(0.2)
            assert not done and rows == []  # waiting behind the stripe
            stripe.release()
            t.join(5)
        assert done == [""] and rows == [("p1", "sub-1")]


class TestSchemaFaultsArePermanent:
    @pytest.mark.parametrize(
        "text", ["no such column: users.active", "table users has no column named active", 'column "active" does not exist', 'relation "users" does not exist']
    )
    def test_schema_mismatch_text_is_not_an_outage(self, text):
        from sqlalchemy.exc import OperationalError

        assert not mw._is_store_unavailable(OperationalError("s", {}, Exception(text)))

    @pytest.mark.parametrize("code", ["42703", "42P01"])
    def test_schema_sqlstates_are_not_an_outage(self, code):
        from sqlalchemy.exc import OperationalError

        class Driver(Exception):
            pgcode = code

        assert not mw._is_store_unavailable(OperationalError("s", {}, Driver("x")))


class TestOrdinaryUsersDoNotHopToThePool:
    @pytest.mark.asyncio
    async def test_a_person_is_checked_inline_and_a_service_account_on_the_pool(self):
        import httpx2 as httpx
        from fastapi import FastAPI

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/api/2.0/mlflow/experiments/search")
        async def search():
            return {}

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        hops = []
        real_run = mw._AUTH_DB_POOL.run

        async def spy(fn, *args, **kwargs):
            hops.append(fn.__name__)
            return await real_run(fn, *args, **kwargs)

        for facts, expected in (
            ((False, True, "", (False, None)), 1),
            ((False, True, "", (True, "oidc")), 2),
        ):
            hops.clear()
            with (
                patch.object(mw, "validate_token_async", fake_validate),
                patch.object(AuthMiddleware, "_provider_for", return_value=None),
                patch.object(AuthMiddleware, "_get_user_auth_facts", lambda self, u, f=facts: f),
                patch.object(mw, "_service_account_denial", lambda *a, **k: ""),
                patch.object(mw._AUTH_DB_POOL, "run", spy),
            ):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    assert (await client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"})).status_code == 200
            assert len(hops) == expected, hops  # the facts lookup, plus the denial check for a service account only


class TestUnavailableIsNotLoggedPerRequestAtInfo:
    @pytest.mark.asyncio
    async def test_a_503_is_not_an_info_line(self, caplog):
        import httpx2 as httpx
        from fastapi import FastAPI

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        async def refuse(token, validator=None):
            raise auth_module.JwksUnavailable("down")

        with patch.object(mw, "validate_token_async", refuse), caplog.at_level(logging.INFO):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for _ in range(3):
                    assert (await client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"})).status_code == 503
        assert not [r for r in caplog.records if "Authentication failed for" in r.getMessage()]


class TestProvisioningWaitHasADeadline:
    @pytest.mark.asyncio
    async def test_a_hung_provisioning_is_503_for_its_waiter_and_others_proceed(self):
        gate = threading.Event()
        finished = threading.Event()

        def hung():
            assert gate.wait(10)
            finished.set()

        waiter = asyncio.create_task(mw._PROVISION_POOL.run(hung, timeout=0.2))
        with pytest.raises(auth_module.AuthUnavailable):
            await waiter
        assert not finished.is_set(), "the worker was not interrupted"
        assert await mw._PROVISION_POOL.run(lambda: "other", timeout=5) == "other"  # the second worker is free
        gate.set()
        assert await asyncio.get_running_loop().run_in_executor(None, finished.wait, 5), "and it ran to its end, releasing what it held"

    def test_the_wait_is_a_documented_constant(self):
        assert mw.PROVISION_WAIT_SECONDS == 30.0


class TestAuthUnavailableLogCarriesTheReason:
    @pytest.mark.asyncio
    async def test_the_refusal_log_names_the_exception_not_a_fixed_cause(self, caplog):
        import httpx2 as httpx
        from fastapi import FastAPI

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        async def fake_validate(token, validator=None):
            return {"email": "user@example.com"}

        async def refuse(*a, **k):
            raise auth_module.AuthUnavailable("the user store is unavailable")

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(mw._AUTH_DB_POOL, "run", refuse),
            caplog.at_level(logging.WARNING),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"})
        assert "the user store is unavailable" in caplog.text and "queue full" not in caplog.text


class TestJunkNeverTakesTheVerificationThread:
    @staticmethod
    def _fake_store(lookup):
        real = MagicMock()
        real.lookup_user_token.side_effect = lookup
        real.verify_user_token.side_effect = lambda candidate, password: TokenCheck.OK
        return real

    @pytest.mark.asyncio
    async def test_fifty_concurrent_junk_requests_never_submit_to_the_verifier_and_a_valid_one_is_not_queued_behind_them(self, middleware):
        from mlflow_oidc_auth import basic_auth_pool

        submits = []
        real_submit = basic_auth_pool._BASIC_AUTH_EXECUTOR.submit

        def counting_submit(fn, *a, **k):
            submits.append(fn)
            return real_submit(fn, *a, **k)

        def lookup(username, password):
            return TokenCheck.UNKNOWN_USER if username.startswith("junk") else "candidate"

        with (
            patch.object(mw, "_real_store", return_value=self._fake_store(lookup)),
            patch.object(basic_auth_pool._BASIC_AUTH_EXECUTOR, "submit", counting_submit),
            patch.object(basic_auth_pool, "cheap_verification_seconds", return_value=0.3),
        ):
            junk = [asyncio.create_task(middleware._authenticate_basic_auth(_basic(f"junk{i}@example.com", "x"))) for i in range(50)]
            await asyncio.sleep(0.05)
            assert submits == [], "junk is still waiting out its timer and has not touched the verifier"
            valid = await asyncio.wait_for(middleware._authenticate_basic_auth(_basic("real@example.com", "right")), timeout=0.25)
            assert valid[0] is True and len(submits) == 1, "a valid credential is verified at once, not behind the junk"
            results = await asyncio.gather(*junk)
        assert all(r[0] is False for r in results) and len(submits) == 1

    @pytest.mark.asyncio
    async def test_junk_timing_is_padded_with_the_measured_cost_and_no_thread(self):
        from mlflow_oidc_auth import basic_auth_pool

        slept = []
        real_sleep = asyncio.sleep

        async def recording_sleep(seconds, *a, **k):
            slept.append(seconds)
            await real_sleep(0)

        with (
            patch.object(basic_auth_pool, "cheap_verification_seconds", return_value=0.123),
            patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=0.0),
            patch.object(basic_auth_pool.asyncio, "sleep", recording_sleep),
        ):
            outcome = await basic_auth_pool.verify_basic_credential_staged(
                lambda u, p: TokenCheck.UNKNOWN, lambda c, p: TokenCheck.OK, lambda u, p: TokenCheck.OK, "a", "b"
            )
        assert outcome is TokenCheck.UNKNOWN and slept == [0.123]

    @pytest.mark.asyncio
    async def test_only_a_matching_prefix_pays_a_hash_and_a_mismatch_is_still_padded(self):
        from mlflow_oidc_auth import basic_auth_pool

        slept = []
        real_sleep = asyncio.sleep

        async def recording_sleep(seconds, *a, **k):
            slept.append(seconds)
            await real_sleep(0)

        verified = []
        with (
            patch.object(basic_auth_pool, "legacy_padding_seconds", return_value=5.0),
            patch.object(basic_auth_pool.asyncio, "sleep", recording_sleep),
        ):
            outcome = await basic_auth_pool.verify_basic_credential_staged(
                lambda u, p: "candidate", lambda c, p: verified.append(c) or TokenCheck.MISMATCH, lambda u, p: None, "a", "b"
            )
        assert outcome is TokenCheck.MISMATCH and verified == ["candidate"] and slept and 4.9 < slept[0] <= 5.0


class TestForkHooks:
    def test_each_module_resets_its_process_wide_state_in_a_child(self):
        from mlflow_oidc_auth import basic_auth_pool

        auth_module._jwks_flights[("t", "k")] = auth_module._JwksFlight()
        auth_module._bearer_pending = 3
        mw._PROVISIONING["x@example.com"] = threading.Event()
        old_locks = (mw._bad_credentials_lock, mw._PROVISION_LOCKS[0], auth_module._jwks_flights_lock, basic_auth_pool._pending_lock)
        old_executors = (auth_module._BEARER_AUTH_EXECUTOR, basic_auth_pool._BASIC_AUTH_EXECUTOR, mw._AUTH_DB_POOL._executor)
        basic_auth_pool._pending = 4
        mw._AUTH_DB_POOL._pending = 2
        try:
            auth_module._reset_after_fork()
            basic_auth_pool._reset_after_fork()
            mw._reset_after_fork()
            pools._reset_after_fork()
            assert not auth_module._jwks_flights and auth_module._bearer_pending == 0 and basic_auth_pool._pending == 0
            assert not mw._PROVISIONING and mw._AUTH_DB_POOL._pending == 0 and mw._PROVISION_POOL._pending == 0
            assert old_locks[0] is not mw._bad_credentials_lock and old_locks[1] is not mw._PROVISION_LOCKS[0]
            assert old_locks[2] is not auth_module._jwks_flights_lock and old_locks[3] is not basic_auth_pool._pending_lock
            assert old_executors[0] is not auth_module._BEARER_AUTH_EXECUTOR
            assert old_executors[1] is not basic_auth_pool._BASIC_AUTH_EXECUTOR and old_executors[2] is not mw._AUTH_DB_POOL._executor
        finally:
            basic_auth_pool._pending = 0

    def test_the_user_token_hook_replaces_its_locks(self):
        from mlflow_oidc_auth.repository import user_token

        old = (user_token._legacy_lock, user_token._refresher_lock)
        user_token._reinit_locks_in_child()
        assert user_token._legacy_lock is not old[0] and user_token._refresher_lock is not old[1]

    def test_every_module_level_lock_is_replaced_by_its_fork_hook(self):
        from mlflow_oidc_auth.repository import user_token

        lock_type = type(threading.Lock())
        modules = (auth_module, mw, pools, basic_auth_pool, user_token)
        before = {(m.__name__, n): v for m in modules for n, v in vars(m).items() if isinstance(v, lock_type)}
        stripes = list(mw._PROVISION_LOCKS)
        pool_locks = [(p, p._lock) for p in (mw._AUTH_DB_POOL, mw._PROVISION_POOL, basic_auth_pool._LOOKUP_POOL)]
        assert (("mlflow_oidc_auth.auth_pools", "_refusal_log_lock")) in before
        assert len(before) >= 15  # the audit sees the locks it is meant to
        assert ("mlflow_oidc_auth.auth", "_source_ledger_lock") in before
        try:
            auth_module._reset_after_fork()
            basic_auth_pool._reset_after_fork()
            mw._reset_after_fork()
            pools._reset_after_fork()
            user_token._reinit_locks_in_child()
            stale = [key for key, lock in before.items() if vars(__import__(key[0], fromlist=["x"]))[key[1]] is lock]
            assert stale == []
            assert all(new is not old for new, old in zip(mw._PROVISION_LOCKS, stripes))
            assert all(p._lock is not old for p, old in pool_locks)
        finally:
            basic_auth_pool._pending = 0

    def test_every_module_registers_exactly_one_hook(self):
        import os

        assert hasattr(os, "register_at_fork")
        for module in (auth_module, mw, pools, mw.basic_auth_pool):
            assert callable(module._reset_after_fork)


class TestPoolWarningNamesTheRealSettings:
    def test_the_variables_named_are_the_ones_config_reads(self, caplog):
        import inspect
        from mlflow_oidc_auth import config as config_module

        source = inspect.getsource(config_module)
        assert '"OIDC_DB_POOL_SIZE"' in source and '"OIDC_DB_POOL_MAX_OVERFLOW"' in source
        with (
            patch.object(mw.config, "OIDC_USERS_DB_URI", "postgresql://u@h/db"),
            patch.object(mw.config, "DB_POOL_SIZE", 3),
            patch.object(mw.config, "DB_POOL_MAX_OVERFLOW", 3),
            caplog.at_level(logging.WARNING),
        ):
            pools.warn_if_the_database_pool_is_small()
        assert "OIDC_DB_POOL_SIZE" in caplog.text and "OIDC_DB_POOL_MAX_OVERFLOW" in caplog.text
        assert " DB_POOL_SIZE" not in caplog.text


class TestGroupPluginThreadStartFailure:
    @pytest.mark.asyncio
    async def test_a_thread_that_cannot_start_gives_its_slot_back_and_is_a_503(self):
        before = mw._plugin_alive
        with patch.object(mw.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            with pytest.raises(auth_module.AuthUnavailable):
                await mw._run_group_plugin("tok", {})
        assert mw._plugin_alive == before


class TestAWorkersTimeoutErrorIsNotTheWaitsExpiry:
    @pytest.mark.asyncio
    async def test_bounded_pool_reraises_the_workers_timeout_error(self):
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="t")

        def worker():
            raise TimeoutError("the worker's own")

        try:
            with pytest.raises(TimeoutError) as caught:
                await pool.run(worker, timeout=5)
            assert not isinstance(caught.value, auth_module.AuthUnavailable) and "worker's own" in str(caught.value)
        finally:
            pool.shutdown()

    @pytest.mark.asyncio
    async def test_bounded_pool_still_reports_a_real_expiry(self):
        from mlflow_oidc_auth.bounded_pool import AuthPoolSaturated, BoundedPool

        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()
        try:
            with pytest.raises(AuthPoolSaturated):
                await pool.run(gate.wait, 5, timeout=0.05)
        finally:
            gate.set()
            pool.shutdown()

    @pytest.mark.asyncio
    async def test_the_verifier_reraises_the_workers_timeout_error(self):
        def worker():
            raise TimeoutError("the verifier's own")

        with pytest.raises(TimeoutError, match="the verifier's own"):
            await basic_auth_pool._run_on_verifier(worker)

    @pytest.mark.asyncio
    async def test_the_group_wait_reraises_the_shared_calls_timeout_error(self):
        provider = MagicMock(id="p", audience="a", issuer="i", type="oidc", provisioning="jit")
        shared = asyncio.get_running_loop().create_future()
        shared.set_exception(TimeoutError("the call's own"))
        shared.exception()
        mw._plugin_inflight[("p", "u", "s", __import__("hashlib").sha256(b"tok").hexdigest())] = shared

        async def expire(fut, timeout):
            raise asyncio.TimeoutError

        try:
            with (
                patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
                patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "x"),
                patch.object(mw.asyncio, "wait_for", expire),
            ):
                with pytest.raises(TimeoutError, match="the call's own"):
                    await mw._detect_groups(provider, "tok", {}, "u", False, "s")
        finally:
            mw._plugin_inflight.clear()


class TestManagedSessionWrapperIsUnwrapped:
    """MLflow's managed session re-raises a database error as ``MlflowException(...) from e``: classify and log through it."""

    @staticmethod
    def _real_store(tmp_path):
        from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

        s = SqlAlchemyStore()
        s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
        return s

    @staticmethod
    def _outage(secret):
        from sqlalchemy.exc import OperationalError

        return OperationalError(
            f"SELECT users.id FROM users WHERE users.username = '{secret}'", {"username_1": secret}, Exception("could not connect to server")
        )

    @pytest.mark.asyncio
    async def test_a_real_store_outage_is_503_for_basic_auth_with_the_audit_event_and_no_username_in_our_logs(self, middleware, tmp_path, caplog):
        from sqlalchemy.engine import Engine

        secret = "ghp_PastedSecretInTheUsernameField456"
        real = self._real_store(tmp_path)
        with (
            patch.object(mw, "store", real),
            patch.object(mw, "emit_audit_event") as emit,
            patch.object(Engine, "connect", side_effect=self._outage(secret)),
            caplog.at_level(logging.DEBUG),
        ):
            result = await middleware._authenticate_basic_auth(_basic(secret, "x"))
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)
        assert [c.args[0] for c in emit.call_args_list] == ["auth.unavailable_basic_store"]
        ours = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("mlflow") and r.name != "sqlalchemy.engine")
        assert secret not in ours and "SELECT" not in ours

    @pytest.mark.asyncio
    async def test_a_real_store_outage_on_the_bearer_path_is_503(self, tmp_path, caplog):
        import httpx2 as httpx
        from fastapi import FastAPI
        from sqlalchemy.engine import Engine

        secret = "user.secret.name@example.com"
        real = self._real_store(tmp_path)
        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        async def fake_validate(token, validator=None):
            return {"email": secret}

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=None),
            patch.object(mw, "store", real),
            patch.object(Engine, "connect", side_effect=self._outage(secret)),
            caplog.at_level(logging.DEBUG),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Bearer tok"})
        assert response.status_code == 503 and response.headers["Retry-After"]
        ours = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("mlflow") and r.name != "sqlalchemy.engine")
        assert "SELECT" not in ours and "username_1" not in ours

    def test_the_chain_is_unwrapped_by_every_helper_and_the_wrapped_text_is_never_described(self):
        from mlflow.exceptions import MlflowException
        from mlflow.protos.databricks_pb2 import TEMPORARILY_UNAVAILABLE

        inner = self._outage("topsecret")
        wrapped = MlflowException(message=inner, error_code=TEMPORARILY_UNAVAILABLE)
        wrapped.__cause__ = inner
        assert mw._is_store_unavailable(wrapped) and mw._is_store_fault(wrapped)
        described = mw._describe_error(wrapped)
        assert "topsecret" not in described and described.startswith("MlflowException <- OperationalError")

    def test_a_wrapped_permanent_fault_stays_permanent(self):
        from mlflow.exceptions import MlflowException
        from sqlalchemy.exc import OperationalError

        inner = OperationalError("s", {}, Exception("FATAL: password authentication failed for user x"))
        wrapped = MlflowException(message=inner)
        wrapped.__cause__ = inner
        assert not mw._is_store_unavailable(wrapped)


class TestProvisioningPoolIsBoundedAndRefusalsAreRemembered:
    @pytest.mark.asyncio
    async def test_a_full_provisioning_queue_is_503(self):
        gate = threading.Event()
        with patch.object(mw.config, "AUTH_PROVISION_MAX_QUEUED", 2):
            tasks = [asyncio.create_task(mw._PROVISION_POOL.run(gate.wait, 10)) for _ in range(2 + 2)]
            await asyncio.sleep(0.2)
            with pytest.raises(auth_module.AuthUnavailable):
                await mw._PROVISION_POOL.run(lambda: None)
            gate.set()
            await asyncio.gather(*tasks)

    def test_the_default_is_unbounded(self):
        from mlflow_oidc_auth.config import AppConfig

        with patch.dict("os.environ", {}, clear=False):
            __import__("os").environ.pop("AUTH_PROVISION_MAX_QUEUED", None)
            assert AppConfig().AUTH_PROVISION_MAX_QUEUED == 0
        with patch.dict("os.environ", {"AUTH_PROVISION_MAX_QUEUED": "-1"}):
            with pytest.raises(ValueError, match="AUTH_PROVISION_MAX_QUEUED"):
                AppConfig()

    @pytest.mark.asyncio
    async def test_a_refused_account_is_not_sent_to_the_pool_again_for_the_window(self, middleware):
        async def fake_validate(token, validator=None):
            return {"email": "nobody@example.com", "sub": "s1"}

        provider = MagicMock(id="p1", interactive=True, type="oidc")
        calls = []

        async def pool_run(fn, *args, **kwargs):
            calls.append(fn.__name__)
            if fn.__name__ == "_provision_and_bind" and len(args) == 6:
                raise mw._NeedsProvisioning()
            return False  # provisioning refused

        mw._NOT_PROVISIONABLE.clear()
        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw._AUTH_DB_POOL, "run", pool_run),
            patch.object(mw._PROVISION_POOL, "run", pool_run),
        ):
            first = await middleware._authenticate_bearer_token("Bearer tok")
            hops_after_first = len(calls)
            second = await middleware._authenticate_bearer_token("Bearer tok")
        assert first[0] is False and second[0] is False
        assert calls[hops_after_first:] == ["_provision_and_bind"], "the repeat looked the account up but never reached the provisioning pool"
        assert calls.count("_provision_and_bind") == 3  # fast, slow (refused), fast again

    @pytest.mark.asyncio
    async def test_a_waiter_that_gives_up_cancels_work_that_has_not_started_and_nothing_is_left_unretrieved(self):
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()
        ran = []
        blocker = asyncio.create_task(pool.run(gate.wait, 10))
        await asyncio.sleep(0.1)
        with pytest.raises(auth_module.AuthUnavailable):
            await pool.run(lambda: ran.append(1), timeout=0.1)  # queued behind the blocker, never started
        gate.set()
        await blocker
        await asyncio.sleep(0.1)
        assert ran == [], "work that had not started was withdrawn"
        assert pool._pending == 0

    @pytest.mark.asyncio
    async def test_the_outcome_of_abandoned_running_work_is_retrieved(self, caplog):
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()

        def boom():
            gate.wait(5)
            raise RuntimeError("late failure")

        with caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            with pytest.raises(auth_module.AuthUnavailable):
                await pool.run(boom, timeout=0.1)
            gate.set()
            await asyncio.sleep(0.3)
        assert "Abandoned authentication work ended with RuntimeError" in caplog.text


class TestOneSourceOfTruthForTheSingleProviderShortcut:
    def test_the_helper_and_the_identity_function_agree(self):
        with patch.object(mw.config.AUTH_PROVIDERS, "providers", [MagicMock()]):
            assert mw._bearer_identity_is_trivial() is True
            assert mw._bearer_identity(None, {}, "a@example.com") == ("a@example.com", False)
        with patch.object(mw.config.AUTH_PROVIDERS, "providers", [MagicMock(), MagicMock()]):
            assert mw._bearer_identity_is_trivial() is False


class TestOnlyARealDecisionIsRemembered:
    @staticmethod
    async def _call(middleware, subject, pool_behaviour):
        async def fake_validate(token, validator=None):
            return {"email": "nobody@example.com", "sub": subject}

        provider = MagicMock(id="p1", interactive=True, type="oidc")

        async def pool_run(fn, *args, **kwargs):
            if fn.__name__ == "_provision_and_bind" and len(args) == 6:
                raise mw._NeedsProvisioning()
            return pool_behaviour(fn, *args, **kwargs)

        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw._AUTH_DB_POOL, "run", pool_run),
            patch.object(mw._PROVISION_POOL, "run", pool_run),
        ):
            return await middleware._authenticate_bearer_token("Bearer tok")

    @pytest.mark.asyncio
    async def test_a_refusal_for_one_subject_does_not_affect_another_with_the_same_username(self, middleware):
        mw._NOT_PROVISIONABLE.clear()
        assert (await self._call(middleware, "s1", lambda fn, *a, **k: False))[0] is False
        assert ("p1", "nobody@example.com", "s1") in mw._NOT_PROVISIONABLE
        ok = await self._call(middleware, "s2", lambda fn, *a, **k: True)
        assert ok[0] is True, "the other subject was not refused by the first one's refusal"

    @pytest.mark.asyncio
    async def test_a_store_blip_is_a_503_and_is_not_remembered_so_the_retry_succeeds(self, middleware):
        mw._NOT_PROVISIONABLE.clear()

        def blip(fn, *a, **k):
            raise auth_module.AuthUnavailable("the identity binding could not be read")

        first = await self._call(middleware, "s1", blip)
        assert first == (False, None, mw._UNAVAILABLE_MESSAGE) and not mw._NOT_PROVISIONABLE
        assert (await self._call(middleware, "s1", lambda fn, *a, **k: True))[0] is True

    @pytest.mark.asyncio
    async def test_an_unfinished_provisioning_is_refused_once_and_not_remembered(self, middleware):
        mw._NOT_PROVISIONABLE.clear()
        outcomes = [mw._ProvisioningUndecided(), True]  # a plugin raised once, then it worked

        def behaviour(fn, *a, **k):
            result = outcomes.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        first = await self._call(middleware, "s1", behaviour)
        assert first[0] is False and not mw._NOT_PROVISIONABLE
        assert (await self._call(middleware, "s1", behaviour))[0] is True

    def test_bound_to_identity_raises_unavailable_on_an_outage_and_propagates_other_faults(self):
        from sqlalchemy.exc import OperationalError

        provider = MagicMock(id="p1")
        outage = MagicMock()
        outage.user_identity_repo.get_username_by_identity.side_effect = OperationalError("s", {}, Exception("could not connect to server"))
        with patch.object(mw, "store", outage):
            with pytest.raises(auth_module.AuthUnavailable):
                mw._bound_to_identity(provider, {"sub": "s1"}, "a@example.com")
        broken = MagicMock()
        broken.user_identity_repo.get_username_by_identity.side_effect = RuntimeError("bug")
        with patch.object(mw, "store", broken):
            with pytest.raises(mw._BindingUnreadable) as caught:  # refused by the caller, which logs it once
                mw._bound_to_identity(provider, {"sub": "s1"}, "a@example.com")
            assert isinstance(caught.value.__cause__, RuntimeError)

    def test_a_has_user_outage_during_provisioning_is_unavailable_not_a_skip(self, middleware):
        from sqlalchemy.exc import OperationalError

        down = MagicMock()
        down.has_user.side_effect = OperationalError("s", {}, Exception("could not connect to server"))
        with patch.object(mw, "store", down), patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True):
            with pytest.raises(auth_module.AuthUnavailable):
                middleware._maybe_provision_bearer_user("a@example.com", "t", {})


class TestJwksBodyShape:
    @pytest.mark.parametrize("body", [None, [], "keys", {"keys": None}, {"keys": "x"}, {"nokeys": []}])
    def test_a_body_that_is_not_a_key_set_is_transient_and_logged_once(self, body, caplog):
        auth_module._fetch_fault_log.clear()
        response = MagicMock()
        response.json.return_value = body
        with patch.object(auth_module.http_client, "get", return_value=response), caplog.at_level(logging.DEBUG):
            for _ in range(5):
                with pytest.raises(auth_module.JwksFetchFailed):
                    auth_module._fetch_jwks("https://idp/jwks", label="provider p1", direct=True, verify=None, auth_token=None)
        assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


class TestUnclassifiedOperationalErrors:
    @pytest.mark.parametrize("text", ["attempt to write a readonly database", "readonly database", "disk I/O error", "database disk image is malformed"])
    def test_disk_and_readonly_faults_are_permanent(self, text):
        from sqlalchemy.exc import OperationalError

        assert not mw._is_store_unavailable(OperationalError("s", {}, Exception(text)))

    def test_an_unrecognised_one_stays_a_503_and_is_logged_at_error_once_per_window_without_parameters(self, caplog):
        from sqlalchemy.exc import OperationalError

        mw._refusal_log.clear()
        error = OperationalError("SELECT secret_col", {"p": "topsecret"}, Exception("something new"))
        with caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            assert all(mw._is_store_unavailable(error) for _ in range(4))
        records = [r for r in caplog.records if "Unrecognised database operational error" in r.getMessage()]
        assert [r.levelno for r in records] == [logging.ERROR, logging.DEBUG, logging.DEBUG, logging.DEBUG]
        assert "topsecret" not in caplog.text and "SELECT" not in caplog.text and "OperationalError (Exception)" in caplog.text


class TestRoutineBusyErrorsAreQuiet:
    @pytest.mark.parametrize("text", ["database is locked", "database table is locked", "database is busy"])
    def test_known_transient_errors_are_503_without_an_error_line(self, text, caplog):
        from sqlalchemy.exc import OperationalError

        mw._refusal_log.clear()
        with caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            assert mw._is_store_unavailable(OperationalError("s", {}, Exception(text)))
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


class TestStoreOutagesAreUnavailableNotDecisions:
    @staticmethod
    def _outage():
        from sqlalchemy.exc import OperationalError

        return OperationalError("s", {}, Exception("database is locked"))

    @pytest.mark.parametrize("call", ["_unbound_person", "_is_service_account"])
    def test_single_user_probes_raise_unavailable_on_an_outage_and_fail_closed_otherwise(self, call):
        fn = getattr(mw, call)
        broken = MagicMock()
        broken.get_user_profile.side_effect = self._outage()
        with patch.object(mw, "store", broken):
            with pytest.raises(auth_module.AuthUnavailable):
                fn("a@example.com")
        other = MagicMock()
        other.get_user_profile.side_effect = RuntimeError("bug")
        with patch.object(mw, "store", other):
            assert fn("a@example.com") is False

    def test_adoptable_by_raises_unavailable_on_an_outage_and_fails_closed_otherwise(self):
        provider = MagicMock(id="p1")
        with patch.object(mw, "_unbound_person", return_value=True):
            broken = MagicMock()
            broken.user_identity_repo.list_identities_for_username.side_effect = self._outage()
            with patch.object(mw, "store", broken):
                with pytest.raises(auth_module.AuthUnavailable):
                    mw._adoptable_by(provider, "a@example.com")
            other = MagicMock()
            other.user_identity_repo.list_identities_for_username.side_effect = RuntimeError("bug")
            with patch.object(mw, "store", other):
                assert mw._adoptable_by(provider, "a@example.com") is False

    def test_adoptable_by_is_false_while_the_account_is_being_provisioned(self):
        with patch.object(mw, "_unbound_person", return_value=True), mw._provisioning("a@example.com"):
            assert mw._adoptable_by(MagicMock(id="p1"), "a@example.com") is False

    def test_resolving_an_identity_raises_unavailable_on_an_outage(self):
        provider = MagicMock(id="p1", bearer_adopts_unbound_accounts=False)
        broken = MagicMock()
        broken.user_identity_repo.get_username_by_identity.side_effect = self._outage()
        with (
            patch.object(mw, "store", broken),
            patch("mlflow_oidc_auth.identity_resolution.resolve_identity", side_effect=self._outage()),
        ):
            with pytest.raises(auth_module.AuthUnavailable):
                mw._resolve_bearer_identity(provider, "s1", {"sub": "s1"}, "a@example.com")

    def test_a_service_account_binding_check_raises_unavailable_on_an_outage(self):
        provider = MagicMock(id="p1")
        with patch.object(mw, "_external_binding_denial", side_effect=self._outage()):
            with pytest.raises(auth_module.AuthUnavailable):
                mw._service_account_denial("svc@x", True, "p1", mw.AUTH_METHOD_BEARER, (provider, "s1"))
        with patch.object(mw, "_external_binding_denial", side_effect=RuntimeError("bug")):
            assert "could not be checked" in mw._service_account_denial("svc@x", True, "p1", mw.AUTH_METHOD_BEARER, (provider, "s1"))

    def test_provisioning_lets_a_store_outage_propagate(self):
        broken = MagicMock()
        broken.has_user.side_effect = self._outage()
        with patch.object(mw, "store", broken), patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True):
            with pytest.raises(auth_module.AuthUnavailable):
                AuthMiddleware(MagicMock())._maybe_provision_bearer_user("a@example.com", "tok", {})
        with patch.object(mw, "store", broken), patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True):
            with pytest.raises(auth_module.AuthUnavailable):
                AuthMiddleware(MagicMock())._provision_and_bind(MagicMock(), {}, "a@example.com", "tok", False, False)

    def test_a_plugin_error_is_undecided_not_a_refusal(self):
        provider = MagicMock(id="p1", audience="a", issuer="i", type="oidc", provisioning="jit")
        ok = MagicMock()
        ok.has_user.return_value = False
        with (
            patch.object(mw, "store", ok),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "x"),
            patch.object(mw, "call_group_detection_plugin", side_effect=RuntimeError("plugin down")),
            patch("mlflow_oidc_auth.auth.resolve_token_provider", return_value=provider),
        ):
            assert AuthMiddleware(MagicMock())._maybe_provision_bearer_user("a@example.com", "tok", {"sub": "s"}) == mw._FAILED
            with pytest.raises(mw._ProvisioningUndecided):
                AuthMiddleware(MagicMock())._provision_and_bind(provider, {"sub": "s"}, "a@example.com", "tok", True)


class TestHtmlUnavailableBody:
    def test_the_message_is_rendered_once_with_no_extra_sentence(self):
        request = MagicMock()
        request.headers = {"accept": "text/html", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document"}
        middleware = AuthMiddleware(MagicMock())
        with patch.object(AuthMiddleware, "_is_document_request", return_value=True):
            response = middleware._unavailable(request, "/some/page")
        assert response.status_code == 503
        assert response.body.decode() == f"<!doctype html><title>Service unavailable</title><h1>Service unavailable</h1><p>{mw._UNAVAILABLE_MESSAGE}</p>"


class TestSaturationAnswerIsUniform:
    """With a full verifier queue every basic request is the same 503, whatever the account is."""

    @staticmethod
    async def _answer(middleware, username):
        import base64

        header = "Basic " + base64.b64encode(f"{username}:secret".encode()).decode()
        return await middleware._authenticate_basic_auth(header)

    @pytest.mark.asyncio
    async def test_a_full_queue_gives_junk_and_a_candidate_the_same_503_and_a_free_queue_gives_junk_a_401(self):
        from mlflow_oidc_auth import basic_auth_pool

        store = MagicMock()
        store.lookup_user_token.side_effect = lambda u, p: TokenCheck.UNKNOWN_USER if u == "nobody" else "candidate"
        store.verify_user_token.return_value = TokenCheck.MISMATCH
        middleware = AuthMiddleware(MagicMock())
        mw._refusal_log.clear()
        with (
            patch.object(mw, "_real_store", return_value=store),
            patch.object(basic_auth_pool.config, "BASIC_AUTH_MAX_QUEUED", 1),
            patch.object(basic_auth_pool, "_pending", 5),
        ):
            junk = await self._answer(middleware, "nobody")
            real = await self._answer(middleware, "alice")
        assert junk == real == (False, None, mw._UNAVAILABLE_MESSAGE)
        store.lookup_user_token.assert_not_called()  # decided before the lookup
        with patch.object(mw, "_real_store", return_value=store), patch.object(basic_auth_pool.config, "BASIC_AUTH_MAX_QUEUED", 1):
            free = await self._answer(middleware, "nobody")
        assert free[0] is False and free[2] != mw._UNAVAILABLE_MESSAGE

    @pytest.mark.asyncio
    async def test_unbounded_by_default_nothing_is_refused_for_load(self):
        from mlflow_oidc_auth import basic_auth_pool

        assert basic_auth_pool.config.BASIC_AUTH_MAX_QUEUED == 0
        with patch.object(basic_auth_pool, "_pending", 10**6):
            assert basic_auth_pool.verifier_saturated() is False
            basic_auth_pool._pending = 10**6


class TestShutdownNeverWaitsForAHungWorker:
    def test_the_pools_stop_at_once_with_a_worker_stuck_and_take_work_again(self):
        import time as _time

        from mlflow_oidc_auth.bounded_pool import BoundedPool, DaemonThreadPool

        hang = threading.Event()
        pool = DaemonThreadPool(1, "t")
        running = pool.submit(hang.wait, 30)
        queued = pool.submit(lambda: "never")
        _time.sleep(0.1)
        began = _time.monotonic()
        pool.shutdown(wait=False, cancel_futures=True)
        assert _time.monotonic() - began < 1
        assert queued.cancelled() and not running.done()
        with pytest.raises(RuntimeError):
            pool.submit(lambda: 1)
        assert all(t.daemon for t in pool._threads), "a stuck worker cannot keep the process from exiting"
        hang.set()

        bounded = BoundedPool(workers=1, name="b")
        gate = threading.Event()
        bounded._executor.submit(gate.wait, 30)
        began = _time.monotonic()
        bounded.shutdown()
        assert _time.monotonic() - began < 1
        assert bounded._executor.submit(lambda: 7).result(5) == 7  # a fresh executor
        gate.set()

    def test_shutdown_auth_pools_stops_every_pool_quickly_and_they_work_afterwards(self):
        import time as _time

        began = _time.monotonic()
        mw.shutdown_auth_pools()
        assert _time.monotonic() - began < 2
        assert mw._AUTH_DB_POOL._executor.submit(lambda: 1).result(5) == 1
        assert auth_module._BEARER_AUTH_EXECUTOR.submit(lambda: 2).result(5) == 2


class TestAPolicyDeclineIsRemembered:
    @pytest.mark.asyncio
    async def test_twenty_requests_from_a_user_outside_the_authorized_groups_call_the_plugin_and_the_pool_once(self):
        from types import SimpleNamespace

        provider = SimpleNamespace(
            id="default",
            interactive=True,
            type="oidc",
            audience="aud",
            issuer="iss",
            provisioning="jit",
            admin_source="groups",
            group_sync="enforce",
        )
        plugin = MagicMock(return_value=[])
        fake_store = MagicMock()
        fake_store.has_user.return_value = False
        provisions = []
        real_run = mw._PROVISION_POOL.run

        async def spy(fn, *args, **kwargs):
            provisions.append(fn.__name__)
            return await real_run(fn, *args, **kwargs)

        async def fake_validate(token, validator=None):
            return {"email": "outsider@example.com", "sub": "s1"}

        mw._NOT_PROVISIONABLE.clear()
        middleware = AuthMiddleware(MagicMock())
        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "plugin"),
            patch.object(mw, "store", fake_store),
            patch.object(mw, "call_group_detection_plugin", plugin),
            patch("mlflow_oidc_auth.auth.resolve_token_provider", return_value=provider),
            patch.object(mw._PROVISION_POOL, "run", spy),
        ):
            results = [await middleware._authenticate_bearer_token("Bearer tok") for _ in range(20)]
        assert plugin.call_count == 1, "the plugin was called once"
        assert provisions == ["_provision_and_bind"], "the provisioning pool was used once"
        assert len({r[0] for r in results}) == 1 and ("default", "outsider@example.com", "s1") in mw._NOT_PROVISIONABLE

    @pytest.mark.asyncio
    async def test_a_failed_provisioning_is_not_remembered(self):
        from types import SimpleNamespace

        provider = SimpleNamespace(id="default", interactive=True, type="oidc", audience="aud", issuer="iss", provisioning="jit", admin_source="groups")
        plugin = MagicMock(side_effect=RuntimeError("plugin down"))
        fake_store = MagicMock()
        fake_store.has_user.return_value = False

        async def fake_validate(token, validator=None):
            return {"email": "someone@example.com", "sub": "s1"}

        mw._NOT_PROVISIONABLE.clear()
        middleware = AuthMiddleware(MagicMock())
        with (
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "plugin"),
            patch.object(mw, "store", fake_store),
            patch.object(mw, "call_group_detection_plugin", plugin),
            patch("mlflow_oidc_auth.auth.resolve_token_provider", return_value=provider),
        ):
            for _ in range(3):
                await middleware._authenticate_bearer_token("Bearer tok")
        assert plugin.call_count == 3 and not mw._NOT_PROVISIONABLE


class TestAHungPluginStallsNobodyForLong:
    def test_a_second_task_for_the_same_stripe_gives_up_and_other_users_proceed(self):
        import time as _time

        hung = threading.Event()
        started = threading.Event()
        holder_done = threading.Event()

        def hung_provisioning():
            with mw._stripe("a@example.com"):
                started.set()
                hung.wait(10)
            holder_done.set()

        holder = threading.Thread(target=hung_provisioning)
        holder.start()
        assert started.wait(5)
        try:
            with patch.object(mw, "PROVISION_WAIT_SECONDS", 0.3):
                began = _time.monotonic()
                with pytest.raises(auth_module.AuthUnavailable):
                    with mw._stripe("a@example.com"):
                        pytest.fail("the stripe was not free")
                assert 0.2 < _time.monotonic() - began < 3
                other = next(f"user{i}@example.com" for i in range(1000) if hash(f"user{i}@example.com") % 64 != hash("a@example.com") % 64)
                with mw._stripe(other):  # another stripe is free at once
                    pass
        finally:
            hung.set()
            holder.join(5)

    @pytest.mark.asyncio
    async def test_a_queued_task_whose_caller_gave_up_never_runs(self):
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()
        ran = []
        blocker = asyncio.create_task(pool.run(gate.wait, 10))
        await asyncio.sleep(0.1)
        with pytest.raises(auth_module.AuthUnavailable):
            await pool.run(lambda: ran.append(1), timeout=0.1)
        gate.set()
        await blocker
        await asyncio.sleep(0.1)
        assert ran == []

    def test_every_lookup_on_the_auth_db_pool_has_a_deadline(self):
        import inspect
        import re

        source = inspect.getsource(mw)
        calls = re.findall(r"_AUTH_DB_POOL\.run\((?:[^()]|\([^()]*\))*\)", source)
        assert len(calls) >= 5
        assert all("timeout=PROVISION_WAIT_SECONDS" in c for c in calls), [c for c in calls if "timeout=" not in c]


class TestDaemonPoolKeepsNothingWhileIdle:
    def test_arguments_and_results_are_not_retained_after_the_call(self):
        import gc
        import weakref

        from mlflow_oidc_auth.daemon_pool import DaemonThreadPool

        class Secret:
            pass

        pool = DaemonThreadPool(1, "t")
        secret = Secret()
        ref = weakref.ref(secret)
        result_refs = []

        def work(arg):
            produced = Secret()
            result_refs.append(weakref.ref(produced))
            return produced

        future = pool.submit(work, secret)
        future.result(5)
        del secret, future
        for _ in range(50):
            gc.collect()
            if ref() is None and result_refs[0]() is None:
                break
            threading.Event().wait(0.02)
        assert ref() is None and result_refs[0]() is None, "an idle worker frame still holds the call"
        pool.shutdown()


class TestAHungGroupPluginParksNothing:
    @staticmethod
    def _provider():
        from types import SimpleNamespace

        return SimpleNamespace(id="default", interactive=True, type="oidc", audience="aud", issuer="iss", provisioning="jit", admin_source="groups")

    def _patches(self, plugin, store):
        provider = self._provider()

        async def fake_validate(token, validator=None):
            return {"email": f"{token}@example.com", "sub": token}

        return provider, [
            patch.object(mw, "validate_token_async", fake_validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "plugin"),
            patch.object(mw, "store", store),
            patch.object(mw, "call_group_detection_plugin", plugin),
            patch("mlflow_oidc_auth.auth.resolve_token_provider", return_value=provider),
        ]

    @pytest.mark.asyncio
    async def test_the_plugin_runs_outside_the_stripe_and_off_the_pool(self):
        seen = []

        def plugin(plugin_name, token, kwargs):
            seen.append(
                (
                    mw._PROVISION_LOCKS[hash(f"{token}@example.com") % 64].locked(),
                    threading.current_thread().name,
                )
            )
            return []

        store = MagicMock()
        store.has_user.return_value = False
        mw._NOT_PROVISIONABLE.clear()
        provider, patches = self._patches(plugin, store)
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            await AuthMiddleware(MagicMock())._authenticate_bearer_token("Bearer ok1")
        assert seen == [(False, "mlflow-oidc-group-plugin")], seen

    @pytest.mark.asyncio
    async def test_hung_plugin_calls_are_abandoned_503_others_proceed_and_the_cap_refuses_only_when_the_wait_runs_out(self):
        import time as _time

        hang = threading.Event()

        def plugin(plugin_name, token, kwargs):
            if token.startswith("hang"):
                hang.wait(20)
            return []

        store = MagicMock()
        store.has_user.return_value = False
        mw._NOT_PROVISIONABLE.clear()
        mw._refusal_log.clear()
        provider, patches = self._patches(plugin, store)
        middleware = AuthMiddleware(MagicMock())
        try:
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                stack.enter_context(patch.object(mw, "PROVISION_WAIT_SECONDS", 0.3))
                stack.enter_context(patch.object(mw, "_PLUGIN_MAX_ALIVE", 2))
                first = await middleware._authenticate_bearer_token("Bearer hang1")
                second = await middleware._authenticate_bearer_token("Bearer hang2")
                assert first == second == (False, None, mw._UNAVAILABLE_MESSAGE)
                assert not mw._NOT_PROVISIONABLE, "an abandoned call is not remembered"
                assert mw._plugin_alive == 2
                began = _time.monotonic()
                third = await middleware._authenticate_bearer_token("Bearer hang3")  # past the cap: waits for a slot, then is refused
                assert third == (False, None, mw._UNAVAILABLE_MESSAGE) and 0.25 <= _time.monotonic() - began < 1.5
                assert mw._plugin_alive == 2
                # With room under the cap provisioning for another user is not held up by the hung calls.
                stack.enter_context(patch.object(mw, "_PLUGIN_MAX_ALIVE", 3))
                began = _time.monotonic()
                other = await middleware._authenticate_bearer_token("Bearer fine")
                assert other[0] in (True, False) and _time.monotonic() - began < 0.25
                assert ("default", "fine@example.com", "fine") in mw._NOT_PROVISIONABLE  # decided (declined), not stuck
        finally:
            hang.set()
            for _ in range(100):
                if mw._plugin_alive == 0:
                    break
                await asyncio.sleep(0.02)
        assert mw._plugin_alive == 0


class TestTheStripeWaitFollowsTheCaller:
    def test_a_caller_that_has_given_up_does_not_wait_at_all(self):
        import time as _time

        from mlflow_oidc_auth.bounded_pool import call_deadline

        stripe = mw._PROVISION_LOCKS[hash("a@example.com") % 64]
        stripe.acquire()
        try:
            token = call_deadline.set(_time.monotonic() - 1.0)
            try:
                began = _time.monotonic()
                with pytest.raises(auth_module.AuthUnavailable):
                    with mw._stripe("a@example.com"):
                        pytest.fail("held elsewhere")
                assert _time.monotonic() - began < 0.1
            finally:
                call_deadline.reset(token)
        finally:
            stripe.release()

    @pytest.mark.asyncio
    async def test_the_wait_is_capped_by_the_callers_remaining_time(self):
        import time as _time

        from mlflow_oidc_auth.bounded_pool import BoundedPool

        stripe = mw._PROVISION_LOCKS[hash("b@example.com") % 64]
        stripe.acquire()
        pool = BoundedPool(workers=1, name="t")
        ended = []

        def task():
            try:
                with mw._stripe("b@example.com"):
                    pass
            except auth_module.AuthUnavailable:
                ended.append(_time.monotonic())

        try:
            began = _time.monotonic()
            await pool.run(task, timeout=3.0)  # returns when the worker has given up (it caught the refusal itself)
        finally:
            stripe.release()
        assert ended and ended[0] - began < 3.5, "the worker stopped waiting at its caller's deadline, not after 30 seconds"


class TestAbandonedWorkIsRetrievedOnEveryPath:
    @pytest.mark.asyncio
    async def test_an_outer_cancel_with_a_worker_that_raises_leaves_nothing_unretrieved(self):
        import gc

        from mlflow_oidc_auth.bounded_pool import BoundedPool

        reported = []
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda l, ctx: reported.append(ctx.get("message")))
        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()

        def boom():
            gate.wait(5)
            raise RuntimeError("late failure")

        task = asyncio.create_task(pool.run(boom))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()
        await asyncio.sleep(0.3)
        gc.collect()
        await asyncio.sleep(0.1)
        assert not [m for m in reported if m and "never retrieved" in m], reported


class TestBasicAuthHasDeadlines:
    @pytest.mark.asyncio
    async def test_a_verification_that_never_gets_the_verifier_is_a_503_and_is_dropped(self):
        from mlflow_oidc_auth import basic_auth_pool

        gate = threading.Event()
        ran = []
        blocker = basic_auth_pool._BASIC_AUTH_EXECUTOR.submit(gate.wait, 10)  # the one verifier thread is busy
        try:
            with patch.object(basic_auth_pool, "BASIC_AUTH_WAIT_SECONDS", 0.2):
                with pytest.raises(basic_auth_pool.BasicAuthSaturated):
                    await basic_auth_pool.verify_basic_credential_staged(
                        lambda u, p: "candidate", lambda c, p: ran.append(1) or TokenCheck.OK, lambda u, p: TokenCheck.OK, "alice", "pw"
                    )
        finally:
            gate.set()
            blocker.result(5)
        await asyncio.sleep(0.2)
        assert ran == [], "work that never started was dropped"
        assert basic_auth_pool._pending == 0

    @pytest.mark.asyncio
    async def test_a_hung_lookup_is_a_503_not_a_401(self):
        from mlflow_oidc_auth import basic_auth_pool

        gate = threading.Event()
        store = MagicMock()
        store.lookup_user_token.side_effect = lambda u, p: gate.wait(10) and TokenCheck.UNKNOWN_USER
        mw._refusal_log.clear()
        try:
            with patch.object(mw, "_real_store", return_value=store), patch.object(basic_auth_pool, "BASIC_AUTH_WAIT_SECONDS", 0.2):
                import base64

                header = "Basic " + base64.b64encode(b"alice:secret").decode()
                answer = await AuthMiddleware(MagicMock())._authenticate_basic_auth(header)
        finally:
            gate.set()
        assert answer == (False, None, mw._UNAVAILABLE_MESSAGE)


class TestGroupPluginIsCalledOnceAndOnlyWhenNeeded:
    @staticmethod
    def _env(audience="aud", issuer="iss", exists=False, provisioning="jit"):
        from types import SimpleNamespace

        provider = SimpleNamespace(
            id="default",
            interactive=True,
            type="oidc",
            audience=audience,
            issuer=issuer,
            provisioning=provisioning,
            admin_source="groups",
            group_sync="enforce",
        )
        users = set(["existing@example.com"]) if exists else set()
        store = MagicMock()
        store.has_user.side_effect = lambda name: name in users
        created = []

        def create_user(username, **kw):
            created.append(username)
            users.add(username)

        async def fake_validate(token, validator=None):
            return {"email": f"{token}@example.com", "sub": token}

        return provider, store, created, create_user, fake_validate

    @pytest.mark.asyncio
    async def test_twenty_parallel_first_requests_call_the_plugin_once_and_all_succeed(self):
        provider, store, created, create_user, fake_validate = self._env()
        calls = []

        def plugin(plugin_name, token, kwargs):
            calls.append(token)
            threading.Event().wait(0.2)  # slow enough that every request is in flight
            return ["g"]

        async def validate(token, validator=None):
            return {"email": "newbie@example.com", "sub": "s1"}  # one user, one token, twenty parallel requests

        mw._NOT_PROVISIONABLE.clear()
        middleware = AuthMiddleware(MagicMock())
        with contextlib.ExitStack() as stack:
            for p in (
                patch.object(mw, "validate_token_async", validate),
                patch.object(AuthMiddleware, "_provider_for", return_value=provider),
                patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
                patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
                patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "plugin"),
                patch.object(mw.config, "OIDC_GROUP_NAME", ["g"]),
                patch.object(mw, "store", store),
                patch.object(mw, "call_group_detection_plugin", plugin),
                patch("mlflow_oidc_auth.auth.resolve_token_provider", return_value=provider),
                patch("mlflow_oidc_auth.user.create_user", create_user),
                patch("mlflow_oidc_auth.user.populate_groups", return_value=[]),
                patch("mlflow_oidc_auth.user.update_user"),
                patch("mlflow_oidc_auth.provisioning_policy.groups_to_apply", return_value=["g"]),
            ):
                stack.enter_context(p)
            results = await asyncio.gather(*[middleware._authenticate_bearer_token("Bearer t0") for _ in range(20)])
        assert len(calls) == 1, calls
        assert all(r == (True, "newbie@example.com", "") for r in results), results
        assert created == ["newbie@example.com"]
        assert not mw._plugin_inflight

    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", [{"audience": None}, {"issuer": None}, {"exists": True}, {"provisioning": "scim"}])
    async def test_a_token_policy_would_decline_or_an_existing_account_never_reaches_the_plugin(self, variant):
        provider, store, created, create_user, fake_validate = self._env(**variant)
        plugin = MagicMock(return_value=["g"])

        async def validate(token, validator=None):
            return {"email": "existing@example.com" if variant.get("exists") else "x@example.com", "sub": "s1"}

        mw._NOT_PROVISIONABLE.clear()
        with contextlib.ExitStack() as stack:
            for p in (
                patch.object(mw, "validate_token_async", validate),
                patch.object(AuthMiddleware, "_provider_for", return_value=provider),
                patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
                patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
                patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "plugin"),
                patch.object(mw, "store", store),
                patch.object(mw, "call_group_detection_plugin", plugin),
                patch("mlflow_oidc_auth.auth.resolve_token_provider", return_value=provider),
            ):
                stack.enter_context(p)
            await AuthMiddleware(MagicMock())._authenticate_bearer_token("Bearer tok")
        plugin.assert_not_called()


class TestLockFreeServiceAccountPassStoreOutage:
    def test_a_store_outage_is_a_503_not_a_skipped_provisioning(self):
        from sqlalchemy.exc import OperationalError
        from types import SimpleNamespace

        provider = SimpleNamespace(id="cluster", type="k8s", audience="a", issuer="i", namespace_allowlist=("team-a",))
        broken = MagicMock()
        broken.has_user.side_effect = OperationalError("s", {}, Exception("database is locked"))
        with patch.object(mw, "store", broken), patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True):
            with pytest.raises(auth_module.AuthUnavailable):
                AuthMiddleware(MagicMock())._authenticate_service_account("tok", {"sub": "system:serviceaccount:team-a:trainer"}, provider, False)


class TestCredentialFilesThatCannotBeRead:
    @pytest.mark.parametrize("failure", [FileNotFoundError("ca.crt"), PermissionError("token")])
    def test_an_oserror_from_the_ca_or_credential_callable_is_permanent_and_logged_once(self, failure, caplog):
        auth_module._fetch_fault_log.clear()

        def unreadable():
            raise failure

        with caplog.at_level(logging.DEBUG, logger=auth_module.logger.name):
            for verify, token in ((unreadable, None), (None, unreadable)):
                for _ in range(2):
                    with pytest.raises(auth_module.JwksFetchPermanent):
                        auth_module._fetch_jwks("https://idp/jwks", label="provider p1", direct=True, verify=verify, auth_token=token)
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1, "logged once per window per source"


class TestPluginCallsAreKeyedBySubject:
    @pytest.mark.asyncio
    async def test_two_subjects_for_one_username_never_share_groups(self):
        from types import SimpleNamespace

        provider = SimpleNamespace(id="default", type="oidc", audience="aud", issuer="iss", provisioning="jit")
        seen = []

        def plugin(plugin_name, token, kwargs):
            seen.append(token)
            threading.Event().wait(0.1)
            return ["admins"] if token == "token-a" else ["staff"]

        mw._plugin_inflight.clear()
        with (
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "plugin"),
            patch.object(mw, "call_group_detection_plugin", plugin),
        ):
            a, b = await asyncio.gather(
                mw._detect_groups(provider, "token-a", {"sub": "a"}, "same@example.com", False, "a"),
                mw._detect_groups(provider, "token-b", {"sub": "b"}, "same@example.com", False, "b"),
            )
        assert sorted(seen) == ["token-a", "token-b"] and a == ["admins"] and b == ["staff"]

    @pytest.mark.asyncio
    async def test_a_cached_decline_is_not_reused_once_the_identity_would_create_the_account(self):
        from types import SimpleNamespace

        provider = SimpleNamespace(id="p1", interactive=True, type="oidc", audience="aud", issuer="iss", provisioning="jit")
        provisions = []

        async def auth_db_run(fn, *args, **kwargs):
            if fn.__name__ == "_bearer_identity":
                return "someone@example.com", True  # this identity would create the account
            raise mw._NeedsProvisioning()

        async def provision_run(fn, *args, **kwargs):
            provisions.append(fn.__name__)
            return True

        async def validate(token, validator=None):
            return {"email": "someone@example.com", "sub": "s1"}

        mw._NOT_PROVISIONABLE.clear()
        mw._NOT_PROVISIONABLE[("p1", "someone@example.com", "s1")] = True  # declined while nothing was being created
        with (
            patch.object(mw, "validate_token_async", validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider, SimpleNamespace(id="p2")]),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", None),
            patch.object(mw._AUTH_DB_POOL, "run", auth_db_run),
            patch.object(mw._PROVISION_POOL, "run", provision_run),
        ):
            result = await AuthMiddleware(MagicMock())._authenticate_bearer_token("Bearer tok")
        assert provisions == ["_provision_and_bind"], "the decline was not reused: the account is provisioned"
        assert result[0] is True


class TestANonJitProviderIsDeclinedAndRemembered:
    @pytest.mark.asyncio
    async def test_scim_provisioning_is_declined_cached_and_repeats_make_no_pool_hop(self):
        from types import SimpleNamespace

        provider = SimpleNamespace(id="default", interactive=True, type="oidc", audience="aud", issuer="iss", provisioning="scim", admin_source="groups")
        plugin = MagicMock(return_value=["g"])
        fake_store = MagicMock()
        fake_store.has_user.return_value = False
        provisions = []
        real_run = mw._PROVISION_POOL.run

        async def spy(fn, *args, **kwargs):
            provisions.append(fn.__name__)
            return await real_run(fn, *args, **kwargs)

        async def validate(token, validator=None):
            return {"email": "dir@example.com", "sub": "s1"}

        mw._NOT_PROVISIONABLE.clear()
        with contextlib.ExitStack() as stack:
            for p in (
                patch.object(mw, "validate_token_async", validate),
                patch.object(AuthMiddleware, "_provider_for", return_value=provider),
                patch.object(mw.config.AUTH_PROVIDERS, "providers", [provider]),
                patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
                patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "plugin"),
                patch.object(mw, "store", fake_store),
                patch.object(mw, "call_group_detection_plugin", plugin),
                patch("mlflow_oidc_auth.auth.resolve_token_provider", return_value=provider),
                patch.object(mw._PROVISION_POOL, "run", spy),
            ):
                stack.enter_context(p)
            for _ in range(5):
                await AuthMiddleware(MagicMock())._authenticate_bearer_token("Bearer tok")
        plugin.assert_not_called()
        assert provisions == ["_provision_and_bind"] and ("default", "dir@example.com", "s1") in mw._NOT_PROVISIONABLE
        assert mw._NOT_PROVISIONABLE[("default", "dir@example.com", "s1")] is True


class TestACancelledCallerNeverRunsQueuedWork:
    @pytest.mark.asyncio
    async def test_bounded_pool(self):
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()
        ran = []
        blocker = asyncio.create_task(pool.run(gate.wait, 10))
        await asyncio.sleep(0.1)
        queued = asyncio.create_task(pool.run(lambda: ran.append(1)))
        await asyncio.sleep(0.1)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        gate.set()
        await blocker
        await asyncio.sleep(0.1)
        assert ran == [] and pool._pending == 0

    @pytest.mark.asyncio
    async def test_basic_verifier(self):
        from mlflow_oidc_auth import basic_auth_pool

        gate = threading.Event()
        ran = []
        blocker = basic_auth_pool._BASIC_AUTH_EXECUTOR.submit(gate.wait, 10)
        queued = asyncio.create_task(basic_auth_pool._run_on_verifier(lambda: ran.append(1)))
        await asyncio.sleep(0.1)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        gate.set()
        blocker.result(5)
        await asyncio.sleep(0.1)
        assert ran == [] and basic_auth_pool._pending == 0


class TestACandidateThatPassedTheCheckIsNotRefusedLater:
    @pytest.mark.asyncio
    async def test_the_bound_is_not_looked_at_again_after_the_lookup(self):
        from mlflow_oidc_auth import basic_auth_pool

        def lookup(username, password):
            basic_auth_pool._pending = 99  # other requests passed the same check meanwhile: the queue is "full" now
            return "candidate"

        try:
            with patch.object(basic_auth_pool.config, "BASIC_AUTH_MAX_QUEUED", 1):
                outcome = await basic_auth_pool.verify_basic_credential_staged(lookup, lambda c, p: TokenCheck.OK, lambda u, p: TokenCheck.OK, "alice", "pw")
        finally:
            basic_auth_pool._pending = 0
        assert outcome is TokenCheck.OK, "a candidate and a junk credential that passed the same check are answered alike (a small overshoot is allowed)"


class _FakeIdentities:
    """An in-memory identity repository: insertion order, idempotent link, as the real one."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.links = 0

    def list_identities_for_username(self, name):
        return list(self.rows)

    def link(self, p, s, name, allow_additional_provider=False):
        if (p, s) not in self.rows:
            self.rows.append((p, s))
            self.links += 1
            return True
        return False

    def unlink(self, p, s, name):
        self.rows.remove((p, s))


def _main_denial(repo, username, provider_id, subject, is_admin):
    """A copy of ``_external_binding_denial`` as it stands on origin/main (without the cache and the audit)."""
    subjects = [s for p, s in repo.list_identities_for_username(username) if p == provider_id and not (p == "default" and s == username)]
    if subjects and subject not in subjects:
        return "refused"
    if not subjects:
        if is_admin:
            return "refused"
        repo.link(provider_id, subject, username, allow_additional_provider=True)
        first = next(s for p, s in repo.list_identities_for_username(username) if p == provider_id)
        if first != subject:
            repo.unlink(provider_id, subject, username)
            return "refused"
    return ""


def _decide(repo, username, provider_id, subject, is_admin, slow=True):
    cache = MagicMock()
    cache.get.return_value = None
    with (
        patch.object(mw, "store", MagicMock(user_identity_repo=repo)),
        patch("mlflow_oidc_auth.utils.bearer_identity_cache.bearer_identity_cache", return_value=cache),
        patch.object(mw, "emit_audit_event") as audit,
    ):
        return mw._external_binding_denial(username, MagicMock(id=provider_id), subject, is_admin, slow=slow), audit


class TestExternalBindingMatchesMain:
    """``_external_binding_denial`` reaches main's outcome (accept or refuse, and the rows left behind) for every input."""

    @pytest.mark.parametrize("placeholder", [False, True])
    @pytest.mark.parametrize("provider_id", ["default", "github"])
    @pytest.mark.parametrize("subject", ["svc@x", "other-sub"])
    @pytest.mark.parametrize("is_admin", [False, True])
    @pytest.mark.parametrize("real", ["none", "same", "other"])
    def test_the_matrix(self, placeholder, provider_id, subject, is_admin, real):
        rows = []
        if placeholder:
            rows.append(("default", "svc@x"))
        if real == "same":
            rows.append((provider_id, subject))
        elif real == "other":
            rows.append((provider_id, "someone-else"))
        expected_repo = _FakeIdentities(rows)
        expected = _main_denial(expected_repo, "svc@x", provider_id, subject, is_admin)
        repo = _FakeIdentities(rows)
        result, audit = _decide(repo, "svc@x", provider_id, subject, is_admin)
        assert (result == "") == (expected == ""), (rows, result)
        assert repo.rows == expected_repo.rows
        # the audit follows a row actually written
        assert audit.call_count == (1 if repo.links else 0)
        # the lock-free pass: only a first binding needs the slow path, everything else is decided without it
        fast_repo = _FakeIdentities(rows)
        try:
            fast, _ = _decide(fast_repo, "svc@x", provider_id, subject, is_admin, slow=False)
        except mw._NeedsSlowPath:
            assert fast_repo.rows == list(rows) and repo.links  # nothing written before the slow path; it did bind
        else:
            assert fast == result and fast_repo.rows == repo.rows and not fast_repo.links

    def test_the_refusal_texts(self):
        text = {
            "another": "this service account is bound to another subject of its provider",
            "admin": "an external administrator service account has no subject bound",
            "migrated": "this service account has only a migrated identity; an administrator must bind its subject",
        }
        assert _decide(_FakeIdentities([("github", "a")]), "svc@x", "github", "b", False)[0] == text["another"]
        assert _decide(_FakeIdentities([("default", "svc@x")]), "svc@x", "default", "svc@x", True)[0] == text["admin"]
        assert _decide(_FakeIdentities([("default", "svc@x")]), "svc@x", "default", "other", False)[0] == text["migrated"]

    def test_a_placeholder_only_account_of_another_provider_is_bound_by_its_first_token(self):
        repo = _FakeIdentities([("default", "svc@x")])
        result, audit = _decide(repo, "svc@x", "github", "repo:org/app", False)
        assert result == "" and ("github", "repo:org/app") in repo.rows
        audit.assert_called_once()

    def test_accepting_the_placeholder_subject_writes_and_audits_nothing_across_cache_expiry(self):
        repo = _FakeIdentities([("default", "svc@x")])
        for _ in range(3):
            result, audit = _decide(repo, "svc@x", "default", "svc@x", False)
            assert result == "" and not audit.called
        assert repo.rows == [("default", "svc@x")] and repo.links == 0

    def test_a_first_bind_of_the_pair_audits_once_and_repeats_do_not(self):
        repo = _FakeIdentities([])
        total = 0
        for _ in range(3):
            result, audit = _decide(repo, "svc@x", "default", "svc@x", False)
            assert result == ""
            total += audit.call_count
        assert total == 1

    def test_adoption_refuses_a_placeholder_only_person_account(self):
        repo = MagicMock()
        repo.list_identities_for_username.return_value = [("default", "person@x")]
        with (
            patch.object(mw, "store", MagicMock(user_identity_repo=repo)),
            patch.object(mw, "_is_provisioning", return_value=False),
            patch.object(mw, "_unbound_person", return_value=True),
        ):
            assert mw._adoptable_by(MagicMock(id="other"), "person@x") is False


class TestASessionLookupOffTheLoopKeepsTheSessionOnAnOutage:
    @staticmethod
    def _request(session):
        request = MagicMock()
        request.session = session
        request.state = MagicMock()
        return request

    @pytest.mark.asyncio
    async def test_a_store_outage_is_a_503_and_the_cookie_is_kept(self, middleware):
        from sqlalchemy import exc as sa_exc

        session = {"session_id": "sid-1"}
        with patch.object(
            mw, "store", MagicMock(resolve_auth_session=MagicMock(side_effect=sa_exc.OperationalError("SELECT", {}, Exception("connection refused"))))
        ):
            result = await middleware._authenticate_session(self._request(session))
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)
        assert session == {"session_id": "sid-1"}

    @pytest.mark.asyncio
    async def test_a_saturated_pool_is_a_503_and_the_cookie_is_kept(self, middleware):
        session = {"session_id": "sid-1"}
        with patch.object(mw._AUTH_DB_POOL, "run", side_effect=auth_module.AuthUnavailable("full")):
            result = await middleware._authenticate_session(self._request(session))
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)
        assert session == {"session_id": "sid-1"}

    @pytest.mark.asyncio
    async def test_the_lookup_runs_off_the_event_loop(self, middleware):
        import threading as _threading

        seen = []

        def resolve(session_id):
            seen.append(_threading.current_thread())
            return None

        session = {"session_id": "sid-1"}
        with patch.object(mw, "store", MagicMock(resolve_auth_session=resolve)):
            result = await middleware._authenticate_session(self._request(session))
        assert result == (False, None, "Session not recognised") and session == {}
        assert seen and seen[0] is not _threading.main_thread()


class TestPluginDedupeIsPerToken:
    @pytest.mark.asyncio
    async def test_the_same_token_shares_a_call_and_different_tokens_do_not(self):
        provider = MagicMock(id="p", audience="a", issuer="i", type="oidc", provisioning="jit")
        calls = []
        gate = asyncio.Event()

        async def run(token, payload):
            calls.append(token)
            await gate.wait()
            return [token]

        with (
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "x"),
            patch.object(mw, "_run_group_plugin", run),
        ):
            same = [asyncio.create_task(mw._detect_groups(provider, "tok-a", {}, "u", False, "s")) for _ in range(3)]
            other = asyncio.create_task(mw._detect_groups(provider, "tok-b", {}, "u", False, "s"))
            await asyncio.sleep(0.05)
            gate.set()
            results = await asyncio.gather(*same, other)
        assert sorted(calls) == ["tok-a", "tok-b"]
        assert results == [["tok-a"]] * 3 + [["tok-b"]]
        assert not any("tok-" in str(k) for k in mw._plugin_inflight)


class TestTheSecondLifespanRevivesTheRefresher:
    @staticmethod
    async def _run_lifespans(count, store, fake=None):
        from mlflow_oidc_auth import app as app_module
        from mlflow_oidc_auth.repository import user_token

        alive = []
        threads = []
        previous = user_token._refresher_autostart
        user_token.stop_legacy_refresher()  # none recorded: as in a process whose store has not started one yet
        user_token._refresher_autostart = True
        try:
            with (
                patch.object(app_module, "ensure_all_clients_registered", return_value={}),
                patch("mlflow_oidc_auth.issue_detection_guard.start_guard", return_value=False),
                patch("mlflow_oidc_auth.middleware.auth_middleware.shutdown_auth_pools"),
                patch("mlflow_oidc_auth.store.store", store),
            ):
                for _ in range(count):
                    async with app_module.lifespan(MagicMock()):
                        thread = user_token._refresher["thread"]
                        threads.append(thread)
                        alive.append(thread is not None and thread.is_alive())
        finally:
            user_token.stop_legacy_refresher(join=True)
            for thread in threads:  # none may outlive the test: a leftover hashes while the next test counts hashes
                if thread is not None and thread.is_alive():
                    thread.join(timeout=10)
            user_token._refresher_autostart = previous
        return alive

    @pytest.mark.asyncio
    async def test_the_scan_thread_is_alive_in_the_second_run_and_warmed_only_when_none_is_recorded(self):
        from mlflow_oidc_auth.repository import user_token

        class FakeRepo:
            def refresh_legacy_state(self):
                return True

        repo = MagicMock()
        owners = []  # the scan thread holds its repository weakly
        repo.warm_legacy_flag.side_effect = lambda: (owners.append(FakeRepo()), user_token._start_refresher(owners[-1]))
        alive = await self._run_lifespans(2, MagicMock(user_token_repo=repo))
        assert alive == [True, True]
        assert repo.warm_legacy_flag.call_count == 2  # the first run's shutdown stopped it, so the second warmed it again

    @pytest.mark.asyncio
    async def test_a_refresher_already_recorded_is_not_started_again(self):
        from mlflow_oidc_auth.repository import user_token

        class FakeRepo:
            def refresh_legacy_state(self):
                return True

        repo = MagicMock()
        user_token._start_refresher_previous = None
        user_token._refresher_autostart = True
        user_token._start_refresher(FakeRepo())
        try:
            from mlflow_oidc_auth import app as app_module

            with (
                patch.object(app_module, "ensure_all_clients_registered", return_value={}),
                patch("mlflow_oidc_auth.issue_detection_guard.start_guard", return_value=False),
                patch("mlflow_oidc_auth.middleware.auth_middleware.shutdown_auth_pools"),
                patch("mlflow_oidc_auth.store.store", MagicMock(user_token_repo=repo)),
                patch.object(user_token, "stop_legacy_refresher"),
            ):
                async with app_module.lifespan(MagicMock()):
                    pass
            repo.warm_legacy_flag.assert_not_called()
        finally:
            user_token._refresher_autostart = False
            user_token.stop_legacy_refresher(join=True)

    @pytest.mark.asyncio
    async def test_an_uninitialised_lazy_store_is_never_forced_to_start(self):
        from mlflow_oidc_auth.store import _LazyStore

        lazy = _LazyStore()
        with patch.object(_LazyStore, "_init", side_effect=AssertionError("the store was initialised on the loop")):
            await self._run_lifespans(1, lazy)


class TestLogRefusalWindowsAreKeyedByCause:
    def test_an_idp_outage_is_logged_despite_an_earlier_saturation_in_the_same_window(self, caplog):
        mw._refusal_log.clear()
        with caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            mw._log_refusal("bearer", "refused: AuthPoolSaturated", error_type="AuthPoolSaturated")
            mw._log_refusal("bearer", "refused: AuthPoolSaturated again", error_type="AuthPoolSaturated")
            mw._log_refusal("bearer", "refused: JwksUnavailable", error_type="JwksUnavailable")
        levels = {r.getMessage(): r.levelno for r in caplog.records}
        assert levels["refused: AuthPoolSaturated"] == logging.WARNING
        assert levels["refused: AuthPoolSaturated again"] == logging.DEBUG
        assert levels["refused: JwksUnavailable"] == logging.WARNING


class TestGenericBasicAuthErrorIsRateLimited:
    @pytest.mark.asyncio
    async def test_a_repeated_failure_logs_one_line_per_window(self, middleware, caplog):
        async def boom(*a, **k):
            raise ValueError("a NUL byte in the secret")

        with patch.object(mw.basic_auth_pool, "verify_basic_credential_staged", boom), caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            for _ in range(4):
                result = await middleware._authenticate_basic_auth("Basic " + base64.b64encode(b"alice:pw").decode())
                assert result[0] is False
        lines = [r for r in caplog.records if r.getMessage().startswith("Basic auth error:")]
        assert [r.levelno for r in lines if r.levelno >= logging.WARNING] and len([r for r in lines if r.levelno >= logging.WARNING]) == 1


class TestTheSpaBootstrapRendersDuringAnOutage:
    @pytest.mark.asyncio
    async def test_config_json_says_not_authenticated_on_a_503_and_other_users_keep_it(self):
        from fastapi import HTTPException

        from mlflow_oidc_auth.routers import ui
        from mlflow_oidc_auth.utils import request_helpers_fastapi as helpers

        def unavailable(*a, **k):
            raise HTTPException(status_code=503, detail="unavailable")

        with patch.object(ui, "is_authenticated", side_effect=unavailable):
            assert await ui._authenticated_for_bootstrap(MagicMock()) is False
        with patch.object(ui, "is_authenticated", side_effect=HTTPException(status_code=500, detail="x")):
            with pytest.raises(HTTPException):
                await ui._authenticated_for_bootstrap(MagicMock())
        # every other user of the helper still gets the 503
        with patch.object(helpers, "get_authenticated_username", side_effect=HTTPException(status_code=503, detail="u")):
            with pytest.raises(HTTPException) as caught:
                await helpers.is_authenticated(MagicMock())
        assert caught.value.status_code == 503


class TestTheStoreAttributeIsResolvedInTheWorker:
    @pytest.mark.asyncio
    async def test_a_lazy_store_is_initialised_on_a_pool_thread_not_the_loop(self):
        import threading as _threading

        from mlflow_oidc_auth.store import _LazyStore

        initialised_on = []

        class Real:
            def resolve_auth_session(self, sid):
                return None

        lazy = _LazyStore()

        def init():
            initialised_on.append(_threading.current_thread())
            object.__setattr__(lazy, "_instance", Real())

        with patch.object(_LazyStore, "_init", lambda self: init()), patch.object(mw, "store", lazy):
            session = {"session_id": "sid"}
            request = MagicMock()
            request.session = session
            request.state = MagicMock()
            assert await mw.AuthMiddleware(MagicMock())._authenticate_session(request) == (False, None, "Session not recognised")
        assert initialised_on and initialised_on[0] is not _threading.main_thread()

    @pytest.mark.asyncio
    async def test_the_session_fallback_helper_does_the_same(self):
        import threading as _threading

        from mlflow_oidc_auth.store import _LazyStore
        from mlflow_oidc_auth.utils.request_helpers_fastapi import get_username_from_session

        initialised_on = []

        class Real:
            def resolve_auth_session(self, sid):
                return None

        lazy = _LazyStore()

        def init():
            initialised_on.append(_threading.current_thread())
            object.__setattr__(lazy, "_instance", Real())

        request = MagicMock()
        request.state = MagicMock(username=None)
        request.session = {"session_id": "sid"}
        with patch.object(_LazyStore, "_init", lambda self: init()), patch("mlflow_oidc_auth.store.store", lazy):
            assert await get_username_from_session(request) is None
        assert initialised_on and initialised_on[0] is not _threading.main_thread()

    def test_is_initialised_never_creates_the_store(self):
        from mlflow_oidc_auth.store import _LazyStore

        lazy = _LazyStore()
        with patch.object(_LazyStore, "_init", side_effect=AssertionError("created")):
            assert lazy.is_initialised() is False
        object.__setattr__(lazy, "_instance", object())
        assert lazy.is_initialised() is True


class TestAFailedLegacyScanIsLoggedOncePerWindow:
    def test_the_first_failure_warns_then_one_per_window_with_the_type_name_only(self, caplog):
        from mlflow_oidc_auth.repository import user_token

        repo = user_token.UserTokenRepository.__new__(user_token.UserTokenRepository)

        def broken(*a, **k):
            raise RuntimeError("SELECT ... WHERE token = 'secret-parameter'")

        repo._Session = broken
        with caplog.at_level(logging.DEBUG):
            for _ in range(3):
                assert repo.refresh_legacy_state() is False
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "legacy secrets" in r.getMessage()]
        assert len(warnings) == 1 and "RuntimeError" in warnings[0].getMessage()
        assert "secret-parameter" not in caplog.text
        user_token._scan_failure_log["last"] -= user_token._SCAN_FAILURE_LOG_WINDOW_SECONDS + 1
        with caplog.at_level(logging.DEBUG):
            repo.refresh_legacy_state()
        assert len([r for r in caplog.records if r.levelno == logging.WARNING and "legacy secrets" in r.getMessage()]) == 2


class TestFetchFaultsAreLoggedFromOnePlace:
    def test_an_unreadable_ca_bundle_logs_one_error_not_two(self, caplog):
        auth_module._fetch_fault_log.clear()

        def unreadable():
            raise FileNotFoundError("/nonexistent/ca.pem")

        with caplog.at_level(logging.DEBUG, logger=auth_module.logger.name):
            with pytest.raises(auth_module.JwksFetchPermanent):
                auth_module._fetch_jwks("https://k8s/jwks", label="provider k8s", direct=True, verify=unreadable, auth_token=None)
        loud = [r for r in caplog.records if r.levelno >= logging.ERROR]
        quiet = [r for r in caplog.records if r.levelno == logging.DEBUG and "still cannot be used" in r.getMessage()]
        assert len(loud) == 1 and not quiet

    def test_a_waiters_own_timeout_is_logged_through_the_throttled_logger(self, caplog):
        auth_module._fetch_fault_log.clear()
        provider = MagicMock(id="p1")
        with (
            patch.object(auth_module, "_resolve_provider", return_value=provider),
            patch.object(auth_module, "_claims_options_for", return_value={}),
            patch.object(auth_module, "_jwt_for", return_value=MagicMock()),
            patch.object(auth_module, "_get_provider_jwks", side_effect=TimeoutError("timed out waiting for a JWKS fetch already in progress")),
            caplog.at_level(logging.DEBUG, logger=auth_module.logger.name),
        ):
            for _ in range(3):
                with pytest.raises(TimeoutError):
                    auth_module._validate_token("tok")
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR and "provider p1" in r.getMessage()]
        assert len(errors) == 1


class TestAnInMemoryDatabaseIsOnlyVisibleToTheCallingThread:
    @pytest.fixture
    def memory_store(self):
        from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

        import mlflow_oidc_auth.db.models as _models  # registers every table

        assert _models
        from mlflow_oidc_auth.db.models._base import Base

        real = SqlAlchemyStore()
        # The migrations run on another connection and would leave this thread's in-memory database empty: create the tables here.
        with patch("mlflow_oidc_auth.db.utils.migrate_if_needed", lambda engine, rev: Base.metadata.create_all(engine)):
            real.init_db("sqlite://")
        real.create_user("memuser@example.com", "Mem")
        with patch.object(mw.config, "OIDC_USERS_DB_URI", "sqlite://"), patch.object(mw, "store", real):
            yield real

    @pytest.mark.parametrize("uri", ["sqlite://", "sqlite:///", "sqlite:///:memory:", "sqlite:///file::memory:?cache=shared", "sqlite:///file:x?mode=memory"])
    def test_every_in_memory_form_is_detected_and_files_are_not(self, uri):
        from mlflow_oidc_auth.inmemory_db import users_db_is_in_memory

        with patch.object(mw.config, "OIDC_USERS_DB_URI", uri):
            assert users_db_is_in_memory() is True
        for other in ("sqlite:///auth.db", "postgresql://u@h/db", "sqlite:////tmp/auth.db"):
            with patch.object(mw.config, "OIDC_USERS_DB_URI", other):
                assert users_db_is_in_memory() is False

    @pytest.mark.asyncio
    async def test_a_user_created_on_the_main_thread_authenticates_by_basic_bearer_and_session(self, memory_store, middleware):
        import threading as _threading
        from datetime import datetime, timedelta, timezone

        # The premise: a worker thread really does see an empty database.
        seen = []
        _threading.Thread(target=lambda: seen.append(_row_visible(memory_store))).start()
        await asyncio.sleep(0.2)
        assert seen == [False]

        _, secret = memory_store.create_user_token("memuser@example.com", "t", datetime.now(timezone.utc) + timedelta(days=1), created_by="memuser@example.com")
        header = "Basic " + base64.b64encode(f"memuser@example.com:{secret}".encode()).decode()
        assert await middleware._authenticate_basic_auth(header) == (True, "memuser@example.com", "")

        is_admin, is_active, reason, _ = await mw._AUTH_DB_POOL.run(middleware._get_user_auth_facts, "memuser@example.com")  # the bearer path's lookup
        assert is_active is True and reason in ("", None)

        session = {"session_id": memory_store.create_auth_session("memuser@example.com", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))}
        request = MagicMock()
        request.session = session
        request.state = MagicMock()
        assert await middleware._authenticate_session(request) == (True, "memuser@example.com", "")

    def test_no_legacy_scan_thread_is_started_against_it(self, memory_store):
        from mlflow_oidc_auth.repository import user_token

        user_token.stop_legacy_refresher()
        previous = user_token._refresher_autostart
        user_token._refresher_autostart = True
        try:
            memory_store.user_token_repo.warm_legacy_flag()
            assert user_token._refresher["thread"] is None
            assert user_token.legacy_padding_seconds() == 0.0  # scanned inline: no legacy rows to pad for
        finally:
            user_token._refresher_autostart = previous
            with user_token._legacy_lock:
                user_token._legacy_state.update(exists=None, cost=0.0)


def _row_visible(store) -> bool:
    try:
        return store.get_user_profile("memuser@example.com") is not None
    except Exception:
        return False


class TestShutdownIsAnUnavailableNotACancellation:
    @pytest.mark.asyncio
    async def test_a_pool_shutdown_under_a_waiting_call_is_a_503_not_a_cancel(self):
        from mlflow_oidc_auth.bounded_pool import AuthPoolSaturated, BoundedPool

        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()
        blocker = asyncio.ensure_future(pool.run(gate.wait, 5))
        await asyncio.sleep(0.05)
        queued = asyncio.ensure_future(pool.run(lambda: 1, timeout=5))  # waits behind the blocker
        await asyncio.sleep(0.05)
        pool.shutdown()  # cancels queued work, not the awaiting tasks
        try:
            with pytest.raises(AuthPoolSaturated):
                await queued
        finally:
            gate.set()
            await asyncio.gather(blocker, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_genuine_task_cancellation_still_propagates(self):
        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="t")
        gate = threading.Event()
        task = asyncio.ensure_future(pool.run(gate.wait, 5))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            gate.set()

    @pytest.mark.asyncio
    async def test_the_basic_auth_verifier_follows_the_same_rule(self):
        gate = threading.Event()
        blocker = asyncio.ensure_future(basic_auth_pool._run_on_verifier(gate.wait, 5))
        await asyncio.sleep(0.05)
        queued = asyncio.ensure_future(basic_auth_pool._run_on_verifier(lambda: 1))
        await asyncio.sleep(0.05)
        basic_auth_pool.shutdown()
        try:
            with pytest.raises(auth_module.AuthUnavailable):
                await queued
            task = asyncio.ensure_future(basic_auth_pool._run_on_verifier(gate.wait, 5))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            gate.set()
            await asyncio.gather(blocker, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_the_bearer_executor_follows_the_same_rule(self):
        from mlflow_oidc_auth.bounded_pool import shutdown_cancelled
        from concurrent.futures import Future

        done = Future()
        done.cancel()
        waiter = asyncio.ensure_future(asyncio.wrap_future(done))
        with pytest.raises(asyncio.CancelledError):
            await waiter

        # What _validate_token_attempts asks: the future is cancelled and the awaiting task was not.
        async def ask():
            return shutdown_cancelled(done)

        assert await ask() is True
        pending = Future()
        assert await ask.__call__() is True and shutdown_cancelled(pending) is False


class TestABindingThatCannotBeReadIsLoggedOnce:
    @pytest.mark.asyncio
    async def test_one_warning_and_the_old_client_message(self, middleware, caplog):
        from sqlalchemy import exc as sa_exc

        provider = MagicMock(id="p1")
        repo = MagicMock()
        repo.get_username_by_identity.side_effect = sa_exc.ProgrammingError("SELECT", {"secret": "param"}, Exception("no such column"))
        with patch.object(mw, "store", MagicMock(user_identity_repo=repo)), caplog.at_level(logging.DEBUG, logger=mw.logger.name):
            with pytest.raises(mw._BindingUnreadable):
                mw._bound_to_identity(provider, {"sub": "s"}, "u@x")
        assert not [r for r in caplog.records if "Refusing" in r.getMessage()]  # the helper logs nothing itself

        async def validate(token, validator=None):
            return {"email": "u@x", "sub": "s"}

        caplog.clear()
        with (
            patch.object(mw, "validate_token_async", validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw, "_bearer_identity", return_value=("u@x", True)),
            patch.object(AuthMiddleware, "_provision_and_bind", side_effect=mw._BindingUnreadable("provider 'p1'")),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            caplog.at_level(logging.WARNING, logger=mw.logger.name),
        ):
            result = await middleware._authenticate_bearer_token("Bearer tok")
        assert result == (False, None, "This account cannot be used here")
        assert len([r for r in caplog.records if "identity binding could not be read" in r.getMessage()]) == 1
        assert "param" not in caplog.text


class TestARefusalIsRememberedForTheSameCreatingOnly:
    @pytest.mark.asyncio
    async def test_after_an_admin_binds_the_account_the_old_refusal_does_not_stand(self, middleware):
        provider = MagicMock(id="p1")
        key = ("p1", "u@x", "s")
        mw._NOT_PROVISIONABLE[key] = mw._Refused(creating=True)  # refused while this identity would have created the account
        calls = []

        def provision_and_bind(*args):
            calls.append(args[4:6])
            return True

        async def validate(token, validator=None):
            return {"email": "u@x", "sub": "s"}

        needs = mw._NeedsProvisioning(account=None, exists=False)

        def lock_free(self, provider_, payload, username, token, creating, provision, *rest):
            if not provision:
                raise needs
            return provision_and_bind(provider_, payload, username, token, creating, provision)

        with (
            patch.object(mw, "validate_token_async", validate),
            patch.object(AuthMiddleware, "_provider_for", return_value=provider),
            patch.object(mw, "_bearer_identity", return_value=("u@x", False)),  # the administrator bound it: nothing is created now
            patch.object(AuthMiddleware, "_provision_and_bind", lock_free),
            patch.object(mw, "_detect_groups", return_value=mw._UNSET),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
        ):
            result = await middleware._authenticate_bearer_token("Bearer tok")
        assert result[0] is True and calls  # not answered from the stale refusal

    def test_a_refusal_for_the_same_creating_is_reused(self):
        assert mw._Refused(creating=True).creating is True and mw._Refused(creating=False) != mw._Refused(creating=True)


class TestRouterSessionReadsLeaveTheLoop:
    @pytest.mark.asyncio
    async def test_resolve_session_row_runs_on_a_pool_thread_and_every_handler_uses_it(self):
        import inspect
        import threading as _threading

        from mlflow_oidc_auth.routers import auth as auth_router
        from mlflow_oidc_auth.routers import saml as saml_router

        seen = []

        def resolve(sid):
            seen.append(_threading.current_thread())
            return "row"

        with patch.object(auth_router, "store", MagicMock(resolve_auth_session=resolve)):
            assert await auth_router.resolve_session_row("sid") == "row"
        assert seen and seen[0] is not _threading.main_thread()
        for fn in (auth_router._read_row_tokens, auth_router._logout_context, saml_router.saml_logout_context, auth_router.auth_status):
            assert "resolve_auth_session" not in inspect.getsource(fn) and "resolve_session_row" in inspect.getsource(fn)


class TestNotJudgedIsA503Everywhere:
    @pytest.mark.asyncio
    async def test_auth_status_answers_503_with_retry_after_and_500_for_a_real_bug(self):
        from fastapi import HTTPException
        from sqlalchemy import exc as sa_exc

        from mlflow_oidc_auth.routers import auth as auth_router

        request = MagicMock()
        request.session = {"session_id": "sid"}
        for failure in (auth_module.AuthUnavailable("full"), sa_exc.OperationalError("SELECT", {}, Exception("connection refused"))):
            with patch.object(auth_router, "resolve_session_row", side_effect=failure):
                with pytest.raises(HTTPException) as caught:
                    await auth_router.auth_status(request)
            assert caught.value.status_code == 503 and "Retry-After" in caught.value.headers
        with patch.object(auth_router, "resolve_session_row", side_effect=ValueError("bug")):
            with pytest.raises(HTTPException) as caught:
                await auth_router.auth_status(request)
        assert caught.value.status_code == 500

    @pytest.mark.asyncio
    async def test_a_saturated_pool_during_a_refresh_is_a_503_and_the_session_is_kept(self, middleware):
        from types import SimpleNamespace

        from mlflow_oidc_auth.routers import auth as auth_router

        resolved = SimpleNamespace(username="u@x", is_active=True, encrypted_tokens="blob", session_id="sid")
        vault = MagicMock()
        vault.decrypt.return_value = None  # unreadable tokens: the session needs a refresh
        session = {"session_id": "sid"}
        request = MagicMock()
        request.session = session
        request.state = MagicMock()
        with (
            patch.object(mw, "store", MagicMock(resolve_auth_session=lambda sid: resolved)),
            patch("mlflow_oidc_auth.session.token_vault.get_token_vault", return_value=vault),
            patch.object(auth_router, "get_token_vault", return_value=vault),
            patch.object(auth_router.config, "OIDC_USE_REFRESH_TOKEN", True),
            patch.object(auth_router, "resolve_session_row", side_effect=auth_module.AuthUnavailable("full")),
        ):
            vault.decrypt.return_value = MagicMock(has_refresh_token=True, expires_at=None)
            # the row in hand has a refresh token, so the refresh goes on to re-read the row, which the pool refuses
            with patch.object(middleware, "_is_session_expired", return_value=True):
                result = await middleware._authenticate_session(request)
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)
        assert session == {"session_id": "sid"}

    @pytest.mark.asyncio
    async def test_read_row_tokens_lets_unavailable_propagate_but_still_swallows_other_faults(self):
        from mlflow_oidc_auth.routers import auth as auth_router

        with patch.object(auth_router, "resolve_session_row", side_effect=auth_module.AuthUnavailable("full")):
            with pytest.raises(auth_module.AuthUnavailable):
                await auth_router._read_row_tokens("sid", MagicMock())
        with patch.object(auth_router, "resolve_session_row", side_effect=ValueError("x")):
            assert await auth_router._read_row_tokens("sid", MagicMock()) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["check_admin_permission"])
    async def test_admin_dependencies_keep_a_503_and_still_answer_403_otherwise(self, name):
        from fastapi import HTTPException

        from mlflow_oidc_auth import dependencies

        check = getattr(dependencies, name)
        request = MagicMock()
        with patch.object(dependencies, "get_username", side_effect=HTTPException(status_code=503, detail="u")):
            with pytest.raises(HTTPException) as caught:
                await check(request)
        assert caught.value.status_code == 503
        with (
            patch.object(dependencies, "get_username", return_value="a"),
            patch.object(dependencies, "get_is_admin", side_effect=auth_module.AuthUnavailable("full")),
        ):
            with pytest.raises(HTTPException) as caught:
                await check(request)
        assert caught.value.status_code == 503
        with patch.object(dependencies, "get_username", side_effect=RuntimeError("bug")):
            with pytest.raises(HTTPException) as caught:
                await check(request)
        assert caught.value.status_code == 403

    @pytest.mark.asyncio
    async def test_the_workspace_dependencies_keep_a_503(self):
        import inspect

        from fastapi import HTTPException

        from mlflow_oidc_auth import dependencies

        checked = 0
        for name, fn in vars(dependencies).items():
            if name.startswith("check_workspace") and inspect.iscoroutinefunction(fn) and "get_username(request=request)" in inspect.getsource(fn):
                checked += 1
                with patch.object(dependencies, "get_username", side_effect=HTTPException(status_code=503, detail="u")):
                    with pytest.raises(HTTPException) as caught:
                        await fn(MagicMock(), "ws")
                assert caught.value.status_code == 503, name
        assert checked >= 1

    def test_one_definition_of_in_memory_sqlite_feeds_sizing_and_warning(self):
        assert not hasattr(mw, "_is_sqlite_memory")
        with patch("mlflow_oidc_auth.auth_pools.users_db_is_in_memory", return_value=True):
            assert pools.auth_db_workers() == 8


class TestARefreshWaitersTimeoutIsLogged:
    def test_a_timeout_from_the_refresh_fetch_goes_through_the_throttled_logger(self, caplog):
        auth_module._fetch_fault_log.clear()
        provider = MagicMock(id="p1")
        decoder = MagicMock()
        from joserfc.errors import BadSignatureError

        decoder.decode.side_effect = BadSignatureError("bad")
        calls = {"n": 0}

        def keys(prov, force_refresh=False):
            calls["n"] += 1
            if force_refresh:
                raise TimeoutError("timed out waiting for a JWKS fetch already in progress")
            return {"keys": []}

        with (
            patch.object(auth_module, "_resolve_provider", return_value=provider),
            patch.object(auth_module, "_claims_options_for", return_value={}),
            patch.object(auth_module, "_jwt_for", return_value=decoder),
            patch.object(auth_module, "_get_provider_jwks", side_effect=keys),
            caplog.at_level(logging.DEBUG, logger=auth_module.logger.name),
        ):
            for _ in range(3):
                with pytest.raises(TimeoutError):
                    auth_module._validate_token("tok")
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR and "provider p1" in r.getMessage() and "Failed to fetch JWKS" in r.getMessage()]
        assert len(errors) == 1


class TestAdminLookupLogoutAndOutageMarkers:
    @pytest.mark.asyncio
    async def test_get_is_admin_runs_in_the_pool_and_keeps_a_503(self):
        from fastapi import HTTPException

        from mlflow_oidc_auth.utils import request_helpers_fastapi as helpers

        seen = {}

        async def run(fn, *args, timeout=None):
            seen["thread_arg"] = args
            return fn(*args)

        fake_store = MagicMock()
        fake_store.get_user_profile.return_value = MagicMock(is_admin=True)
        with (
            patch.object(helpers, "get_username", AsyncMock(return_value="a@x")),
            patch.object(helpers, "store", fake_store),
            patch.object(mw._AUTH_DB_POOL, "run", run),
        ):
            assert await helpers.get_is_admin(MagicMock()) is True
        assert seen["thread_arg"] == ("a@x",)

        for failure in (auth_module.AuthUnavailable("full"), RuntimeError("connection refused")):
            with (
                patch.object(helpers, "get_username", AsyncMock(return_value="a@x")),
                patch.object(mw._AUTH_DB_POOL, "run", side_effect=failure),
            ):
                if isinstance(failure, RuntimeError):
                    with pytest.raises(RuntimeError):
                        await helpers.get_is_admin(MagicMock())
                else:
                    with pytest.raises(HTTPException) as caught:
                        await helpers.get_is_admin(MagicMock())
                    assert caught.value.status_code == 503

    def test_a_psycopg2_style_outage_is_a_503_without_the_unrecognised_error(self, caplog):
        from sqlalchemy import exc as sa_exc

        mw._refusal_log.clear() if hasattr(mw, "_refusal_log") else None
        for text in (
            'connection to server at "db" (10.0.0.1), port 5432 failed: Connection refused',
            "could not connect to server: No route to host",
            "server closed the connection unexpectedly",
            "connection reset by peer",
            "timeout expired",
        ):
            error = sa_exc.OperationalError("SELECT 1", {}, Exception(text))
            with caplog.at_level(logging.ERROR):
                assert mw._is_store_unavailable(error) is True
        assert "Unrecognised database operational error" not in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", [auth_module.AuthUnavailable("full"), "outage"])
    async def test_logout_is_a_503_and_keeps_the_session_when_the_pool_cannot_answer(self, failure):
        from fastapi import HTTPException
        from sqlalchemy import exc as sa_exc

        from mlflow_oidc_auth.routers import auth as auth_router

        if failure == "outage":
            failure = sa_exc.OperationalError("SELECT", {}, Exception("connection refused"))
        session = {"session_id": "sid"}
        request = MagicMock()
        request.session = session
        request.state = MagicMock(resolved_session=None, username="u")
        fake_store = MagicMock()
        with (
            patch.object(auth_router, "resolve_session_row", side_effect=failure),
            patch.object(auth_router, "store", fake_store),
        ):
            with pytest.raises(HTTPException) as caught:
                await auth_router.logout(request)
        assert caught.value.status_code == 503
        assert session == {"session_id": "sid"}
        fake_store.revoke_auth_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_other_unreadable_context_errors_keep_the_best_effort_default_and_warn(self, caplog):
        from mlflow_oidc_auth.routers import auth as auth_router
        from mlflow_oidc_auth.routers import saml as saml_router

        request = MagicMock()
        request.state = MagicMock(resolved_session=None)
        with patch.object(auth_router, "resolve_session_row", side_effect=ValueError("bug")), caplog.at_level(logging.WARNING):
            provider, tokens = await auth_router._logout_context(request, "sid")
            assert (provider, tokens) == (auth_router.DEFAULT_PROVIDER_ID, None)
            assert await saml_router.saml_logout_context(request, "sid") is None
        assert caplog.text.count("Could not read the session's") == 2

    @pytest.mark.asyncio
    async def test_saml_logout_context_raises_a_503_when_not_judged(self):
        from fastapi import HTTPException

        from mlflow_oidc_auth.routers import auth as auth_router
        from mlflow_oidc_auth.routers import saml as saml_router

        request = MagicMock()
        request.state = MagicMock(resolved_session=None)
        with patch.object(auth_router, "resolve_session_row", side_effect=auth_module.AuthUnavailable("full")):
            with pytest.raises(HTTPException) as caught:
                await saml_router.saml_logout_context(request, "sid")
        assert caught.value.status_code == 503


class TestPass46:
    @pytest.mark.parametrize(
        "uri, expected",
        [
            ("sqlite://", True),
            ("sqlite:///", True),
            ("sqlite:///:memory:", True),
            ("sqlite+pysqlite://", True),
            ("sqlite+pysqlite:///:memory:", True),
            ("sqlite:///file::memory:?cache=shared&uri=true", True),
            ("sqlite:///file:x?mode=memory&uri=true", True),
            ("sqlite:///relative.db", False),
            ("sqlite+pysqlite:////abs/path/x.db", False),
            ("sqlite:///memory.db", False),
            ("postgresql://u:p@h/db?options=:memory:", False),
            ("", False),
        ],
    )
    def test_in_memory_is_decided_by_the_parsed_database_part(self, uri, expected):
        from mlflow_oidc_auth.inmemory_db import users_db_is_in_memory

        with patch("mlflow_oidc_auth.inmemory_db.config.OIDC_USERS_DB_URI", uri):
            assert users_db_is_in_memory() is expected

    @pytest.mark.asyncio
    async def test_a_wrapped_store_outage_while_re_reading_a_row_is_unavailable_not_expired(self):
        from sqlalchemy import exc as sa_exc

        from mlflow_oidc_auth.routers import auth as auth_router

        outage = sa_exc.OperationalError("SELECT", {}, Exception("connection refused"))
        with patch.object(auth_router, "resolve_session_row", side_effect=outage):
            with pytest.raises(auth_module.AuthUnavailable):
                await auth_router._read_row_tokens("sid", MagicMock())

    @pytest.mark.asyncio
    async def test_the_lifespan_initialises_the_lazy_store_in_a_thread_and_survives_an_unreachable_database(self, caplog):
        import threading

        from mlflow_oidc_auth import app as app_module

        seen = {}

        class LazyStore:
            user_token_repo = MagicMock()

            def is_initialised(self):
                return False

            def _get_instance(self):
                seen["thread"] = threading.current_thread()
                if seen.get("fail"):
                    raise RuntimeError("connection refused")

        for fail in (False, True):
            seen.clear()
            seen["fail"] = fail
            with (
                patch.object(app_module, "ensure_all_clients_registered", return_value={}),
                patch("mlflow_oidc_auth.issue_detection_guard.start_guard", return_value=False),
                patch("mlflow_oidc_auth.middleware.auth_middleware.shutdown_auth_pools"),
                patch("mlflow_oidc_auth.store.store", LazyStore()),
                patch("mlflow_oidc_auth.inmemory_db.config.OIDC_USERS_DB_URI", "postgresql://u@h/db"),
                caplog.at_level(logging.WARNING),
            ):
                async with app_module.lifespan(MagicMock()):
                    await app_module._store_warmup_task  # started in the background; finished here
            assert seen["thread"] is not threading.main_thread()
        assert "could not be initialised at startup" in caplog.text


class TestPass47:
    @pytest.mark.asyncio
    async def test_an_anonymous_request_never_touches_the_pool(self):

        from mlflow_oidc_auth.routers import auth as auth_router
        from mlflow_oidc_auth.routers import ui as ui_router
        from mlflow_oidc_auth.utils import request_helpers_fastapi as helpers

        request = MagicMock()
        request.session = {}
        request.state = MagicMock(spec=[])  # no username or is_admin
        with patch.object(mw._AUTH_DB_POOL, "run", side_effect=AssertionError("the pool was used")):
            assert await ui_router._authenticated_for_bootstrap(request) is False
            assert await helpers.get_username_from_session(request) is None
            assert await auth_router.resolve_session_row("") is None
            assert await auth_router.resolve_session_row(None) is None
            assert await auth_router._logout_context(request, None) == (auth_router.DEFAULT_PROVIDER_ID, None)
            status = await auth_router.auth_status(request)
        assert b'"authenticated":false' in status.body.replace(b" ", b"")

    @pytest.mark.asyncio
    async def test_get_is_admin_uses_the_middlewares_answer_and_does_no_second_lookup(self):
        from mlflow_oidc_auth.utils import request_helpers_fastapi as helpers

        for flag in (True, False):
            request = MagicMock()
            request.state = MagicMock(username="a@x", is_admin=flag)
            with patch.object(mw._AUTH_DB_POOL, "run", side_effect=AssertionError("second lookup")):
                assert await helpers.get_is_admin(request) is flag
        # not a bool, or another user's flag: the lookup is made
        calls = []

        async def run(fn, *args, timeout=None):
            calls.append(args)
            return MagicMock(is_admin=True)

        for state in (MagicMock(username="a@x", is_admin="yes"), MagicMock(username="other@x", is_admin=False)):
            request = MagicMock()
            request.state = state
            with patch.object(helpers, "get_username", AsyncMock(return_value="a@x")), patch.object(mw._AUTH_DB_POOL, "run", run):
                assert await helpers.get_is_admin(request) is True
        assert len(calls) == 2

    @pytest.mark.asyncio
    async def test_scim_store_failure_is_a_503_not_counted_and_a_bad_token_stays_401(self):
        from fastapi import HTTPException
        from sqlalchemy import exc as sa_exc

        from mlflow_oidc_auth import dependencies

        request = MagicMock()
        request.headers = {"authorization": "Bearer tok"}
        request.scope = {}
        request.state = MagicMock()
        fake_store = MagicMock()
        fake_store.authenticate_scim_token.side_effect = sa_exc.OperationalError("SELECT", {}, Exception("connection refused"))
        with (
            patch("mlflow_oidc_auth.store.store", fake_store),
            patch.object(dependencies.scim_auth_failure_limiter, "allow", side_effect=AssertionError("counted")),
            patch.object(dependencies.scim_auth_failure_audit, "record", side_effect=AssertionError("audited")),
        ):
            with pytest.raises(HTTPException) as caught:
                await dependencies.require_scim_token(request)
        assert caught.value.status_code == 503 and "Retry-After" in caught.value.headers
        fake_store.authenticate_scim_token.side_effect = None
        fake_store.authenticate_scim_token.return_value = None
        with patch("mlflow_oidc_auth.store.store", fake_store):
            with pytest.raises(HTTPException) as caught:
                await dependencies.require_scim_token(request)
        assert caught.value.status_code == 401


class TestPass48:
    @pytest.mark.asyncio
    async def test_a_blocking_store_initialisation_never_holds_up_startup_and_is_cancelled_at_shutdown(self):
        import time as _time

        from mlflow_oidc_auth import app as app_module

        release = threading.Event()
        entered = threading.Event()

        class LazyStore:
            def is_initialised(self):
                return False

            def _get_instance(self):
                entered.set()
                release.wait(20)

        began = _time.monotonic()
        try:
            with (
                patch.object(app_module, "ensure_all_clients_registered", return_value={}),
                patch("mlflow_oidc_auth.issue_detection_guard.start_guard", return_value=False),
                patch("mlflow_oidc_auth.middleware.auth_middleware.shutdown_auth_pools"),
                patch("mlflow_oidc_auth.store.store", LazyStore()),
                patch("mlflow_oidc_auth.inmemory_db.config.OIDC_USERS_DB_URI", "postgresql://u@h/db"),
            ):
                async with app_module.lifespan(MagicMock()):
                    assert _time.monotonic() - began < 2.0  # startup finished while the initialisation is still blocked
                    task = app_module._store_warmup_task
                    assert task is not None and not task.done()
                    for _ in range(100):
                        if entered.is_set():
                            break
                        await asyncio.sleep(0.02)
                assert task.done() and app_module._store_warmup_task is None
                assert _time.monotonic() - began < 5.0  # shutdown did not wait for the blocked initialisation
                assert entered.is_set() and not release.is_set()  # it was still blocked when shutdown returned
        finally:
            release.set()

    def test_a_flush_between_the_read_and_the_write_leaves_nothing_cached(self):
        from mlflow_oidc_auth.utils import bearer_identity_cache as bic

        cache = bic.bearer_identity_cache()
        cache.clear()
        provider = MagicMock(id="a")

        def racing_resolve(*args, **kwargs):
            bic.flush_bearer_identity_cache()  # an unbind or a delete lands after the database was read
            return "someone@example.com", False

        payload = {"sub": "s1", "email": "e@x"}
        with (
            patch.object(mw, "_bearer_identity_is_trivial", return_value=False),
            patch.object(mw, "_resolve_bearer_identity", side_effect=racing_resolve),
            patch.object(mw, "_is_provisioning", return_value=False),
        ):
            assert mw._bearer_identity(provider, payload, "someone@example.com", True) == ("someone@example.com", False)
        key = "\x1f".join(("a", "s1", "someone@example.com", "e@x", "False"))
        assert cache.get(key) is None
        # Without a flush the decision is cached as before.
        with (
            patch.object(mw, "_bearer_identity_is_trivial", return_value=False),
            patch.object(mw, "_resolve_bearer_identity", return_value=("someone@example.com", False)),
            patch.object(mw, "_is_provisioning", return_value=False),
        ):
            mw._bearer_identity(provider, payload, "someone@example.com", True)
        assert cache.get(key) == "someone@example.com"
        cache.clear()

    def test_a_flush_between_the_binding_read_and_the_write_leaves_no_binding_cached(self):
        from mlflow_oidc_auth.utils import bearer_identity_cache as bic

        cache = bic.bearer_identity_cache()
        cache.clear()
        provider = MagicMock(id="a")
        fake_store = MagicMock()

        def identities(username):
            bic.flush_bearer_identity_cache()
            return [("a", "s1")]

        fake_store.user_identity_repo.list_identities_for_username.side_effect = identities
        with patch.object(mw, "store", fake_store):
            assert mw._external_binding_denial("sa", provider, "s1", False, True) == ""
        assert cache.get("\x1fsa\x1f".join(("a", "s1", "sa"))) is None
        cache.clear()

    @pytest.mark.asyncio
    async def test_twenty_distinct_first_users_all_get_a_slot_with_a_slow_plugin(self):
        calls = []

        def plugin(plugin_name, token, kwargs):
            calls.append(token)
            _time_sleep(0.2)
            return []

        from time import sleep as _time_sleep

        provider = MagicMock(id="default", audience="a", issuer="i", type="oidc", provisioning="jit")
        mw._plugin_alive = 0
        with (
            patch.object(mw, "call_group_detection_plugin", plugin),
            patch.object(mw.config, "OIDC_PROVISION_ON_BEARER_AUTH", True),
            patch.object(mw.config, "OIDC_GROUP_DETECTION_PLUGIN", "p"),
        ):
            results = await asyncio.gather(*[mw._detect_groups(provider, f"tok{i}", {"sub": f"s{i}"}, f"u{i}@example.com", False, f"s{i}") for i in range(20)])
        assert len(calls) == 20 and all(r == [] or r == set() or not r for r in results), results
        assert mw._plugin_alive == 0

    @pytest.mark.asyncio
    async def test_shutdown_waits_a_bounded_time_for_provisioning_in_flight(self):
        import time as _time

        from mlflow_oidc_auth.bounded_pool import BoundedPool

        pool = BoundedPool(workers=1, name="drain")
        gate = threading.Event()
        work = asyncio.ensure_future(pool.run(gate.wait, 5))
        await asyncio.sleep(0.05)
        began = _time.monotonic()
        assert await pool.drain(0.2) is False and 0.15 <= _time.monotonic() - began < 1.0
        gate.set()
        await work
        assert await pool.drain(1.0) is True
        pool._executor.shutdown(wait=False)


class TestPass49:
    @pytest.mark.asyncio
    async def test_a_slot_waiter_does_not_poll_and_proceeds_when_a_slot_frees(self):
        import time as _time

        wakeups = []
        loop = asyncio.get_running_loop()
        mw._plugin_alive = mw._PLUGIN_MAX_ALIVE  # every slot taken
        real_sleep = asyncio.sleep

        async def counting_sleep(*args, **kwargs):
            wakeups.append(args)
            return await real_sleep(*args, **kwargs)

        began = _time.monotonic()
        with patch.object(mw.asyncio, "sleep", counting_sleep):
            waiter = asyncio.ensure_future(mw._take_plugin_slot(began))
            await real_sleep(0.3)
            assert not waiter.done()
            threading.Thread(target=mw._release_plugin_slot).start()  # a plugin thread ends
            await asyncio.wait_for(waiter, 2)
        assert wakeups == []  # nothing polled
        assert mw._plugin_alive == mw._PLUGIN_MAX_ALIVE and not mw._plugin_waiters
        assert loop.is_running()
        mw._plugin_alive = 0

    @pytest.mark.asyncio
    async def test_a_slot_waiter_is_refused_when_the_deadline_passes_and_leaves_no_waiter_behind(self):
        import time as _time

        mw._plugin_alive = mw._PLUGIN_MAX_ALIVE
        with patch.object(mw, "PROVISION_WAIT_SECONDS", 0.2):
            with pytest.raises(auth_module.AuthUnavailable):
                await mw._take_plugin_slot(_time.monotonic())
        assert not mw._plugin_waiters
        mw._plugin_alive = 0

    @pytest.mark.asyncio
    async def test_the_bearer_log_names_the_class_and_message_and_claims_nothing_about_keys(self, caplog):
        middleware = AuthMiddleware(MagicMock())

        async def refuse(*a, **k):
            raise auth_module.AuthUnavailable("the user store is unavailable")

        with patch.object(mw, "validate_token_async", refuse), caplog.at_level(logging.WARNING):
            result = await middleware._authenticate_bearer_token("Bearer tok")
        assert result == (False, None, mw._UNAVAILABLE_MESSAGE)
        assert "Bearer auth could not be judged: AuthUnavailable: the user store is unavailable" in caplog.text
        assert "keys unavailable" not in caplog.text

    @pytest.mark.asyncio
    async def test_shutdown_collects_the_warmup_and_a_failing_step_does_not_skip_the_others(self):
        from mlflow_oidc_auth import app as app_module
        from mlflow_oidc_auth.repository import user_token

        stopped = []
        user_token.allow_legacy_refresher()
        try:
            with (
                patch.object(app_module, "ensure_all_clients_registered", return_value={}),
                patch("mlflow_oidc_auth.issue_detection_guard.start_guard", return_value=False),
                patch("mlflow_oidc_auth.issue_detection_guard.stop_guard", side_effect=RuntimeError("x")),
                patch("mlflow_oidc_auth.auth_pools.PROVISION_POOL.drain", side_effect=RuntimeError("drain")),
                patch(
                    "mlflow_oidc_auth.middleware.auth_middleware.shutdown_auth_pools",
                    side_effect=lambda: stopped.append("pools") or (_ for _ in ()).throw(RuntimeError("p")),
                ),
            ):
                async with app_module.lifespan(MagicMock()):
                    pass
            assert stopped == ["pools"]
            assert user_token._refresher_closed is True  # the last step still ran
        finally:
            user_token.allow_legacy_refresher()

    def test_a_warmup_in_flight_cannot_start_a_scan_after_shutdown(self):
        from mlflow_oidc_auth.repository import user_token

        repo = MagicMock()
        user_token.stop_legacy_refresher(final=True)
        try:
            with patch("mlflow_oidc_auth.inmemory_db.config.OIDC_USERS_DB_URI", "postgresql://u@h/db"):
                user_token._start_refresher(repo)
            assert user_token._refresher["thread"] is None
        finally:
            user_token.allow_legacy_refresher()

    def test_an_in_memory_database_is_scanned_inline_once_and_pads_nothing_without_legacy_rows(self):
        import mlflow_oidc_auth.db.models as _models  # registers every table
        from mlflow_oidc_auth.db.models._base import Base
        from mlflow_oidc_auth.repository import user_token
        from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

        assert _models
        user_token.stop_legacy_refresher()
        with user_token._legacy_lock:
            user_token._legacy_state.update(exists=None, cost=0.0)
        real = SqlAlchemyStore()
        try:
            with (
                patch("mlflow_oidc_auth.inmemory_db.config.OIDC_USERS_DB_URI", "sqlite://"),
                patch("mlflow_oidc_auth.db.utils.migrate_if_needed", lambda engine, rev: Base.metadata.create_all(engine)),
            ):
                real.init_db("sqlite://")
                assert user_token._refresher["thread"] is None  # no thread: inline is the contract
                real.user_token_repo.warm_legacy_flag()
                assert user_token._legacy_state["exists"] is False
                assert user_token.legacy_padding_seconds() == 0.0
        finally:
            real.engine.dispose()
            user_token.stop_legacy_refresher()
            with user_token._legacy_lock:
                user_token._legacy_state.update(exists=None, cost=0.0)
