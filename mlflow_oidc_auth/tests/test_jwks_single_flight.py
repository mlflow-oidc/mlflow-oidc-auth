"""Concurrent JWKS cache misses share one IdP fetch (issue #244).

Before: the cache lock was held only to read, and the fetch ran outside it, so N requests
arriving after the TTL expired sent N discovery+JWKS requests to the IdP, and N bad-signature
retries sent N more. Now one fetch is in flight per cache key and the rest wait for its result.
A failed fetch is raised to every waiter and cached nowhere.
"""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import requests
from cachetools import TTLCache

from mlflow_oidc_auth import auth

N = 12
URL = "https://idp.example.com/.well-known/openid-configuration"
JWKS = {"keys": [{"kid": "k1"}]}


class FakeIdP:
    """Counts fetches; each takes ``delay`` seconds so every caller overlaps the first one."""

    def __init__(self, delay=0.2, fail=False):
        self.delay = delay
        self.fail = fail
        self.calls = 0
        self._lock = threading.Lock()

    def get(self, url, **kwargs):
        with self._lock:
            self.calls += 1
        time.sleep(self.delay)
        if self.fail:
            raise requests.exceptions.ConnectionError("idp down")
        response = MagicMock()
        response.json.return_value = {"jwks_uri": "https://idp.example.com/jwks"} if url == URL else JWKS
        return response


def _load(cache, lock, force_refresh=False, scope="test"):
    return auth._load_jwks(URL, cache=cache, lock=lock, cache_key="k", force_refresh=force_refresh, label="test", scope=scope)


def _run_concurrently(fn, n=N):
    barrier = threading.Barrier(n)
    results, errors = [], []

    def worker():
        barrier.wait()
        try:
            results.append(fn())
        except BaseException as e:  # noqa: BLE001 - collected for the assertion
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    return results, errors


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


def test_concurrent_misses_fetch_once(cache):
    idp = FakeIdP()
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _run_concurrently(lambda: _load(*cache))
    assert not errors
    assert results == [JWKS] * N
    assert idp.calls == 2  # one discovery + one JWKS, not 2 * N
    assert not auth._jwks_flights


def test_rotation_refetch_coalesces(cache):
    idp = FakeIdP()
    with patch.object(auth.http_client, "get", idp.get):
        _load(*cache)
        idp.calls = 0
        results, errors = _run_concurrently(lambda: _load(*cache, force_refresh=True))
    assert not errors
    assert results == [JWKS] * N
    assert idp.calls <= 4  # a leader, plus at most one follow-up flight begun after the late arrivals


def test_failure_reaches_every_waiter_and_is_not_cached(cache):
    idp = FakeIdP(fail=True)
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _run_concurrently(lambda: _load(*cache))
        assert not results, "no caller may be handed keys after a failed fetch"
        assert len(errors) == N
        assert all(isinstance(e, requests.exceptions.ConnectionError) for e in errors)
        assert idp.calls == 1  # discovery failed once; nobody retried behind it
        assert "k" not in cache[0]
        assert not auth._jwks_flights

        # The next call is a fresh fetch, not an inherited failure.
        idp.fail = False
        idp.calls = 0
        assert _load(*cache) == JWKS
        assert idp.calls == 2


def test_different_keys_do_not_wait_for_each_other():
    caches = [(TTLCache(maxsize=4, ttl=300), threading.Lock()) for _ in range(2)]
    idp = FakeIdP(delay=0.3)
    start = time.monotonic()
    with patch.object(auth.http_client, "get", idp.get):
        threads = [threading.Thread(target=_load, args=c, kwargs={"scope": f"s{i}"}) for i, c in enumerate(caches)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
    assert idp.calls == 4  # independent caches fetch independently...
    assert time.monotonic() - start < 1.0  # ...and in parallel


def test_cache_lock_is_not_held_during_the_fetch(cache):
    """A reader of an unrelated, warm key is not blocked behind a slow fetch."""
    _, lock = cache
    seen = []

    def slow_get(url, **kwargs):
        seen.append(lock.acquire(timeout=1))
        if seen[-1]:
            lock.release()
        response = MagicMock()
        response.json.return_value = {"jwks_uri": "https://idp.example.com/jwks"} if url == URL else JWKS
        return response

    with patch.object(auth.http_client, "get", slow_get):
        _load(*cache)
    assert seen == [True, True]


def test_refresh_caller_never_accepts_a_fetch_that_began_before_it(cache):
    """A fetch begun before the IdP rotated keys must not satisfy a rotation retry."""

    class RotatingIdP(FakeIdP):
        def __init__(self):
            super().__init__(delay=0.3)
            self.version = 0
            self.snapshot = 0

        def get(self, url, **kwargs):
            with self._lock:
                self.calls += 1
                if url == URL:
                    self.snapshot = self.version  # the key set as of when this fetch began
                version = self.snapshot
            time.sleep(self.delay)
            response = MagicMock()
            response.json.return_value = {"jwks_uri": "https://idp.example.com/jwks"} if url == URL else {"keys": [{"kid": f"v{version}"}]}
            return response

    idp = RotatingIdP()
    out = {}
    with patch.object(auth.http_client, "get", idp.get):
        ttl_miss = threading.Thread(target=lambda: out.setdefault("ttl", _load(*cache)))
        ttl_miss.start()
        time.sleep(0.1)  # the TTL-miss fetch is under way
        idp.version = 1  # the IdP rotates while it runs
        refreshed = _load(*cache, force_refresh=True)
        ttl_miss.join(10)
    assert out["ttl"]["keys"][0]["kid"] == "v0"
    assert refreshed["keys"][0]["kid"] == "v1", "the refresh joined a fetch that began before it asked"


def test_a_burst_of_refreshes_shares_exactly_one_fetch(cache):
    idp = FakeIdP()
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _run_concurrently(lambda: _load(*cache, force_refresh=True))
    assert not errors and results == [JWKS] * N
    assert idp.calls == 2  # one discovery + one JWKS for the whole burst


def test_late_refresh_callers_accept_the_fetch_that_began_after_they_asked(cache):
    idp = FakeIdP(delay=0.3)
    results = []
    with patch.object(auth.http_client, "get", idp.get):
        leader = threading.Thread(target=lambda: results.append(_load(*cache, force_refresh=True)))
        leader.start()
        time.sleep(0.1)
        results.append(_load(*cache, force_refresh=True))  # arrives mid-flight, after the leader began
        leader.join(10)
    assert results == [JWKS, JWKS]
    assert idp.calls == 2


def test_refreshes_are_rate_limited_per_key(cache):
    """A bad-signature token cannot make every request hit the IdP."""
    idp = FakeIdP(delay=0)
    with patch.object(auth.http_client, "get", idp.get):
        _load(*cache, force_refresh=True)
        assert idp.calls == 2
        for _ in range(5):
            assert _load(*cache, force_refresh=True) == JWKS
        assert idp.calls == 2, "a refresh inside the cooldown must reuse the keys fetched moments ago"
        auth._jwks_history[("test", "k")]["refresh_start"] -= int((auth._JWKS_REFRESH_COOLDOWN_SECONDS + 1) * 1e9)
        auth._jwks_history[("test", "k")]["start"] = 0
        _load(*cache, force_refresh=True)
        assert idp.calls == 4


def test_a_leader_rechecks_the_cache_before_fetching(cache):
    """A flight that finished between this caller's cache miss and its registration is not repeated."""
    idp = FakeIdP(delay=0)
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
    release = threading.Event()

    class HungIdP(FakeIdP):
        def get(self, url, **kwargs):
            release.wait(10)
            return super().get(url, **kwargs)

    idp = HungIdP(delay=0)
    cache[0]["k"] = JWKS
    leader = threading.Thread(target=_load, args=cache, kwargs={"force_refresh": True})
    with patch.object(auth.http_client, "get", idp.get):
        leader.start()
        time.sleep(0.1)  # a refresh fetch is hanging
        start = time.monotonic()
        with auth.jwks_offline():
            assert _load(*cache) == JWKS  # cached keys: no waiting
            with pytest.raises(auth.JwksNeedsFetch):
                _load(*cache, force_refresh=True)  # would have to wait for the hung fetch
        assert time.monotonic() - start < 0.5
        release.set()
        leader.join(10)


def test_offline_mode_never_fetches(cache):
    idp = FakeIdP(delay=0)
    with patch.object(auth.http_client, "get", idp.get), auth.jwks_offline():
        with pytest.raises(auth.JwksNeedsFetch):
            _load(*cache)
    assert idp.calls == 0


def test_waiters_get_their_own_exception_of_the_same_type_chained_to_the_leaders(cache):
    idp = FakeIdP(fail=True)
    with patch.object(auth.http_client, "get", idp.get):
        results, errors = _run_concurrently(lambda: _load(*cache))
    assert len(errors) == N
    assert all(type(e) is requests.exceptions.ConnectionError for e in errors)
    # The leader raises the original; each of the other N-1 raises its own copy.
    assert len({id(e) for e in errors}) == N
    causes = [e.__cause__ for e in errors if e.__cause__ is not None]
    assert len(causes) == N - 1, "every waiter must chain to the leader's error"
    assert all(type(c) is requests.exceptions.ConnectionError for c in causes)


def test_a_waiter_that_times_out_is_denied(cache, monkeypatch):
    monkeypatch.setattr(auth.config, "OIDC_HTTP_TIMEOUT_SECONDS", -2.5)  # bound = 2 * -2.5 + 5 = 0
    idp = FakeIdP(delay=0.5)
    with patch.object(auth.http_client, "get", idp.get):
        leader = threading.Thread(target=_load, args=cache)
        leader.start()
        time.sleep(0.1)
        with pytest.raises(TimeoutError):
            _load(*cache)
        leader.join(10)
