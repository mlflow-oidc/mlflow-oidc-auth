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


def _load(cache, lock, force_refresh=False):
    return auth._load_jwks(URL, cache=cache, lock=lock, cache_key="k", force_refresh=force_refresh, label="test")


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
    assert idp.calls == 2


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
        threads = [threading.Thread(target=_load, args=c) for c in caches]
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
