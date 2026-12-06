"""Concurrent JWKS cache misses share one IdP fetch (issue #244).

Before: the cache lock was held only to read, and the fetch ran outside it, so N requests
arriving after the TTL expired sent N discovery+JWKS requests to the IdP, and N bad-signature
retries sent N more. Now one fetch is in flight per cache key and the rest wait for its result.
A failed fetch is raised to every waiter and cached nowhere.

Ordering is driven by events and barriers, never by sleeps or timing bounds, so the tests do not
depend on how fast the machine is.
"""

import asyncio
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import requests
from cachetools import TTLCache

from mlflow_oidc_auth import auth

N = 12
WAIT = 20  # seconds: only a ceiling so a bug fails the test instead of hanging it
URL = "https://idp.example.com/.well-known/openid-configuration"
JWKS = {"keys": [{"kid": "k1"}]}


class FakeIdP:
    """Counts fetches. While ``gate`` is cleared a fetch blocks; ``entered`` is set once one has begun."""

    def __init__(self, fail=False, gated=False):
        self.fail = fail
        self.calls = 0
        self.version = 0
        self.snapshot = 0
        self.gate = threading.Event()
        if not gated:
            self.gate.set()
        self.entered = threading.Event()
        self._lock = threading.Lock()

    def get(self, url, **kwargs):
        with self._lock:
            self.calls += 1
            if url == URL:
                self.snapshot = self.version  # the key set as of when this fetch began
        self.entered.set()
        assert self.gate.wait(WAIT)
        if self.fail:
            raise requests.exceptions.ConnectionError("idp down")
        response = MagicMock()
        response.json.return_value = {"jwks_uri": "https://idp.example.com/jwks"} if url == URL else {"keys": [{"kid": f"v{self.snapshot}"}]}
        return response


class WaiterSpy:
    """Counts callers that have reached a wait, so a test can release a gated fetch once they all have."""

    def __init__(self):
        self.count = 0
        self.reached = threading.Condition()
        self._real = auth._await_jwks_flight

    def __call__(self, flight, ignore_error=False, **kwargs):
        with self.reached:
            self.count += 1
            self.reached.notify_all()
        return self._real(flight, ignore_error, **kwargs)

    def wait_for(self, n):
        with self.reached:
            assert self.reached.wait_for(lambda: self.count >= n, WAIT)


@pytest.fixture(autouse=True)
def _clean_flight_state():
    auth._jwks_flights.clear()
    auth._jwks_history.clear()
    yield
    auth._jwks_flights.clear()
    auth._jwks_history.clear()


@pytest.fixture
def cache():
    return TTLCache(maxsize=4, ttl=300), threading.Lock()


def _load(cache, lock, force_refresh=False, scope="test"):
    return auth._load_jwks(URL, cache=cache, lock=lock, cache_key="k", force_refresh=force_refresh, label="test", scope=scope)


def _start(fn, n=N):
    """Run ``fn`` on ``n`` threads released together; returns ``(join, results, errors)``."""
    barrier = threading.Barrier(n)
    results, errors = [], []

    def worker():
        barrier.wait(WAIT)
        try:
            results.append(fn())
        except BaseException as e:  # noqa: BLE001 - collected for the assertion
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()

    def join():
        for t in threads:
            t.join(WAIT)
            assert not t.is_alive()
        return results, errors

    return join


def _burst(idp, fn, waiters=N - 1):
    """Gate the IdP, start N callers, release the fetch once ``waiters`` of them are waiting on it."""
    idp.gate.clear()
    spy = WaiterSpy()
    with patch.object(auth, "_await_jwks_flight", spy):
        join = _start(fn)
        assert idp.entered.wait(WAIT)
        spy.wait_for(waiters)
        idp.gate.set()
        return join()


def test_concurrent_misses_fetch_once(cache):
    idp = FakeIdP(gated=True)
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _burst(idp, lambda: _load(*cache))
    assert not errors
    assert all(r == {"keys": [{"kid": "v0"}]} for r in results) and len(results) == N
    assert idp.calls == 2  # one discovery + one JWKS, not 2 * N
    assert not auth._jwks_flights


def test_a_burst_of_refreshes_shares_exactly_one_fetch(cache):
    idp = FakeIdP(gated=True)
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _burst(idp, lambda: _load(*cache, force_refresh=True))
    assert not errors and len(results) == N
    assert idp.calls == 2  # one discovery + one JWKS for the whole burst


def test_failure_reaches_every_waiter_and_is_not_cached(cache):
    idp = FakeIdP(fail=True, gated=True)
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _burst(idp, lambda: _load(*cache))
        assert not results, "no caller may be handed keys after a failed fetch"
        assert len(errors) == N
        assert all(isinstance(e, requests.exceptions.ConnectionError) for e in errors)
        assert idp.calls == 1  # discovery failed once; nobody retried behind it
        assert "k" not in cache[0]
        assert not auth._jwks_flights

        # Once the backoff has passed, the next call is a fresh fetch, not an inherited failure.
        idp.fail = False
        idp.calls = 0
        auth._jwks_history[("test", "k")].pop("failure")
        assert _load(*cache) == {"keys": [{"kid": "v0"}]}
        assert idp.calls == 2


def test_after_a_failed_fetch_callers_fail_fast_instead_of_each_starting_a_fetch(cache):
    idp = FakeIdP(fail=True)
    with patch.object(auth.http_client, "get", idp.get):
        with pytest.raises(requests.exceptions.ConnectionError):
            _load(*cache)
        assert idp.calls == 1
        for _ in range(5):
            with pytest.raises(requests.exceptions.ConnectionError):
                _load(*cache)
        assert idp.calls == 1, "the backoff must not let every request hit a failing IdP"
        # The backoff ends: a later call tries again.
        failed_at, err = auth._jwks_history[("test", "k")]["failure"]
        auth._jwks_history[("test", "k")]["failure"] = (failed_at - int(60 * 1e9), err)
        with pytest.raises(requests.exceptions.ConnectionError):
            _load(*cache)
        assert idp.calls == 2


def test_the_failure_backoff_fails_closed_in_offline_mode_too(cache):
    idp = FakeIdP(fail=True)
    with patch.object(auth.http_client, "get", idp.get):
        with pytest.raises(requests.exceptions.ConnectionError):
            _load(*cache)
        with auth.jwks_offline(), pytest.raises(requests.exceptions.ConnectionError):
            _load(*cache)  # not JwksNeedsFetch: handing it to the pool would only repeat the failure


def test_a_failed_refresh_starts_the_same_window_as_a_successful_one(cache):
    """At most one refresh fetch per key per window, whatever its outcome (connection refused included)."""
    idp = FakeIdP()
    with patch.object(auth.http_client, "get", idp.get):
        first = _load(*cache)  # warm
        idp.fail = True
        idp.calls = 0
        with pytest.raises(requests.exceptions.ConnectionError):
            _load(*cache, force_refresh=True)
        assert idp.calls == 1
        assert "failure" not in auth._jwks_history[("test", "k")], "a failed refresh must not start the cache-miss backoff"
        for _ in range(5):  # inside the window: judged against the keys held, no new fetch
            assert _load(*cache, force_refresh=True) == first
        assert idp.calls == 1
        history = auth._jwks_history[("test", "k")]
        history["refresh_start"] -= int((auth._JWKS_REFRESH_COOLDOWN_SECONDS + 1) * 1e9)
        idp.fail = False
        _load(*cache, force_refresh=True)
        assert idp.calls == 3  # a new window allows the next refresh


def test_different_keys_fetch_in_parallel_without_waiting_for_each_other():
    caches = [(TTLCache(maxsize=4, ttl=300), threading.Lock()) for _ in range(2)]
    idp = FakeIdP()
    both_inside = threading.Barrier(2)
    real_get = idp.get

    def get(url, **kwargs):
        if url == URL:
            both_inside.wait(WAIT)  # only passes if both fetches are in flight at once
        return real_get(url, **kwargs)

    with patch.object(auth.http_client, "get", get):
        threads = [threading.Thread(target=_load, args=c, kwargs={"scope": f"s{i}"}) for i, c in enumerate(caches)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(WAIT)
            assert not t.is_alive()
    assert idp.calls == 4


def test_cache_lock_is_not_held_during_the_fetch(cache):
    _, lock = cache
    seen = []

    def get(url, **kwargs):
        seen.append(lock.acquire(timeout=1))
        if seen[-1]:
            lock.release()
        response = MagicMock()
        response.json.return_value = {"jwks_uri": "https://idp.example.com/jwks"} if url == URL else JWKS
        return response

    with patch.object(auth.http_client, "get", get):
        _load(*cache)
    assert seen == [True, True]


def test_refresh_caller_never_accepts_a_fetch_that_began_before_it(cache):
    """A fetch begun before the IdP rotated keys must not satisfy a rotation retry."""
    idp = FakeIdP(gated=True)
    idp.gate.clear()
    out = {}
    spy = WaiterSpy()
    with patch.object(auth.http_client, "get", idp.get), patch.object(auth, "_await_jwks_flight", spy):
        ttl_miss = threading.Thread(target=lambda: out.setdefault("ttl", _load(*cache)))
        ttl_miss.start()
        assert idp.entered.wait(WAIT)  # the TTL-miss fetch is under way, holding the v0 key set
        idp.version = 1  # the IdP rotates while it runs
        refresher = threading.Thread(target=lambda: out.setdefault("refreshed", _load(*cache, force_refresh=True)))
        refresher.start()
        spy.wait_for(1)  # the refresh caller is waiting out the older fetch
        idp.gate.set()
        ttl_miss.join(WAIT)
        refresher.join(WAIT)
    assert out["ttl"]["keys"][0]["kid"] == "v0"
    assert out["refreshed"]["keys"][0]["kid"] == "v1", "the refresh joined a fetch that began before it asked"


def test_late_refresh_callers_accept_the_fetch_that_began_after_they_asked(cache):
    idp = FakeIdP(gated=True)
    results = []
    spy = WaiterSpy()
    with patch.object(auth.http_client, "get", idp.get), patch.object(auth, "_await_jwks_flight", spy):
        leader = threading.Thread(target=lambda: results.append(_load(*cache, force_refresh=True)))
        leader.start()
        assert idp.entered.wait(WAIT)
        late = threading.Thread(target=lambda: results.append(_load(*cache, force_refresh=True)))
        late.start()  # arrives mid-flight, after the leader began
        spy.wait_for(1)
        idp.gate.set()
        leader.join(WAIT)
        late.join(WAIT)
    assert len(results) == 2 and results[0] == results[1]
    assert idp.calls == 2


def test_refreshes_are_rate_limited_per_key(cache):
    """A bad-signature token cannot make every request hit the IdP."""
    idp = FakeIdP()
    with patch.object(auth.http_client, "get", idp.get):
        first = _load(*cache, force_refresh=True)
        assert idp.calls == 2
        for _ in range(5):
            assert _load(*cache, force_refresh=True) == first
        assert idp.calls == 2, "a refresh inside the cooldown must reuse the keys fetched moments ago"
        history = auth._jwks_history[("test", "k")]
        history["refresh_start"] -= int((auth._JWKS_REFRESH_COOLDOWN_SECONDS + 1) * 1e9)
        history["start"] = 0
        _load(*cache, force_refresh=True)
        assert idp.calls == 4


def test_a_leader_rechecks_the_cache_before_fetching(cache):
    """A flight that finished between this caller's cache miss and its registration is not repeated."""
    idp = FakeIdP()
    real = auth._jwks_flights_lock

    class FillsCacheOnFirstEntry:
        done = False

        def __enter__(self):
            real.acquire()
            if not self.done:
                FillsCacheOnFirstEntry.done = True
                cache[0]["k"] = JWKS  # the previous leader finished just now

        def __exit__(self, *exc):
            real.release()

    with patch.object(auth, "_jwks_flights_lock", FillsCacheOnFirstEntry()), patch.object(auth.http_client, "get", idp.get):
        assert _load(*cache) == JWKS
    assert idp.calls == 0


def test_offline_mode_serves_cached_keys_while_a_fetch_hangs_and_refuses_to_block(cache):
    idp = FakeIdP(gated=True)
    idp.gate.clear()
    cache[0]["k"] = JWKS
    leader = threading.Thread(target=_load, args=cache, kwargs={"force_refresh": True})
    with patch.object(auth.http_client, "get", idp.get):
        leader.start()
        assert idp.entered.wait(WAIT)  # a refresh fetch is hanging
        try:
            with auth.jwks_offline():
                assert _load(*cache) == JWKS  # cached keys: served without waiting
                with pytest.raises(auth.JwksNeedsFetch):
                    _load(*cache, force_refresh=True)  # would have to wait for the hung fetch
        finally:
            idp.gate.set()
            leader.join(WAIT)


def test_offline_mode_never_fetches(cache):
    idp = FakeIdP()
    with patch.object(auth.http_client, "get", idp.get), auth.jwks_offline():
        with pytest.raises(auth.JwksNeedsFetch):
            _load(*cache)
    assert idp.calls == 0


def test_waiters_get_their_own_exception_of_the_same_type_chained_to_the_leaders(cache):
    idp = FakeIdP(fail=True, gated=True)
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _burst(idp, lambda: _load(*cache))
    assert len(errors) == N
    assert all(type(e) is requests.exceptions.ConnectionError for e in errors)
    # The leader raises the original; each of the other N-1 raises its own copy.
    assert len({id(e) for e in errors}) == N
    causes = [e.__cause__ for e in errors if e.__cause__ is not None]
    assert len(causes) == N - 1, "every waiter must chain to the leader's error"
    assert all(type(c) is requests.exceptions.ConnectionError for c in causes)


def test_a_waiter_that_times_out_is_denied(cache, monkeypatch):
    monkeypatch.setattr(auth.config, "OIDC_HTTP_TIMEOUT_SECONDS", -2.5)  # bound = 2 * -2.5 + 5 = 0
    idp = FakeIdP(gated=True)
    idp.gate.clear()
    leader = threading.Thread(target=_load, args=cache)
    with patch.object(auth.http_client, "get", idp.get):
        leader.start()
        assert idp.entered.wait(WAIT)
        try:
            with pytest.raises(TimeoutError):
                _load(*cache)
        finally:
            idp.gate.set()
            leader.join(WAIT)


class TestValidateTokenAsync:
    @pytest.mark.asyncio
    async def test_cached_keys_validate_inline(self):
        threads = []

        def validator(token):
            threads.append(threading.current_thread())
            return {"sub": "x"}

        assert await auth.validate_token_async("t", validator) == {"sub": "x"}
        assert threads == [threading.current_thread()]

    @pytest.mark.asyncio
    async def test_a_token_needing_the_network_goes_to_the_bearer_pool(self):
        names = []

        def validator(token):
            if auth._jwks_offline.get():
                raise auth.JwksNeedsFetch("miss", lead=auth._JwksFlight())
            names.append(threading.current_thread().name)
            return {"sub": "x"}

        assert await auth.validate_token_async("t", validator) == {"sub": "x"}
        assert names[0].startswith("mlflow-oidc-bearer-auth")
        assert auth._bearer_pending == 0

    @pytest.mark.asyncio
    async def test_a_saturated_pool_refuses_instead_of_queueing_without_bound(self, monkeypatch):
        monkeypatch.setattr(auth, "_bearer_pending", auth._BEARER_AUTH_MAX_QUEUED + auth._BEARER_AUTH_WORKERS)

        def validator(token):
            raise auth.JwksNeedsFetch("miss", lead=auth._JwksFlight())

        with pytest.raises(auth.BearerAuthSaturated):
            await auth.validate_token_async("t", validator)

    @pytest.mark.asyncio
    async def test_the_pending_count_is_released_when_validation_fails(self):
        def validator(token):
            if auth._jwks_offline.get():
                raise auth.JwksNeedsFetch("miss", lead=auth._JwksFlight())
            raise ValueError("bad token")

        with pytest.raises(ValueError):
            await auth.validate_token_async("t", validator)
        assert auth._bearer_pending == 0


class TestBadSignatureIsLoggedOnce:
    @pytest.mark.asyncio
    async def test_a_token_validated_twice_for_the_handover_logs_one_error(self, caplog):
        import logging

        from joserfc.errors import BadSignatureError

        provider = MagicMock(id="p1")

        class Decoder:
            def decode(self, token, jwks, claims_options=None):
                raise BadSignatureError("bad")

        def keys(provider, force_refresh=False):
            if force_refresh and auth._jwks_offline.get():
                raise auth.JwksNeedsFetch("refresh needed", lead=auth._JwksFlight())
            return {"keys": []}

        with (
            patch.object(auth, "_resolve_provider", return_value=provider),
            patch.object(auth, "_claims_options_for", return_value=None),
            patch.object(auth, "_jwt_for", return_value=Decoder()),
            patch.object(auth, "_get_provider_jwks", keys),
            caplog.at_level(logging.ERROR, logger="uvicorn"),
        ):
            with pytest.raises(BadSignatureError):
                await auth.validate_token_async("t")
        assert len([r for r in caplog.records if r.getMessage().startswith("Token validation failed with bad signature")]) == 1


def test_a_refresh_waiting_out_flight_after_flight_is_bounded_by_one_deadline(cache, monkeypatch):
    monkeypatch.setattr(auth.config, "OIDC_HTTP_TIMEOUT_SECONDS", -2.4)  # overall bound = 2 * -2.4 + 5 = 0.2s
    stuck = auth._JwksFlight()
    stuck.started = 0  # older than any caller; it never completes
    auth._jwks_flights[("test", "k")] = stuck
    with pytest.raises(TimeoutError):
        _load(*cache, force_refresh=True)


class TestSlotsAndWaiters:
    @pytest.mark.asyncio
    async def test_200_concurrent_requests_with_one_slow_fetch_all_succeed_and_waiters_hold_no_thread(self, cache):
        idp = FakeIdP(gated=True)
        idp.gate.clear()
        parked = 0

        def validator(token):
            nonlocal parked
            try:
                return _load(*cache)
            except auth.JwksNeedsFetch as e:
                if e.flight is not None:
                    parked += 1
                raise

        with patch.object(auth.http_client, "get", idp.get):
            tasks = [asyncio.create_task(auth.validate_token_async(f"t{i}", validator)) for i in range(200)]
            for _ in range(2000):
                if parked >= 199:
                    break
                await asyncio.sleep(0.005)
            assert parked >= 199, "the requests that found a fetch in flight must wait for it asynchronously"
            assert auth._bearer_pending == 1, "only the leader's fetch may occupy the pool"
            idp.gate.set()
            results = await asyncio.wait_for(asyncio.gather(*tasks), WAIT)
        assert len(results) == 200 and all(r == {"keys": [{"kid": "v0"}]} for r in results)
        assert idp.calls == 2
        assert auth._bearer_pending == 0

    @pytest.mark.asyncio
    async def test_cancelling_the_caller_does_not_release_the_slot_while_the_thread_still_runs(self):
        running = threading.Event()
        release = threading.Event()

        def validator(token):
            if auth._jwks_offline.get():
                raise auth.JwksNeedsFetch("miss", lead=auth._JwksFlight())
            running.set()
            release.wait(WAIT)
            return {"sub": "x"}

        task = asyncio.create_task(auth.validate_token_async("t", validator))
        for _ in range(2000):
            if running.is_set():
                break
            await asyncio.sleep(0.005)
        assert running.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert auth._bearer_pending == 1, "the validation thread is still busy; its slot is still taken"
        release.set()
        for _ in range(2000):
            if auth._bearer_pending == 0:
                break
            await asyncio.sleep(0.005)
        assert auth._bearer_pending == 0


class TestKeyFetchOnlyWhenNeeded:
    def test_a_cache_hit_reads_no_cluster_files(self):
        provider = MagicMock(id="k8s1", jwks_inline=None, jwks_uri="https://kubernetes.default.svc/openid/v1/jwks", in_cluster=True)
        key = (provider.id, provider.jwks_uri)
        auth._provider_jwks_cache[key] = JWKS
        try:
            with patch.object(auth, "in_cluster_credentials") as creds:
                assert auth._get_provider_jwks(provider) == JWKS
            creds.assert_not_called()
        finally:
            auth._provider_jwks_cache.pop(key, None)

    def test_a_miss_reads_them_once_it_fetches(self):
        provider = MagicMock(id="k8s2", jwks_inline=None, jwks_uri="https://kubernetes.default.svc/openid/v1/jwks", in_cluster=True, ca_bundle_path=None)
        idp = FakeIdP()
        try:
            with patch.object(auth, "in_cluster_credentials", return_value=("pod-token", "/ca.crt")) as creds, patch.object(auth.http_client, "get", idp.get):
                auth._get_provider_jwks(provider)
            assert creds.called
        finally:
            auth._provider_jwks_cache.pop((provider.id, provider.jwks_uri), None)


class TestRegisteredLeadershipIsAlwaysReleased:
    @pytest.mark.asyncio
    async def test_a_refused_leader_does_not_strand_the_flight(self, cache, monkeypatch):
        monkeypatch.setattr(auth, "_bearer_pending", auth._BEARER_AUTH_MAX_QUEUED + auth._BEARER_AUTH_WORKERS)
        with pytest.raises(auth.BearerAuthSaturated):
            await auth.validate_token_async("t", lambda token: _load(*cache))
        assert not auth._jwks_flights, "a registered fetch that never ran would block every later request for this key"

    @pytest.mark.asyncio
    async def test_a_leader_that_finds_the_cache_filled_still_releases_the_flight(self, cache):
        calls = []

        def validator(token):
            calls.append(auth._jwks_offline.get())
            if auth._jwks_offline.get():
                return _load(*cache)  # registers the flight and asks for the pool
            cache[0]["k"] = JWKS  # someone else filled the cache before the pool thread ran
            return _load(*cache)

        assert await auth.validate_token_async("t", validator) == JWKS
        assert not auth._jwks_flights


class TestNotJudgedIsRetryableNotInvalid:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error", [requests.exceptions.ConnectionError("down"), requests.exceptions.ReadTimeout("slow"), auth.JwksFetchFailed("502"), TimeoutError("waited")]
    )
    async def test_a_failed_or_slow_key_fetch_is_unavailable(self, error):
        def validator(token):
            raise error

        with pytest.raises(auth.JwksUnavailable) as caught:
            await auth.validate_token_async("t", validator)
        assert isinstance(caught.value, auth.AuthUnavailable) and caught.value.__cause__ is error

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", [ValueError("Token issuer does not match any configured provider"), KeyError("kid")])
    async def test_a_fault_of_the_token_stays_a_plain_failure(self, error):
        def validator(token):
            raise error

        with pytest.raises(type(error)):
            await auth.validate_token_async("t", validator)

    @pytest.mark.asyncio
    async def test_a_tampered_signature_is_not_unavailable(self):
        from joserfc.errors import BadSignatureError

        def validator(token):
            raise BadSignatureError("bad")

        with pytest.raises(BadSignatureError):
            await auth.validate_token_async("t", validator)

    @pytest.mark.asyncio
    async def test_the_failure_backoff_surfaces_as_unavailable_through_the_real_loader(self, cache):
        idp = FakeIdP(fail=True)
        with patch.object(auth.http_client, "get", idp.get):
            for _ in range(3):
                with pytest.raises(auth.JwksUnavailable):
                    await auth.validate_token_async("t", lambda token: _load(*cache))
        assert idp.calls == 1  # the second and third were fast-failed by the backoff

    @pytest.mark.asyncio
    async def test_retries_exhausted_without_a_lead_is_denied_not_submitted_to_the_pool(self):
        never_done = auth._JwksFlight()

        def validator(token):
            raise auth.JwksNeedsFetch("in flight", flight=never_done)

        submitted = []
        with patch.object(auth._BEARER_AUTH_EXECUTOR, "submit", lambda *a, **k: submitted.append(a)):
            with patch.object(auth, "_wait_flight_async", lambda flight, timeout: asyncio.sleep(0)):
                with pytest.raises(auth.JwksUnavailable):
                    await auth.validate_token_async("t", validator)
        assert not submitted


class TestWaitingOutManyFlights:
    @pytest.mark.asyncio
    async def test_a_chain_of_flights_still_ends_in_an_inline_success(self):
        flights = [auth._JwksFlight() for _ in range(6)]
        for f in flights:
            f.future.set_result(None)  # each is already over: waiting returns at once
        calls = []

        def validator(token):
            calls.append(1)
            if len(calls) <= len(flights):
                raise auth.JwksNeedsFetch("in flight", flight=flights[len(calls) - 1])
            return {"sub": "valid"}

        assert await auth.validate_token_async("t", validator) == {"sub": "valid"}
        assert len(calls) == len(flights) + 1

    @pytest.mark.asyncio
    async def test_still_needing_a_fetch_after_the_deadline_is_unavailable(self, monkeypatch):
        monkeypatch.setattr(auth.config, "OIDC_HTTP_TIMEOUT_SECONDS", -2.5)  # a deadline that has already passed

        def validator(token):
            raise auth.JwksNeedsFetch("in flight", flight=auth._JwksFlight())

        with pytest.raises(auth.JwksUnavailable):
            await auth.validate_token_async("t", validator)


class TestSubmitFailureDoesNotStrandAnything:
    @pytest.mark.asyncio
    async def test_a_submit_that_raises_releases_the_slot_and_the_flight(self):
        lead = auth._JwksFlight()
        lead.key = ("test", "k")
        auth._jwks_flights[lead.key] = lead

        def validator(token):
            raise auth.JwksNeedsFetch("miss", lead=lead)

        before = auth._bearer_pending
        with patch.object(auth._BEARER_AUTH_EXECUTOR, "submit", side_effect=RuntimeError("cannot schedule new futures after shutdown")):
            with pytest.raises(auth.AuthUnavailable):
                await auth.validate_token_async("t", validator)
        assert auth._bearer_pending == before
        assert not auth._jwks_flights


def test_an_uncopyable_error_still_reads_as_a_fetch_failure():
    class Uncopyable(requests.exceptions.ConnectionError):
        def __copy__(self):
            raise TypeError("no")

    copied = auth._copy_error(Uncopyable("boom"))
    assert isinstance(copied, requests.exceptions.RequestException) and "Uncopyable" in str(copied)


@pytest.mark.asyncio
async def test_an_uncopyable_fetch_error_still_gives_waiters_a_503_path():
    class Uncopyable(requests.exceptions.ConnectionError):
        def __copy__(self):
            raise TypeError("no")

    flight = auth._JwksFlight()
    flight.error = Uncopyable("boom")
    flight.done.set()

    def validator(token):
        return auth._await_jwks_flight(flight)

    with pytest.raises(auth.JwksUnavailable):
        await auth.validate_token_async("t", validator)


class TestAFailedRefreshIsNotAnOutage:
    def _validator(self, cache, idp):
        from joserfc.errors import BadSignatureError

        provider = MagicMock(id="p1", jwks_inline=None, jwks_uri=URL, in_cluster=False, discovery_url=None, ca_bundle_path=None)
        provider.jwks_uri = None
        provider.discovery_url = URL

        class Decoder:
            def decode(self, token, jwks, claims_options=None):
                if token == "tampered":
                    raise BadSignatureError("bad")
                return {"sub": "ok"}

        class Payload(dict):
            def validate(self):
                pass

        patches = [
            patch.object(auth, "_resolve_provider", return_value=provider),
            patch.object(auth, "_claims_options_for", return_value=None),
            patch.object(
                auth,
                "_jwt_for",
                return_value=type(
                    "D",
                    (),
                    {
                        "decode": lambda self, t, j, claims_options=None: (
                            (_ for _ in ()).throw(BadSignatureError("bad")) if t == "tampered" else Payload(sub="ok")
                        )
                    },
                )(),
            ),
            patch.object(auth.http_client, "get", idp.get),
        ]
        return provider, patches

    @pytest.mark.asyncio
    async def test_the_request_whose_refresh_fails_is_unjudged_and_so_is_one_inside_the_window_while_cached_keys_still_work(self):
        idp = FakeIdP()
        provider, patches = self._validator(None, idp)
        key = (provider.id, provider.discovery_url)
        auth._provider_jwks_cache[key] = JWKS
        try:
            for p in patches:
                p.start()
            idp.fail = True  # connection refused from here on
            with pytest.raises(auth.JwksUnavailable):  # the rotated-key case: its refresh failed, so it was not judged
                await auth.validate_token_async("tampered")
            calls = idp.calls
            with pytest.raises(auth.JwksUnavailable):  # inside the window the held keys may predate a rotation: not judged
                await auth.validate_token_async("tampered")
            assert idp.calls == calls, "no second refresh fetch inside the window"
            assert (await auth.validate_token_async("valid"))["sub"] == "ok"  # cached keys are unaffected
        finally:
            for p in patches:
                p.stop()
            auth._provider_jwks_cache.pop(key, None)


class TestPoolLeadersNeverBlockOnAnotherFlight:
    def test_a_leader_thread_meeting_a_foreign_flight_hands_it_back_instead_of_waiting(self, cache):
        stuck = auth._JwksFlight()
        stuck.started = 0
        auth._jwks_flights[("test", "k")] = stuck  # never completes
        mine = auth._JwksFlight()  # this thread leads some other flight
        marker = auth._jwks_lead.set(mine)
        try:
            with pytest.raises(auth.JwksNeedsFetch) as caught:
                _load(*cache, force_refresh=True)
        finally:
            auth._jwks_lead.reset(marker)
        assert caught.value.flight is stuck

    @pytest.mark.asyncio
    async def test_the_async_layer_reports_it_unavailable_rather_than_hanging(self):
        stuck = auth._JwksFlight()
        lead = auth._JwksFlight()

        def validator(token):
            raise auth.JwksNeedsFetch("pool pass", flight=stuck) if not auth._jwks_offline.get() else auth.JwksNeedsFetch("miss", lead=lead)

        with pytest.raises(auth.JwksUnavailable):
            await auth.validate_token_async("t", validator)


@pytest.mark.asyncio
async def test_waiters_on_an_abandoned_flight_get_a_retryable_failure_not_a_runtime_error():
    flight = auth._JwksFlight()
    flight.key = ("test", "k")
    auth._jwks_flights[flight.key] = flight
    auth._abandon_flight(flight)

    with pytest.raises(auth.JwksFetchFailed):
        auth._await_jwks_flight(flight)

    def validator(token):
        return auth._await_jwks_flight(flight)

    with pytest.raises(auth.JwksUnavailable):
        await auth.validate_token_async("t", validator)


class TestRotationByUnknownKidAndColdCache:
    def _setup(self, idp):
        from joserfc.errors import BadSignatureError

        provider = MagicMock(id="p1", jwks_inline=None, jwks_uri=None, in_cluster=False, discovery_url=URL, ca_bundle_path=None)

        class Payload(dict):
            def validate(self):
                pass

        def decode(self, token, jwks, claims_options=None):
            kids = [k.get("kid") for k in jwks["keys"]]
            if token == "tampered-sig":
                raise BadSignatureError("bad")
            if token == "new-kid" and "v1" not in kids:
                raise auth.UnknownKeyId("Invalid JSON Web Key Set")
            if token == "tampered-kid":
                raise auth.UnknownKeyId("Invalid JSON Web Key Set")
            return Payload(sub="ok")

        patches = [
            patch.object(auth, "_resolve_provider", return_value=provider),
            patch.object(auth, "_claims_options_for", return_value=None),
            patch.object(auth, "_jwt_for", return_value=type("D", (), {"decode": decode})()),
            patch.object(auth.http_client, "get", idp.get),
        ]
        for p in patches:
            p.start()
        key = (provider.id, provider.discovery_url)
        return patches, key

    @pytest.mark.asyncio
    async def test_a_new_kid_is_accepted_after_one_refresh_and_a_tampered_one_costs_one_fetch_per_window(self):
        idp = FakeIdP()
        patches, key = self._setup(idp)
        try:
            auth._provider_jwks_cache[key] = {"keys": [{"kid": "v0"}]}
            idp.version = 1  # the IdP rotated
            assert (await auth.validate_token_async("new-kid"))["sub"] == "ok"
            assert idp.calls == 2  # one refresh: discovery + jwks
            for _ in range(5):
                with pytest.raises(auth.JwksUnavailable):  # not judged: likely a rotation the window will not refresh yet
                    await auth.validate_token_async("tampered-kid")
            assert idp.calls == 2, "inside the window a tampered kid causes no further fetch"
        finally:
            for p in patches:
                p.stop()
            auth._provider_jwks_cache.pop(key, None)

    @pytest.mark.asyncio
    async def test_a_cold_cache_with_a_bad_signature_fetches_once(self):
        from joserfc.errors import BadSignatureError

        idp = FakeIdP()
        patches, key = self._setup(idp)
        try:
            auth._provider_jwks_cache.pop(key, None)
            with pytest.raises(BadSignatureError):
                await auth.validate_token_async("tampered-sig")
            assert idp.calls == 2, "one fetch (discovery + jwks), not a fetch and a refresh"
        finally:
            for p in patches:
                p.stop()
            auth._provider_jwks_cache.pop(key, None)

    @pytest.mark.asyncio
    async def test_a_pool_leader_that_meets_another_flight_awaits_it_and_retries_once(self):
        import asyncio

        lead = auth._JwksFlight()
        lead.key = ("t", "k")
        auth._jwks_flights[lead.key] = lead
        foreign = auth._JwksFlight(refresh=True)
        calls = []

        def validator(token):
            calls.append(auth._jwks_lead.get() is not None)
            if not calls[1:] and not calls[0]:
                raise auth.JwksNeedsFetch("fetch", lead=lead)
            if calls[-1]:
                raise auth.JwksNeedsFetch("busy", flight=foreign)
            return "granted"

        loop = asyncio.get_running_loop()
        loop.call_later(0.2, lambda: foreign.future.set_result(None))
        assert await auth.validate_token_async("t", validator) == "granted"
        assert calls == [False, True, False]

    @pytest.mark.asyncio
    async def test_inside_the_window_an_unknown_kid_is_503_and_a_known_kid_without_time_claims_is_401(self):
        from joserfc.errors import BadSignatureError

        idp = FakeIdP()
        patches, key = self._setup(idp)
        try:
            auth._provider_jwks_cache[key] = {"keys": [{"kid": "v0"}]}
            idp.version = 1
            assert (await auth.validate_token_async("new-kid"))["sub"] == "ok"  # one refresh; the window is open now
            fetched = idp.calls
            for _ in range(4):
                with pytest.raises(auth.JwksUnavailable):  # unknown kid: held keys predate the request
                    await auth.validate_token_async("tampered-kid")
                with pytest.raises(BadSignatureError):  # known kid, wrong signature, no iat/nbf to suggest a rotation: a verdict
                    await auth.validate_token_async("tampered-sig")
            assert idp.calls == fetched, "the window still bounds refresh fetches to one per key per 5 seconds"
            auth._jwks_history[(("provider"), key)]["refresh_start"] -= int((auth._JWKS_REFRESH_COOLDOWN_SECONDS + 1) * 1e9)
            with pytest.raises(BadSignatureError):  # a key set fetched after this request rejects it: now a verdict
                await auth.validate_token_async("tampered-sig")
            assert idp.calls == fetched + 2, "exactly one refresh fetch (discovery + jwks) for the new window"
        finally:
            for p in patches:
                p.stop()
            auth._provider_jwks_cache.pop(key, None)


class TestSignatureFailureLogLevels:
    def test_unknown_kid_is_a_rate_limited_warning_and_a_bad_signature_stays_an_error(self, caplog):
        import logging

        from joserfc.errors import BadSignatureError

        provider = MagicMock(id="p1")
        auth._unknown_kid_log.clear()
        with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
            for _ in range(3):
                auth._log_signature_failure(provider, auth.UnknownKeyId("x"))
            auth._log_signature_failure(provider, BadSignatureError("bad"))
        unknown = [r.levelno for r in caplog.records if "unknown signing key id" in r.getMessage()]
        assert unknown == [logging.WARNING, logging.DEBUG, logging.DEBUG]
        assert [r.levelno for r in caplog.records if "bad signature" in r.getMessage()] == [logging.ERROR]


class TestOnlyTheFetchPathIsRetryable:
    """Transport faults and 5xx/429 are retryable (503); a misconfigured source is a 401 with an ERROR naming it."""

    def _fetch(self, responder):
        with patch.object(auth.http_client, "get", responder):
            return auth._fetch_jwks("https://idp.example.com/jwks", label="provider p1", direct=True, verify=None, auth_token=None)

    @staticmethod
    def _response(status=200, body=None, json_error=False):
        response = MagicMock()
        response.status_code = status
        if json_error:
            response.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
        else:
            response.json.return_value = body if body is not None else {"keys": []}
        return response

    @pytest.mark.parametrize("status", [500, 502, 503, 429, 408, 425])
    def test_server_faults_and_rate_limits_are_transient(self, status):
        with pytest.raises(auth.JwksFetchFailed):
            self._fetch(lambda url, **kw: self._response(status))

    @pytest.mark.parametrize("failure", [requests.exceptions.ConnectionError("refused"), requests.exceptions.ConnectTimeout("slow"), TimeoutError()])
    def test_transport_failures_are_transient(self, failure):
        def get(url, **kw):
            raise failure

        with pytest.raises(type(failure)):
            self._fetch(get)

    @pytest.mark.parametrize(
        "make",
        [
            lambda: (_ for _ in ()).throw(requests.exceptions.MissingSchema("no scheme")),
            lambda: (_ for _ in ()).throw(requests.exceptions.InvalidURL("bad")),
            lambda: (_ for _ in ()).throw(requests.exceptions.InvalidSchema("bad")),
        ],
    )
    def test_a_bad_url_is_permanent(self, make):
        def get(url, **kw):
            make()

        with pytest.raises(auth.JwksFetchPermanent):
            self._fetch(get)

    @pytest.mark.parametrize("status", [301, 302, 400, 405, 410])
    def test_a_redirect_or_a_client_error_is_a_wrong_url_and_fails_fast(self, status):
        with pytest.raises(auth.JwksFetchPermanent) as caught:
            self._fetch(lambda url, **kw: self._response(status))
        assert caught.value.status == status

    @pytest.mark.parametrize("status", [401, 403, 404])
    def test_the_first_three_401_403_404_answers_are_transient_then_permanent_until_a_success(self, status):
        for _ in range(3):
            with pytest.raises(auth.JwksFetchFailed) as caught:
                self._fetch(lambda url, **kw: self._response(status))
            assert caught.value.status == status
        for _ in range(2):
            with pytest.raises(auth.JwksFetchPermanent) as caught:
                self._fetch(lambda url, **kw: self._response(status))
            assert caught.value.status == status
        assert self._fetch(lambda url, **kw: self._response(200, body={"keys": []})) == {"keys": []}
        with pytest.raises(auth.JwksFetchFailed):  # the count started over
            self._fetch(lambda url, **kw: self._response(status))

    def test_the_count_is_per_source_and_a_server_error_in_between_does_not_reset_it(self):
        for _ in range(3):
            with pytest.raises(auth.JwksFetchFailed):
                self._fetch(lambda url, **kw: self._response(404))
        with pytest.raises(auth.JwksFetchFailed):
            self._fetch(lambda url, **kw: self._response(503))
        with pytest.raises(auth.JwksFetchPermanent):
            self._fetch(lambda url, **kw: self._response(404))
        with patch.object(auth.http_client, "get", lambda url, **kw: self._response(404)):
            with pytest.raises(auth.JwksFetchFailed):  # another source starts at zero
                auth._fetch_jwks("https://other.example.com/jwks", label="provider p2", direct=True, verify=None, auth_token=None)

    def test_a_wrong_url_is_logged_at_error_once_per_window_naming_the_status(self, caplog):
        import logging

        auth._fetch_fault_log.clear()
        with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
            for _ in range(3):  # 404 is transient for its first three answers: no ERROR for those
                with pytest.raises(auth.JwksFetchFailed):
                    self._fetch(lambda url, **kw: self._response(404))
            assert not [r for r in caplog.records if "check the URL" in r.getMessage()]
            auth._fetch_fault_log.clear()
            for _ in range(3):
                with pytest.raises(auth.JwksFetchPermanent):
                    self._fetch(lambda url, **kw: self._response(404))
        lines = [(r.levelno, r.getMessage()) for r in caplog.records if "key source" in r.getMessage()]
        assert [level for level, _ in lines][0] == logging.ERROR and all(level == logging.DEBUG for level, _ in lines[1:])
        assert "answered 404; check the URL" in lines[0][1]

    @pytest.mark.parametrize("status", [408, 425, 429])
    def test_a_rate_limit_or_timeout_answer_is_transient_not_a_wrong_url(self, status):
        with pytest.raises(auth.JwksFetchFailed) as caught:
            self._fetch(lambda url, **kw: self._response(status))
        assert caught.value.status == status

    @pytest.mark.parametrize(
        "failure",
        [
            requests.exceptions.SSLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate"),
            requests.exceptions.SSLError("hostname 'idp.example.com' doesn't match 'other.example.com'"),
        ],
    )
    def test_a_certificate_hostname_or_proxy_fault_is_permanent_and_logged_once_per_window(self, failure, caplog):
        import logging

        auth._fetch_fault_log.clear()

        def get(url, **kw):
            raise failure

        with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
            for _ in range(3):
                with pytest.raises(auth.JwksFetchPermanent):
                    self._fetch(get)
        levels = [r.levelno for r in caplog.records if "provider p1" in r.getMessage()]
        assert levels == [logging.ERROR, logging.DEBUG, logging.DEBUG]

    @pytest.mark.parametrize(
        "failure",
        [
            requests.exceptions.SSLError("EOF occurred in violation of protocol (_ssl.c:1000)"),
            requests.exceptions.SSLError("[SSL: UNEXPECTED_EOF_WHILE_READING]"),
            requests.exceptions.ChunkedEncodingError("Connection broken"),
            ConnectionResetError("reset by peer"),
        ],
    )
    def test_handshake_resets_and_broken_bodies_are_transient(self, failure):
        def get(url, **kw):
            raise failure

        with pytest.raises((requests.exceptions.RequestException, ConnectionError)) as caught:
            self._fetch(get)
        assert not isinstance(caught.value, auth.JwksFetchPermanent)

    def test_an_outage_seen_by_validate_token_is_logged_throttled(self, caplog):
        import logging

        auth._fetch_fault_log.clear()
        provider = MagicMock(id="p1")
        with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
            for _ in range(3):
                auth._log_transient_fetch_fault(f"provider {provider.id}", requests.exceptions.ConnectionError("down"))
        assert [r.levelno for r in caplog.records] == [logging.ERROR, logging.DEBUG, logging.DEBUG]

    def test_a_cache_hit_does_not_take_the_flights_lock(self, cache):
        class Forbidden:
            def __enter__(self):
                raise AssertionError("a cache hit must not take the flights lock")

            def __exit__(self, *a):
                return False

        idp = FakeIdP()
        with patch.object(auth.http_client, "get", idp.get):
            first = _load(*cache)  # fills the cache
            with patch.object(auth, "_jwks_flights_lock", Forbidden()):
                assert _load(*cache) == first
        assert idp.calls == 2  # discovery + jwks, once

    def test_a_transient_failure_is_logged_at_error_once_per_window_too(self, caplog):
        import logging

        auth._fetch_fault_log.clear()

        def get(url, **kw):
            raise requests.exceptions.ConnectionError("refused")

        with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
            for _ in range(3):
                with pytest.raises(requests.exceptions.ConnectionError):
                    self._fetch(get)
        assert [r.levelno for r in caplog.records if "Failed to fetch JWKS" in r.getMessage()] == [logging.ERROR, logging.DEBUG, logging.DEBUG]

    def test_an_html_or_bad_json_or_shapeless_200_is_transient_with_a_throttled_error(self, caplog):
        import logging

        auth._fetch_fault_log.clear()
        with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
            for _ in range(3):
                with pytest.raises(auth.JwksFetchFailed):
                    self._fetch(lambda url, **kw: self._response(200, json_error=True))
        assert [r.levelno for r in caplog.records if "provider p1" in r.getMessage()] == [logging.ERROR, logging.DEBUG, logging.DEBUG]
        for body in ({"no": "keys"}, {"keys": "nope"}, ["a"]):
            with pytest.raises(auth.JwksFetchFailed):
                self._fetch(lambda url, body=body, **kw: self._response(200, body=body))

    def test_a_discovery_document_that_is_not_an_object_is_transient_and_one_without_jwks_uri_is_permanent(self):
        def get(body):
            return lambda url, **kw: self._response(200, body=body)

        with patch.object(auth.http_client, "get", get(["x"])):
            with pytest.raises(auth.JwksFetchFailed):
                auth._fetch_jwks("https://idp.example.com/.well-known", label="provider p1", direct=False, verify=None, auth_token=None)
        with patch.object(auth.http_client, "get", get({"issuer": "x"})):
            with pytest.raises(auth.JwksFetchPermanent):
                auth._fetch_jwks("https://idp.example.com/.well-known", label="provider p1", direct=False, verify=None, auth_token=None)

    def test_a_permanent_fault_logs_an_error_naming_the_provider_once_per_window(self, caplog):
        import logging

        auth._fetch_fault_log.clear()
        with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
            for _ in range(3):
                with pytest.raises(auth.JwksFetchPermanent):
                    self._fetch(lambda url, **kw: (_ for _ in ()).throw(requests.exceptions.MissingSchema("no scheme")))
        levels = [r.levelno for r in caplog.records if "provider p1 cannot be used" in r.getMessage() or "provider p1 still cannot" in r.getMessage()]
        assert levels == [logging.ERROR, logging.DEBUG, logging.DEBUG]

    @pytest.mark.asyncio
    async def test_a_permanent_fault_is_a_plain_failure_and_a_transient_one_is_unavailable(self):
        def permanent(token):
            raise auth.JwksFetchPermanent("bad source")

        with pytest.raises(auth.JwksFetchPermanent):
            await auth.validate_token_async("t", permanent)

        def transient(token):
            raise auth.JwksFetchFailed("502")

        with pytest.raises(auth.JwksUnavailable):
            await auth.validate_token_async("t", transient)


class TestEveryTransientClassEndsAs503:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure",
        [requests.exceptions.ChunkedEncodingError("Connection broken"), requests.exceptions.ContentDecodingError("bad gzip"), ConnectionResetError("reset")],
    )
    async def test_a_broken_body_or_reset_is_wrapped_and_unavailable(self, failure):
        def get(url, **kw):
            raise failure

        def validator(token):
            with patch.object(auth.http_client, "get", get):
                return auth._fetch_jwks("https://idp.example.com/jwks", label="provider p1", direct=True, verify=None, auth_token=None)

        with pytest.raises(auth.JwksUnavailable) as caught:
            await auth.validate_token_async("t", validator)
        assert isinstance(caught.value.__cause__, auth.JwksFetchFailed) and caught.value.__cause__.__cause__ is failure


class TestNoFlightIsLeftOrphaned:
    @pytest.mark.asyncio
    async def test_a_follow_up_pass_that_registers_a_lead_and_gives_up_releases_it(self):
        """The leader met another flight; after waiting it out, the retry registers a fetch this caller will not run."""
        first_lead = auth._JwksFlight()
        first_lead.key = ("t", "k")
        auth._jwks_flights[first_lead.key] = first_lead
        foreign = auth._JwksFlight(refresh=True)
        second_lead = auth._JwksFlight()
        second_lead.key = ("t", "k")
        passes = []

        def validator(token):
            passes.append(auth._jwks_lead.get() is not None)
            if len(passes) == 1:
                raise auth.JwksNeedsFetch("fetch", lead=first_lead)  # offline pass: this caller leads
            if len(passes) == 2:
                raise auth.JwksNeedsFetch("busy", flight=foreign)  # the pool leader meets another flight
            auth._jwks_flights[second_lead.key] = second_lead  # the retry registers a new lead, then...
            raise auth.JwksNeedsFetch("fetch", lead=second_lead)  # ...asks this caller to run it

        asyncio.get_running_loop().call_later(0.05, lambda: foreign.future.set_result(None))
        with pytest.raises(auth.JwksUnavailable):
            await auth.validate_token_async("t", validator)
        assert second_lead.key not in auth._jwks_flights, "the abandoned lead must not stay registered"
        assert second_lead.done.is_set()

    @pytest.mark.asyncio
    async def test_after_that_the_next_request_can_lead_a_new_fetch(self, cache):
        idp = FakeIdP()
        orphan = auth._JwksFlight()
        orphan.key = ("test", "k")
        auth._jwks_flights[orphan.key] = orphan
        auth._abandon_flight(orphan)  # what the fix does
        with patch.object(auth.http_client, "get", idp.get):
            assert _load(*cache) is not None
        assert idp.calls == 2 and not auth._jwks_flights


def test_suppressed_refresh_attempts_never_renew_the_window(cache):
    """The window starts only when a refresh fetch runs: a probe every 4s still sees a real fetch within 5s."""
    idp = FakeIdP()
    with patch.object(auth.http_client, "get", idp.get):
        _load(*cache)
        _load(*cache, force_refresh=True)
        history = auth._jwks_history[("test", "k")]
        started = history["refresh_start"]
        calls = idp.calls
        for _ in range(10):  # a probe hammering inside the window
            _load(*cache, force_refresh=True)
        assert idp.calls == calls and history["refresh_start"] == started, "a suppressed attempt must not move the window"
        history["refresh_start"] = started - int((auth._JWKS_REFRESH_COOLDOWN_SECONDS - 1) * 1e9)  # 4s on: still inside
        _load(*cache, force_refresh=True)
        assert idp.calls == calls
        history["refresh_start"] = started - int((auth._JWKS_REFRESH_COOLDOWN_SECONDS + 0.1) * 1e9)  # past 5s: a real fetch
        _load(*cache, force_refresh=True)
        assert idp.calls > calls and history["refresh_start"] > started - int(1e9)


class TestProxyFaults:
    @staticmethod
    def _fetch(failure):
        def get(url, **kw):
            raise failure

        with patch.object(auth.http_client, "get", get):
            return auth._fetch_jwks("https://idp.example.com/jwks", label="provider p1", direct=True, verify=None, auth_token=None)

    @pytest.mark.parametrize("failure", [requests.exceptions.ProxyError("Cannot connect to proxy"), requests.exceptions.ProxyError("Connection refused")])
    def test_a_proxy_that_is_down_is_transient(self, failure):
        with pytest.raises(auth.JwksFetchFailed):
            self._fetch(failure)

    def test_proxy_authentication_is_permanent_judged_from_the_wrapped_cause(self):
        cause = OSError("Tunnel connection failed: 407 Proxy Authentication Required")
        failure = requests.exceptions.ProxyError("Unable to connect to proxy", cause)
        with pytest.raises(auth.JwksFetchPermanent):
            self._fetch(failure)

    def test_a_proxy_on_port_8407_that_resets_is_transient(self):
        reset = ConnectionResetError("Connection reset by peer")
        failure = requests.exceptions.ProxyError(
            "HTTPSConnectionPool(host='proxy', port=8407): Max retries exceeded (Caused by ProxyError('Cannot connect to proxy.', %r))" % reset, reset
        )
        with pytest.raises(auth.JwksFetchFailed):
            self._fetch(failure)

    def test_an_invalid_proxy_url_is_permanent(self):
        with pytest.raises(auth.JwksFetchPermanent):
            self._fetch(requests.exceptions.InvalidProxyURL("Please check proxy URL"))


def test_releasing_a_flight_twice_or_against_a_resolved_future_is_harmless():
    flight = auth._JwksFlight()
    auth._release_flight(flight)
    auth._release_flight(flight)
    assert flight.done.is_set() and flight.future.done()


class TestCertificateFaultClassification:
    @pytest.mark.parametrize("text", ["[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "hostname 'idp' doesn't match 'other'"])
    def test_certificate_and_hostname_faults_are_permanent(self, text):
        assert auth._ssl_fault_is_permanent(requests.exceptions.SSLError(text))

    def test_a_certificate_error_type_is_permanent_whatever_its_text(self):
        import ssl

        assert auth._ssl_fault_is_permanent(requests.exceptions.SSLError(ssl.SSLCertVerificationError("x")))

    @pytest.mark.parametrize("text", ["EOF occurred in violation of protocol", "connection to idp-hostname.example.com reset"])
    def test_a_reset_that_merely_mentions_a_hostname_is_transient(self, text):
        assert not auth._ssl_fault_is_permanent(requests.exceptions.SSLError(text))


class TestPermanentSslNegotiationFaults:
    @pytest.mark.parametrize(
        "text",
        [
            "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1000)",
            "[SSL: UNKNOWN_PROTOCOL] unknown protocol",
            "[SSL: SSLV3_ALERT_HANDSHAKE_FAILURE] sslv3 alert handshake failure",
            "[SSL: UNSUPPORTED_PROTOCOL] unsupported protocol",
            "[SSL: NO_SHARED_CIPHER] no shared cipher",
        ],
    )
    def test_negotiation_faults_are_permanent_by_text(self, text):
        assert auth._ssl_fault_is_permanent(requests.exceptions.SSLError(text))

    @pytest.mark.parametrize("reason", ["WRONG_VERSION_NUMBER", "NO_SHARED_CIPHER", "UNSUPPORTED_PROTOCOL"])
    def test_negotiation_faults_are_permanent_by_reason_code(self, reason):
        import ssl

        error = ssl.SSLError(1, "opaque")
        error.reason = reason
        assert auth._ssl_fault_is_permanent(requests.exceptions.SSLError(error))

    def test_a_dropped_handshake_is_still_transient(self):
        assert not auth._ssl_fault_is_permanent(requests.exceptions.SSLError("EOF occurred in violation of protocol"))


class TestMisconfiguredSourceIsLoggedOnce:
    def test_many_requests_against_a_bad_source_give_one_error(self, caplog):
        import logging

        auth._fetch_fault_log.clear()
        response = MagicMock(status_code=200)
        response.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)

        def get(url, **kw):
            return response

        provider = MagicMock(id="p1")
        with patch.object(auth.http_client, "get", get), caplog.at_level(logging.DEBUG):
            for _ in range(10):
                with pytest.raises(auth.JwksFetchFailed):
                    try:
                        auth._fetch_jwks("https://idp.example.com/jwks", label=f"provider {provider.id}", direct=True, verify=None, auth_token=None)
                    except auth.JwksFetchFailed:
                        # what validate_token does with it: no per-request log of its own
                        raise
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1


def test_a_failed_refresh_after_the_ttl_lapsed_backs_off_and_a_burst_costs_one_fetch(cache):
    """TTL lapse (empty cache) + IdP down + a burst of bad-signature refreshes: one fetch per window, the rest fail fast."""
    idp = FakeIdP(fail=True)
    with patch.object(auth.http_client, "get", idp.get):
        for _ in range(8):
            with pytest.raises(requests.exceptions.ConnectionError):
                _load(*cache, force_refresh=True)
        assert idp.calls == 1
        assert "failure" in auth._jwks_history[("test", "k")]


class TestInsideTheWindowOnlyATokenThatMayPredateARotationIs503:
    @staticmethod
    def _token(**claims):
        import base64
        import json

        def seg(obj):
            return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

        return ".".join((seg({"alg": "RS256", "kid": "k1"}), seg(claims), "sig"))

    def test_an_unknown_kid_with_a_recent_or_missing_time_claim_is_503(self):
        assert auth._may_predate_rotation(self._token(iat=990), auth.UnknownKeyId("x"), 1000.0)
        assert auth._may_predate_rotation(self._token(iat=1000 - 30), auth.UnknownKeyId("x"), 1000.0)  # within the skew
        assert auth._may_predate_rotation(self._token(iat=1, nbf=1100), auth.UnknownKeyId("x"), 1000.0)
        assert auth._may_predate_rotation(self._token(sub="x"), auth.UnknownKeyId("x"), 1000.0)

    def test_an_unknown_kid_older_than_the_held_keys_is_a_retired_key_and_401(self):
        assert not auth._may_predate_rotation(self._token(iat=1), auth.UnknownKeyId("x"), 1000.0)
        assert not auth._may_predate_rotation(self._token(iat=500, nbf=600), auth.UnknownKeyId("x"), 1000.0)

    def test_a_known_kid_with_an_iat_before_the_fetch_is_401(self):
        from joserfc.errors import BadSignatureError

        assert not auth._may_predate_rotation(self._token(iat=900), BadSignatureError("bad"), 1000.0)
        assert not auth._may_predate_rotation(self._token(iat=900, nbf=920), BadSignatureError("bad"), 1000.0)

    def test_an_iat_or_nbf_after_the_fetch_is_503(self):
        from joserfc.errors import BadSignatureError

        assert auth._may_predate_rotation(self._token(iat=1100), BadSignatureError("bad"), 1000.0)
        assert auth._may_predate_rotation(self._token(iat=900, nbf=1100), BadSignatureError("bad"), 1000.0)

    def test_no_time_claim_or_unreadable_token_is_401_but_unknown_fetch_time_keeps_503(self):
        from joserfc.errors import BadSignatureError

        assert not auth._may_predate_rotation(self._token(sub="x"), BadSignatureError("bad"), 1000.0)
        assert not auth._may_predate_rotation("not-a-jwt", BadSignatureError("bad"), 1000.0)
        assert auth._may_predate_rotation(self._token(sub="x"), auth.UnknownKeyId("x"), 1000.0)
        assert auth._may_predate_rotation(self._token(iat=1), BadSignatureError("bad"), None)

    def test_the_fetch_time_is_recorded_for_the_decision(self, cache):
        idp = FakeIdP()
        with patch.object(auth.http_client, "get", idp.get):
            _load(*cache)
        assert auth._jwks_history[("test", "k")]["fetched_wall"] > 0


def test_the_unknown_kid_log_is_per_provider(caplog):
    import logging

    auth._unknown_kid_log.clear()
    with caplog.at_level(logging.DEBUG, logger=auth.logger.name):
        auth._log_signature_failure(MagicMock(id="p1"), auth.UnknownKeyId("x"))
        auth._log_signature_failure(MagicMock(id="p2"), auth.UnknownKeyId("x"))
        auth._log_signature_failure(MagicMock(id="p1"), auth.UnknownKeyId("x"))
    assert [r.levelno for r in caplog.records if "unknown signing key id" in r.getMessage()] == [logging.WARNING, logging.WARNING, logging.DEBUG]


class TestClockSkewAndOrigin:
    def test_an_idp_clock_ten_seconds_behind_still_reads_as_possibly_rotated(self):
        from joserfc.errors import BadSignatureError

        token = TestInsideTheWindowOnlyATokenThatMayPredateARotationIs503._token(iat=990)  # minted 10s "before" the fetch by a slow clock
        assert auth._may_predate_rotation(token, BadSignatureError("bad"), 1000.0)
        old = TestInsideTheWindowOnlyATokenThatMayPredateARotationIs503._token(iat=900)
        assert not auth._may_predate_rotation(old, BadSignatureError("bad"), 1000.0)

    @pytest.mark.asyncio
    async def test_every_attempt_of_one_validation_shares_the_first_attempts_start(self):
        flight = auth._JwksFlight()
        flight.key = ("t", "k")
        seen = []

        def validator(token):
            seen.append(auth._jwks_validation_origin.get())
            if len(seen) == 1:
                auth._jwks_flights[flight.key] = flight
                raise auth.JwksNeedsFetch("fetch", lead=flight)  # the inline pass hands over to a pool leader
            return {"ok": True}

        assert await auth.validate_token_async("t", validator) == {"ok": True}
        assert len(seen) == 2 and seen[0] is not None and seen[0] == seen[1]

    def test_validate_token_measures_from_the_origin_when_there_is_one(self):
        seen = []

        def fake(token):
            seen.append(auth._jwks_validation_started.get())
            return {}

        marker = auth._jwks_validation_origin.set(12345)
        try:
            with patch.object(auth, "_validate_token", fake):
                auth.validate_token("t")
        finally:
            auth._jwks_validation_origin.reset(marker)
        assert seen == [12345]


class TestAFetchFailureIsLoggedOnce:
    def test_validate_token_adds_no_second_error_for_a_fetch_that_already_logged(self, caplog):
        import logging

        auth._fetch_fault_log.clear()
        provider = MagicMock(id="p1", jwks_inline=None, jwks_uri=None, in_cluster=False, discovery_url=URL, ca_bundle_path=None)
        down = FakeIdP(fail=True)
        with (
            patch.object(auth, "_resolve_provider", return_value=provider),
            patch.object(auth, "_claims_options_for", return_value=None),
            patch.object(auth, "_jwt_for", return_value=MagicMock()),
            patch.object(
                auth,
                "_get_provider_jwks",
                side_effect=lambda p, force_refresh=False: auth._fetch_jwks(URL, label="provider p1", direct=True, verify=None, auth_token=None),
            ),
            patch.object(auth.http_client, "get", down.get),
            caplog.at_level(logging.DEBUG, logger=auth.logger.name),
        ):
            with pytest.raises(requests.exceptions.RequestException):
                auth.validate_token("a.b.c")
        assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) <= 1


class TestTheCooldownIsJudgedAtTheCurrentTime:
    def test_a_validation_that_waited_twenty_seconds_is_not_held_by_a_window_that_closed(self, cache):
        """A refresh began 1s before the validation did; 20s later it asks to refresh: the 5s window is long over."""
        idp = FakeIdP()
        with patch.object(auth.http_client, "get", idp.get):
            _load(*cache)  # keys cached; a refresh window recorded below
            now = time.monotonic_ns()
            history = auth._jwks_history[("test", "k")]
            history["refresh_start"] = now - int(21e9)  # 1s before the validation (began 20s ago)
            history["start"] = now - int(21e9)
            started = auth._jwks_validation_started.set(now - int(20e9))
            try:
                before = idp.calls
                _load(*cache, force_refresh=True)
            finally:
                auth._jwks_validation_started.reset(started)
        assert idp.calls > before, "the cooldown counts from now, so this refresh fetches"
