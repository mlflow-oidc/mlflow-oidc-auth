import asyncio
import base64
import contextlib
import contextvars
import copy
import hashlib
import json
import logging
import threading
import os
import re
import time
from concurrent.futures import Future
from typing import Any, Callable, Iterator, Optional, Union

import requests
from cachetools import TTLCache
from joserfc import jws, jwt
from joserfc.errors import BadSignatureError, DecodeError, InvalidClaimError, InvalidPayloadError, MissingClaimError
from joserfc.jwk import JWKRegistry, Key
from joserfc.jws import JWSRegistry

from mlflow_oidc_auth import http_client
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.daemon_pool import DaemonThreadPool
from mlflow_oidc_auth.kubernetes import in_cluster_credentials, load_inline_jwks
from mlflow_oidc_auth.logger import get_logger

# TOKEN_PROVIDER_TYPES is imported rather than restated: the registry uses it to decide which
# providers must pin an issuer and a key source, and this module uses it to decide which may
# validate a token. Two copies could disagree, and the dangerous direction is silent — a type
# routed here but never required there is a provider with no ``iss`` check.
from mlflow_oidc_auth.provider_registry import ASYMMETRIC_ALGORITHMS, TOKEN_PROVIDER_TYPES

logger = get_logger()

# Signing algorithms accepted when validating a token.
#
# Passed explicitly so the algorithm is chosen by *us*, never by the token's own header. A JWT
# names its algorithm in an unauthenticated header, so a decoder that trusts that field lets the
# presenter decide how — or whether — their token is verified. RFC 8725 §3.1 is explicit that the
# set must be pinned by the verifier.
#
# The same asymmetric set the provider registry accepts (#308): signatures are checked against
# keys fetched from the provider's JWKS, so a symmetric algorithm has no legitimate use here and
# an unsigned token none at all.
# The ceiling. A provider's own ``allowed_algorithms`` narrows within this set (see
# :func:`_jwt_for`); nothing widens it. There is deliberately no module-level decoder built from
# it any more — one would look like the live verifier while every validation used a per-provider
# decoder instead, so a change made here would appear to take effect and would not.
_ACCEPTED_ALGORITHMS = list(ASYMMETRIC_ALGORITHMS)

# JWKS cache for the deployment-wide ``OIDC_DISCOVERY_URL``. TTL from
# OIDC_JWKS_CACHE_TTL_SECONDS (default 300s). Thread-safe via a lock, since multiple ASGI
# workers validate concurrently.
_jwks_cache: TTLCache = TTLCache(maxsize=1, ttl=config.OIDC_JWKS_CACHE_TTL_SECONDS)
_jwks_cache_lock = threading.Lock()

_JWKS_CACHE_KEY = "jwks"


class _JwksFlight:
    """One JWKS fetch in progress; concurrent callers for the same key wait on it (#244)."""

    __slots__ = ("done", "future", "result", "error", "refresh", "started", "started_wall", "key")

    def __init__(self, refresh: bool = False) -> None:
        # Started by a caller whose signature check failed (key rotation), not by a TTL miss.
        self.refresh = refresh
        self.key: Any = None  # (scope, cache_key), set when registered
        # Monotonic ns at which this fetch began; a refresh caller only accepts a fetch that began
        # after it asked.
        self.started = time.monotonic_ns()
        self.started_wall = time.time()  # the same moment on the wall clock, to compare with a token's ``iat``
        self.done = threading.Event()
        # Completed (never with an exception) when the fetch ends, so an async caller can await
        # it without occupying a thread.
        self.future: Future = Future()
        self.result: Optional[dict] = None
        self.error: Optional[BaseException] = None


class JwksNeedsFetch(Exception):
    """Raised in offline mode (:func:`jwks_offline`) when validating needs the network.

    Not an authentication result: the caller is expected to retry on a thread where blocking is
    acceptable (see :func:`validate_token_async`). Nothing is granted on it, and an uncaught one
    is a refusal like any other validation error.

    Attributes:
        flight: The fetch already in progress that the caller would have to wait for, or None.
        lead: When ``flight`` is None, the fetch that was just registered for the caller to run
            (leadership is claimed on the event loop, so a burst cannot all dispatch to the pool
            before the first of them has registered). The caller must run it with
            :func:`_run_as_leader`, which also guarantees it is released.
    """

    def __init__(self, message: str = "JWKS fetch needed", flight: Optional["_JwksFlight"] = None, lead: Optional["_JwksFlight"] = None) -> None:
        super().__init__(message)
        self.flight = flight
        self.lead = lead


_jwks_offline: contextvars.ContextVar = contextvars.ContextVar("mlflow_oidc_auth_jwks_offline", default=False)
# The flight registered for this thread to run (set only by ``_run_as_leader``).
_jwks_lead: contextvars.ContextVar = contextvars.ContextVar("mlflow_oidc_auth_jwks_lead", default=None)


@contextlib.contextmanager
def jwks_offline() -> Iterator[None]:
    """Within this block, a JWKS fetch (or a wait for one) raises :class:`JwksNeedsFetch` instead.

    Lets the ASGI event loop validate a token whose keys are cached without ever blocking, and
    hand only the tokens that need I/O to a worker thread.

    Returns:
        A context manager; it yields nothing.

    Raises:
        JwksNeedsFetch: From code run inside the block, when it needs a fetch or a wait.
    """
    marker = _jwks_offline.set(True)
    try:
        yield
    finally:
        _jwks_offline.reset(marker)


# A caller whose signature check failed asks for a refresh. At most one refresh fetch per key is
# started in this window: an unauthenticated caller holding a token with a valid issuer and a bad
# signature must not be able to make the server hit the IdP on every request. A token that still
# fails against keys fetched this recently is simply rejected.
_JWKS_REFRESH_COOLDOWN_SECONDS = 5.0

# After a fetch fails, callers fail fast with its error for this long (capped by the HTTP timeout)
# instead of each starting another fetch against an IdP that is down or slow. Fails closed.
_JWKS_FAILURE_BACKOFF_SECONDS = 5.0

# Only the validation that has to *start* a fetch runs here (at most one per key, so this is
# rarely busy); a request that finds a fetch in flight awaits it asynchronously and holds no
# thread. Bounded so a slow IdP can occupy at most these threads; at most ``_BEARER_AUTH_MAX_QUEUED``
# more may wait before further ones are refused with ``BearerAuthSaturated`` (fail closed, and
# retryable: the middleware answers 503).
_BEARER_AUTH_WORKERS = 8
_BEARER_AUTH_EXECUTOR = DaemonThreadPool(_BEARER_AUTH_WORKERS, "mlflow-oidc-bearer-auth")
_BEARER_AUTH_MAX_QUEUED = 64
# Most flights one request will wait out before giving up (it is bounded by the deadline too).
_MAX_FLIGHT_WAITS = 32
_bearer_pending = 0
_bearer_pending_lock = threading.Lock()


class AuthUnavailable(Exception):
    """A bearer token could not be *judged*, as opposed to judged invalid. Nothing is granted.

    Retryable: the middleware answers 503 with ``Retry-After`` rather than 401, so a client does
    not discard a good token because the identity provider is struggling. Raised only for the key
    fetch path (a failed or slow fetch, a full pool) — never for anything about the token itself,
    so an invalid, expired or malformed token stays a 401.
    """


class BearerAuthSaturated(AuthUnavailable):
    """The pool for network-bound bearer validation is full; the token is refused (fail closed, retryable)."""


class JwksUnavailable(AuthUnavailable):
    """The identity provider's keys could not be fetched (network or HTTP error, timeout, backoff)."""


class JwksRefreshSuppressed(JwksUnavailable):
    """A signature the held keys reject, while the refresh window refused a fetch: not judged (retryable)."""


# In-flight fetches and per-key history, keyed by ``(scope, cache_key)``, where ``scope`` names
# the cache the caller uses (stable; not ``id()``, which can be reused). Guarded by
# ``_jwks_flights_lock``, held only for memory operations and never across I/O. It may take a
# cache lock inside it; no cache lock holder ever takes it.
_jwks_flights: dict = {}
# ``{"start": ns a successful fetch began, "refresh_start": ns the last refresh fetch began (whether
# it succeeded or failed), "failure": (ns it failed, the error) of the last failed cache-miss fetch
# since the last success}``.
_jwks_history: dict = {}
_jwks_flights_lock = threading.Lock()

# Per-provider JWKS, keyed by provider id (#313). Separate from the cache above so a rotation
# retry for one issuer cannot evict another's keys: sharing one entry across issuers would mean
# every failed signature refetched whichever provider happened to be there, and two issuers with
# different rotation schedules would thrash each other indefinitely.
_provider_jwks_cache: TTLCache = TTLCache(maxsize=32, ttl=config.OIDC_JWKS_CACHE_TTL_SECONDS)
_provider_jwks_lock = threading.Lock()


def _get_oidc_jwks(force_refresh: bool = False) -> dict:
    """Fetch JWKS from OIDC provider, with TTL-based caching.

    Results are cached for ``OIDC_JWKS_CACHE_TTL_SECONDS`` (default 300s) to
    avoid hitting the OIDC provider on every token validation. ``force_refresh`` is used on
    ``BadSignatureError`` or an unknown ``kid`` to handle key rotation. At most one refresh fetch
    per key per window; inside it the cached keys are used, and an unknown ``kid`` is then answered
    503. See :func:`_load_jwks` for what it guarantees.

    Parameters:
        force_refresh: If True, return keys from a fetch that began after this call, unless a
            refresh succeeded within the last few seconds, in which case those keys are returned.

    Returns:
        The JWKS payload as a JSON-decoded dictionary.

    Raises:
        ValueError: If ``OIDC_DISCOVERY_URL`` is not set.
        JwksNeedsFetch: In offline mode, when the keys would have to be fetched.
        requests.exceptions.RequestException: If the fetch fails.
    """
    if config.OIDC_DISCOVERY_URL is None:
        raise ValueError("OIDC_DISCOVERY_URL is not set in the configuration")

    return _load_jwks(
        config.OIDC_DISCOVERY_URL,
        cache=_jwks_cache,
        lock=_jwks_cache_lock,
        cache_key=_JWKS_CACHE_KEY,
        force_refresh=force_refresh,
        label="the configured OIDC provider",
        scope="oidc",
    )


def _load_jwks(
    url: str,
    *,
    cache: TTLCache,
    lock: threading.Lock,
    cache_key,
    force_refresh: bool,
    label: str,
    direct: bool = False,
    verify: Union[bool, str, None, Callable[[], Union[bool, str]]] = None,
    auth_token: Union[str, None, Callable[[], Optional[str]]] = None,
    scope: str = "default",
) -> dict:
    """Discovery-then-JWKS fetch, cached in ``cache`` under ``cache_key``.

    One implementation for both callers on purpose. They differ only in which cache the result
    lands in, and a deployment silently takes one or the other depending on whether its provider
    names a key source — so two implementations would mean a fix applied to the branch under
    test having no effect on the branch a real deployment runs.

    Concurrent misses for one cache key share a single fetch (#244). The fetch itself runs outside
    every lock, so HTTP I/O never blocks threads that only need a cache hit.

    ``force_refresh`` (a rotation retry after a bad signature) does not clear the cache: the old
    keys stay until a fetch replaces them, and a failed refresh leaves them in place. A refresh
    caller accepts only keys from a fetch that began after it asked (a burst shares one), except
    that within ``_JWKS_REFRESH_COOLDOWN_SECONDS`` of the last successful refresh the cached keys
    are returned and the caller's token is simply rejected against them. After a failed fetch,
    callers fail fast with its error for ``_JWKS_FAILURE_BACKOFF_SECONDS``.

    Parameters:
        url: The discovery document URL, or the key set itself when ``direct``.
        cache: The cache the result lands in.
        lock: The lock guarding ``cache``.
        cache_key: The key within ``cache``.
        force_refresh: Ask for fresh keys, as described above.
        label: Names the source in logs.
        direct: ``url`` is the key set, not a discovery document.
        verify: TLS verification setting, or a callable returning it (called only when a fetch is
            needed); the configured default when None.
        auth_token: A credential to present to the key endpoint, a callable returning one (called
            only when a fetch is needed), or None.
        scope: A stable name for ``cache``. Flights and history are keyed ``(scope, cache_key)``;
            two caches must not share a scope.

    Returns:
        The JWKS payload.

    Raises:
        JwksNeedsFetch: In offline mode, when a fetch or a wait would be needed.
        TimeoutError: Waiting for another caller's fetch took longer than the HTTP timeouts allow.
        requests.exceptions.RequestException: The fetch failed (or failed moments ago).
    """
    if not force_refresh:
        # Hot path: a fresh cached entry is answered under the cache's own lock only, without taking
        # the flights lock that serialises misses and refreshes.
        with lock:
            hit = cache.get(cache_key)
        if hit is not None:
            return hit
    flight_key = (scope, cache_key)
    asked_at = time.monotonic_ns()
    # A refresh inside one validation accepts a fetch completed since that validation began (a cold
    # cache followed by a bad signature is one fetch, not two). That start is used for this comparison
    # only (``fresh_enough``, and whether a flight began before the caller asked); the cooldown and the
    # failure backoff are judged against the current time, however long this validation has waited.
    asked_at = min(asked_at, _jwks_validation_started.get() or asked_at)
    offline = _jwks_offline.get()
    # One deadline for everything this call waits for, however many flights it waits out.
    deadline = time.monotonic() + _jwks_wait_limit()
    while True:
        now_ns = time.monotonic_ns()
        with _jwks_flights_lock:
            history = _jwks_history.get(flight_key, {})
            with lock:
                cached = cache.get(cache_key)
            if force_refresh:
                # Fresh keys are wanted: whatever is cached is accepted only if it came from a
                # fetch that began after this caller asked (a burst of refreshes shares one), or
                # if a refresh was started so recently that another would be a free amplifier.
                fresh_enough = history.get("start", 0) > asked_at
                if cached is not None and (
                    fresh_enough
                    or now_ns - history.get("refresh_start", -(10**18)) < _JWKS_REFRESH_COOLDOWN_SECONDS * 1e9
                    # An IdP that is failing: do not add a refresh to it. The caller is answered
                    # against the keys already held, so its token is simply judged by them.
                    or _failed_recently(history, now_ns)
                ):
                    if not fresh_enough:
                        suppressed = _jwks_refresh_suppressed.get()
                        if suppressed is not None:
                            suppressed["yes"] = True  # the refresh was refused by the window, not performed
                            suppressed["fetched_wall"] = history.get("fetched_wall")  # when the keys held were fetched
                    return cached
            elif cached is not None:
                return cached
            flight = _jwks_flights.get(flight_key)
            leader = flight is None
            recent_failure = None
            if flight is not None and flight is _jwks_lead.get():
                leader = True  # registered for this very call on the event loop
            elif leader:
                failure = history.get("failure")
                if _failed_recently(history, now_ns):
                    recent_failure = failure[1]
                else:
                    flight = _JwksFlight(refresh=force_refresh)
                    flight.key = flight_key
                    _jwks_flights[flight_key] = flight
                    if offline:
                        raise JwksNeedsFetch("JWKS fetch needed", lead=flight)
        if recent_failure is not None:
            raise _copy_error(recent_failure) from recent_failure
        if leader:
            break
        if offline or _jwks_lead.get() is not None:
            # On the event loop, or on a pool thread that is itself a leader: never block here. The
            # async layer waits for this flight without holding a thread.
            raise JwksNeedsFetch("JWKS fetch in progress", flight=flight)
        if force_refresh and flight.started <= asked_at:
            # This flight began before the caller asked for fresh keys, so its result may be the
            # pre-rotation set. Let it finish, then re-evaluate against what it left behind.
            _await_jwks_flight(flight, ignore_error=True, deadline=deadline)
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for JWKS fetches already in progress")
            continue
        # Single flight (#244): one fetch per key is already under way, so wait for it instead of
        # sending the IdP another. Nothing is granted on the strength of a failed fetch.
        return _await_jwks_flight(flight, deadline=deadline)

    try:
        # The fetch begins now, not when the flight was registered (on the loop, for a pool leader):
        # a refresh in the same validation accepts a fetch that began after the validation did.
        flight.started = time.monotonic_ns()
        flight.started_wall = time.time()
        jwks = _fetch_jwks(url, label=label, direct=direct, verify=verify, auth_token=auth_token)
        with lock:
            cache[cache_key] = jwks
        flight.result = jwks
        return jwks
    except BaseException as e:
        flight.error = e
        raise
    finally:
        # Recorded and removed before waiters are released, so a call arriving after a failure
        # starts a fresh fetch rather than inheriting the failed flight.
        with _jwks_flights_lock:
            record = _jwks_history.setdefault(flight_key, {})
            if flight.error is None:
                record["start"] = flight.started
                record["fetched_wall"] = flight.started_wall
                record.pop("failure", None)
                if flight.refresh:
                    record["refresh_start"] = flight.started
            else:
                if flight.refresh:
                    # A failed refresh starts the same window as a successful one: at most one refresh
                    # fetch per key per ``_JWKS_REFRESH_COOLDOWN_SECONDS``, whatever its outcome, so a
                    # stream of bad-signature tokens cannot keep an IdP that is down busy. Inside it,
                    # callers are judged against the keys already held.
                    record["refresh_start"] = flight.started
                with lock:
                    empty = cache.get(cache_key) is None
                if empty:
                    # Backoff is for a failed fetch that leaves nothing to judge by, whether it was a
                    # plain miss or a refresh after the TTL lapsed: a burst of bad-signature tokens
                    # must cost one fetch per window and fail fast otherwise. A failed refresh with
                    # keys still cached is not recorded: valid tokens keep working against them.
                    record["failure"] = (time.monotonic_ns(), _copy_error(flight.error))
            if _jwks_flights.get(flight_key) is flight:
                del _jwks_flights[flight_key]
        _release_flight(flight)


def _release_flight(flight: _JwksFlight) -> None:
    """Wake everyone waiting on ``flight``, once; safe to call again or against a racing release.

    Parameters:
        flight: The flight to release (its ``done`` event is set and its future resolved).
    """
    flight.done.set()
    if not flight.future.done():
        try:
            flight.future.set_result(None)
        except Exception:  # lost a race with another release; nothing left to wake
            pass


def _failed_recently(history: dict, now_ns: int) -> bool:
    """Whether a cache-miss fetch for this key failed within the backoff window (see ``_JWKS_FAILURE_BACKOFF_SECONDS``).

    Parameters:
        history: The key's record in ``_jwks_history``.
        now_ns: The current ``time.monotonic_ns()`` (not when a validation began).

    Returns:
        True while the recorded failure is recent enough that another fetch should not be started.
    """
    failure = history.get("failure")
    return failure is not None and now_ns - failure[0] < min(_JWKS_FAILURE_BACKOFF_SECONDS, float(config.OIDC_HTTP_TIMEOUT_SECONDS)) * 1e9


def _abandon_flight(flight: _JwksFlight) -> None:
    """Release a registered flight whose fetch never ran (or already ended; idempotent).

    Waiters are woken without keys or an error; async ones retry inline and re-evaluate, and a
    blocked one fails closed (:func:`_await_jwks_flight`).

    Parameters:
        flight: The registered flight to release.
    """
    with _jwks_flights_lock:
        if _jwks_flights.get(flight.key) is flight:
            del _jwks_flights[flight.key]
    _release_flight(flight)


def _run_as_leader(validator: Callable[[str], Any], token: str, flight: _JwksFlight) -> Any:
    """Run ``validator(token)`` as the leader of ``flight``, releasing it whatever happens.

    Parameters:
        validator: The synchronous validation to run.
        token: The bearer token.
        flight: The flight this call was registered to run.

    Returns:
        What ``validator`` returned.

    Raises:
        Exception: Whatever ``validator`` raised; the flight is released first.
    """
    marker = _jwks_lead.set(flight)
    try:
        return validator(token)
    finally:
        _jwks_lead.reset(marker)
        _abandon_flight(flight)


def _jwks_wait_limit() -> float:
    """Longest a caller may wait on other callers' fetches: discovery then JWKS, each bounded by the HTTP timeout, plus slack.

    Returns:
        The wait limit in seconds: twice ``OIDC_HTTP_TIMEOUT_SECONDS`` plus 5.
    """
    return 2 * float(config.OIDC_HTTP_TIMEOUT_SECONDS) + 5


class JwksFetchPermanent(Exception):
    """The key source is misconfigured: retrying cannot help, so tokens are refused (401), never a 503.

    Attributes:
        status: The HTTP status the key source answered (a 3xx or a 4xx), when that is the fault.
    """

    status = None


class JwksFetchFailed(requests.exceptions.RequestException):
    """A fetch that did not produce keys, for a reason that may clear: a 503, never a 401.

    Also stands in for a fetch error that cannot be copied, so waiters still see a fetch failure.

    Attributes:
        status: The HTTP status the key source answered, when it answered one.
    """

    status = None


def _copy_error(error: BaseException) -> BaseException:
    """A fresh instance of ``error`` (same type, no traceback), so no two raisers share one.

    Parameters:
        error: The exception a fetch failed with.

    Returns:
        A copy of it; when it cannot be copied, a :class:`JwksFetchFailed` that names its type.
    """
    try:
        fresh = copy.copy(error)
        fresh.__traceback__ = None
        return fresh
    except Exception:
        return JwksFetchFailed(f"JWKS fetch failed: {type(error).__name__}")


def _await_jwks_flight(flight: _JwksFlight, ignore_error: bool = False, deadline: Optional[float] = None) -> Optional[dict]:
    """Wait (bounded) for another caller's fetch and return its keys, or raise.

    Each waiter raises its own copy of the leader's exception, chained to it: the type survives
    for callers that branch on it, and waiters do not mutate one shared traceback. A wait that
    times out denies — it never yields empty or stale keys.

    Parameters:
        flight: The fetch to wait for.
        ignore_error: Return None instead of raising when the fetch failed or timed out. Used
            to wait out an older fetch whose result is not wanted anyway.
        deadline: ``time.monotonic()`` value to stop waiting at; the full wait limit from now
            when None.

    Returns:
        The fetched key set; None only when ``ignore_error`` and the fetch did not succeed.

    Raises:
        TimeoutError: The wait passed ``deadline`` (by default ``2 * OIDC_HTTP_TIMEOUT_SECONDS + 5`` seconds).
        BaseException: A copy, of the same type, of the error the fetch failed with.
        JwksFetchFailed: The fetch ended with neither keys nor an error (it was abandoned).
    """
    limit = max(0.0, deadline - time.monotonic()) if deadline is not None else _jwks_wait_limit()
    if not flight.done.wait(limit):
        if ignore_error:
            return None
        raise TimeoutError("timed out waiting for a JWKS fetch already in progress")
    if flight.error is not None:
        if ignore_error:
            return None
        raise _copy_error(flight.error) from flight.error
    if flight.result is None:
        raise JwksFetchFailed("JWKS fetch ended without a key set")
    return flight.result


def _fetch_jwks(
    url: str,
    *,
    label: str,
    direct: bool,
    verify: Union[bool, str, None, Callable[[], Union[bool, str]]],
    auth_token: Union[str, None, Callable[[], Optional[str]]],
) -> dict:
    """The network half of :func:`_load_jwks`. Never called with a lock held.

    Timeouts are essential: without them a hung IdP holds request threads until the OS-level TCP
    timeout (~2 minutes), and authentication failures cascade.

    Parameters:
        url: The discovery document URL, or the key set itself when ``direct``.
        label: Names the source in logs.
        direct: ``url`` is the key set, not a discovery document.
        verify: TLS verification setting, or a callable returning it; the configured default when None.
        auth_token: A credential to present, a callable returning one, or None.

    Returns:
        The decoded JWKS payload.

    Raises:
        JwksFetchFailed: A non-2xx answer, or a 2xx body that is not JSON or not the expected shape.
        JwksFetchPermanent: The JSON discovery document names no ``jwks_uri`` (or a fault of the URL or TLS).
        requests.exceptions.RequestException: A request failed.
    """
    timeout = config.OIDC_HTTP_TIMEOUT_SECONDS
    # Resolved inside the classified ``try`` below, only now that a fetch is certain: reading a
    # cluster's CA or token is file I/O that a cache hit must not pay for, and a missing CA bundle
    # (a ``ValueError``) is configuration, answered like any other permanent fault.
    try:
        try:
            if callable(verify):
                verify = verify()
            if callable(auth_token):
                auth_token = auth_token()
        except OSError as e:
            # The cluster's CA bundle or credential could not be read (missing, unreadable): this server's
            # own configuration, which a retry does not fix. Logged once, by the permanent-fault handler below.
            raise JwksFetchPermanent(f"JWKS source for {label} is misconfigured: {type(e).__name__}") from e
        if verify is None:
            verify = config.OIDC_VERIFY_SSL
        # Only sent when there is one: the API server needs the pod's credential, a public IdP must
        # never be handed it, and the ordinary call keeps its exact shape.
        extra = {"headers": {"Authorization": f"Bearer {auth_token}"}} if auth_token else {}
        if direct:
            # ``url`` is already the key set — a cluster that does not serve discovery anonymously
            # but whose JWKS endpoint is known (#314).
            jwks_uri = url
        else:
            logger.debug("Fetching OIDC discovery metadata for %s", label)
            metadata = _get_json(url, timeout=timeout, verify=verify, **extra)
            if not isinstance(metadata, dict):
                raise JwksFetchFailed(
                    f"OIDC discovery metadata for {label} is not a JSON object"
                )  # a shapeless 200 may be a gateway's page: logged below, retried
            jwks_uri = metadata.get("jwks_uri")
            if not jwks_uri:
                raise JwksFetchPermanent(f"No jwks_uri found in OIDC discovery metadata for {label}")  # logged by the handler below, once per window

        logger.debug("Fetching JWKS from %s", jwks_uri)
        # Redirects are not followed on either fetch: this decides which signatures are valid,
        # so a 302 must be a visible configuration error rather than a silent change of source.
        jwks = _get_json(jwks_uri, timeout=timeout, verify=verify, **extra)
        if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
            raise JwksFetchFailed(f"JWKS source for {label} did not return a key set")  # as above: not a verdict, logged below
        _source_answered_ok(label)
        return jwks
    except requests.exceptions.SSLError as e:
        if _ssl_fault_is_permanent(e):
            # A certificate that does not verify, or one for another host, is configuration.
            _log_permanent_fetch_fault(label, e)
            raise JwksFetchPermanent(f"JWKS source for {label} is misconfigured: {type(e).__name__}") from e
        # A handshake reset or an unexpected EOF is the network, not the certificate.
        _log_transient_fetch_fault(label, e)
        raise JwksFetchFailed(f"JWKS fetch failed: {type(e).__name__}") from e
    except requests.exceptions.ProxyError as e:
        # Only proxy authentication (407) is configuration. A proxy that is down, refuses the
        # connection or resets it is the network, and clears by itself.
        if _proxy_fault_is_permanent(e):
            _log_permanent_fetch_fault(label, e)
            raise JwksFetchPermanent(f"JWKS source for {label} is misconfigured: {type(e).__name__}") from e
        _log_transient_fetch_fault(label, e)
        raise JwksFetchFailed(f"JWKS fetch failed: {type(e).__name__}") from e
    except (
        requests.exceptions.ConnectionError,
        requests.exceptions.Timeout,
        requests.exceptions.ChunkedEncodingError,
        requests.exceptions.ContentDecodingError,
        ConnectionError,
        TimeoutError,
        JwksFetchFailed,
    ) as e:
        # The IdP could not be reached or answered with a server fault: transient and retryable.
        # Every one of them ends as a 503. ``requests``' connection errors and timeouts already map
        # to one; the rest (a broken or undecodable body, a bare ``ConnectionResetError``) are wrapped
        # here, so no transient class depends on a later ``except`` knowing about it.
        _log_transient_fetch_fault(label, e)
        if isinstance(e, (JwksFetchFailed, requests.exceptions.ConnectionError, requests.exceptions.Timeout, TimeoutError)):
            raise
        raise JwksFetchFailed(f"JWKS fetch failed: {type(e).__name__}") from e
    except JwksFetchPermanent as e:
        failure = _judge_status_fault(label, e)
        if isinstance(failure, JwksFetchPermanent):
            _log_permanent_fetch_fault(label, failure)
        else:
            _log_transient_fetch_fault(label, failure)
        if failure is e:
            raise
        raise failure from e
    except requests.exceptions.HTTPError as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        failure = _judge_status_fault(label, _status_fault(status))
        if isinstance(failure, JwksFetchPermanent):
            _log_permanent_fetch_fault(label, failure)
        else:
            _log_transient_fetch_fault(label, failure)
        raise failure from e
    except (requests.exceptions.RequestException, ValueError) as e:
        # A fault that retrying cannot fix (a bad URL, a 4xx, a body that is not JSON): the token is
        # refused, and the operator is told which provider is misconfigured.
        _log_permanent_fetch_fault(label, e)
        raise JwksFetchPermanent(f"JWKS source for {label} is misconfigured: {type(e).__name__}") from e
    except OSError as e:
        # Raised outside ``requests`` (creating the TLS context from the OS trust store, a socket under it): a
        # certificate that does not verify is configuration, anything else is the environment and may clear.
        if _ssl_fault_is_permanent(e):
            _log_permanent_fetch_fault(label, e)
            raise JwksFetchPermanent(f"JWKS source for {label} is misconfigured: {type(e).__name__}") from e
        _log_transient_fetch_fault(label, e)
        raise JwksFetchFailed(f"JWKS fetch failed: {type(e).__name__}") from e


_CERT_FAULT_PATTERN = re.compile(r"certificate_verify_failed|certificate verify failed|hostname mismatch|hostname .* (?:doesn't|does not) match", re.IGNORECASE)
_PERMANENT_SSL_REASONS = frozenset(
    {
        "WRONG_VERSION_NUMBER",
        "UNKNOWN_PROTOCOL",
        "UNSUPPORTED_PROTOCOL",
        "NO_PROTOCOLS_AVAILABLE",
        "NO_SHARED_CIPHER",
        "NO_CIPHERS_AVAILABLE",
        "TLSV1_ALERT_PROTOCOL_VERSION",
        "SSLV3_ALERT_HANDSHAKE_FAILURE",
        "TLSV1_ALERT_INSUFFICIENT_SECURITY",
        "HTTPS_PROXY_REQUEST",
        "HTTP_REQUEST",
    }
)
_SSL_NEGOTIATION_PATTERN = re.compile(
    r"wrong[_ ]version[_ ]number|unknown[_ ]protocol|unsupported[_ ]protocol|handshake[_ ]failure|no[_ ]shared[_ ]cipher|alert[_ ]protocol[_ ]version",
    re.IGNORECASE,
)
# What a proxy that wants credentials answers a CONNECT with, as urllib3 words it. A port number such as 8407 never matches.
_PROXY_AUTH_PATTERN = re.compile(r"tunnel connection failed:\s*407\b", re.IGNORECASE)


def _causes(error: BaseException):
    """``error`` and everything it wraps (cause, context, exception arguments, ``reason``), each once.

    Parameters:
        error: The exception to start from.

    Returns:
        A generator of the exceptions reachable from ``error``, including itself.
    """
    seen, pending = set(), [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend([current.__cause__, current.__context__])
        pending.extend(a for a in getattr(current, "args", ()) if isinstance(a, BaseException))
        reason = getattr(current, "reason", None)
        if isinstance(reason, BaseException):
            pending.append(reason)


def _proxy_fault_is_permanent(error: BaseException) -> bool:
    """Whether a ``ProxyError`` is the proxy refusing our credentials (HTTP 407 on CONNECT), judged from the wrapped cause.

    Parameters:
        error: The ``requests`` proxy error.

    Returns:
        True for proxy authentication (configuration); False for a proxy that is down or resets (transient).
    """
    return any(_PROXY_AUTH_PATTERN.search(str(c)) for c in _causes(error) if isinstance(c, OSError))


def _ssl_fault_is_permanent(error: BaseException) -> bool:
    """Whether an ``SSLError`` is a certificate or hostname verification failure (retrying cannot fix it).

    Parameters:
        error: The ``requests`` SSL error; its causes are inspected, since ``requests`` wraps urllib3's.

    Returns:
        True for a failed certificate verification or a hostname mismatch; False for a handshake reset,
        an unexpected EOF and the like (transient).
    """
    import ssl

    for current in _causes(error):
        if isinstance(current, (ssl.SSLCertVerificationError, ssl.CertificateError)) or _CERT_FAULT_PATTERN.search(str(current)):
            return True
        # The library's own reason code where there is one (``ssl.SSLError.reason``): a protocol or
        # cipher the two ends cannot agree on is configuration, not a passing fault.
        reason = getattr(current, "reason", None) if isinstance(current, ssl.SSLError) else None
        if isinstance(reason, str) and reason.upper() in _PERMANENT_SSL_REASONS:
            return True
        if _SSL_NEGOTIATION_PATTERN.search(str(current)):
            return True
    return False


def _status_fault(status: Optional[int]) -> BaseException:
    """The fault for a key source's non-2xx answer.

    A redirect, or a 4xx other than 408, 425 and 429, is what a wrong URL looks like: it fails fast as
    :class:`JwksFetchPermanent` (tokens are refused with a 401 and the operator sees an ERROR line naming the
    status, once per window). A 5xx, 408, 425, 429 or an unknown status is the source's current state, not a
    verdict on a token: :class:`JwksFetchFailed` (a retryable 503).

    Parameters:
        status: The HTTP status, or None when the answer carried none.

    Returns:
        The exception to raise.
    """
    wrong_url = isinstance(status, int) and 300 <= status < 500 and status not in _TRANSIENT_STATUSES
    failure: BaseException = JwksFetchPermanent(f"JWKS source answered {status}") if wrong_url else JwksFetchFailed(f"JWKS source answered {status}")
    failure.status = status if isinstance(status, int) else None  # type: ignore[attr-defined]
    return failure


def _get_json(url: str, **kwargs: Any) -> Any:
    """GET ``url`` (never following redirects) and decode its JSON body, classifying failures.

    Parameters:
        url: What to fetch.
        kwargs: Passed to the HTTP client (timeout, verify, headers).

    Returns:
        The decoded body.

    Raises:
        JwksFetchPermanent: A 3xx, or a 4xx other than 408, 425 and 429 (``status`` is set): a wrong URL.
        JwksFetchFailed: A 5xx, 408, 425 or 429 answer (``status`` is set): retryable. Also a 2xx body that is not JSON (no status): retryable, logged at ERROR (throttled).
        requests.exceptions.RequestException: Transport failures, classified by the caller.
    """
    response = http_client.get(url, allow_redirects=False, **kwargs)
    status = getattr(response, "status_code", 200)
    if isinstance(status, int) and not 200 <= status < 300:
        raise _status_fault(status)
    try:
        return response.json()
    except ValueError as e:  # includes requests' JSONDecodeError: an HTML or truncated body
        # A 200 that is not JSON is most often a gateway or login page in front of the source: it may clear.
        raise JwksFetchFailed("JWKS source returned a body that is not JSON") from e


# Not 5xx but still "try again": too many requests, request timeout, too early.
_TRANSIENT_STATUSES = frozenset({408, 425, 429})
# A source that answers 401, 403 or 404 is usually a wrong URL, but a gateway or an API server can answer them for
# a while (its own auth backend restarting, a route not yet registered). They count as transient for the first few
# consecutive answers of one source and permanent after that, until the source answers once with a key set.
_LEDGER_STATUSES = frozenset({401, 403, 404})
_LEDGER_TRANSIENT_ANSWERS = 3
_source_ledger: dict = {}
_source_ledger_lock = threading.Lock()


def _judge_status_fault(label: str, failure: BaseException) -> BaseException:
    """Soften the first answers of 401, 403 and 404 from one key source to retryable ones.

    Parameters:
        label: The key source (provider or cluster) the fault belongs to.
        failure: The fault :func:`_status_fault` classified.

    Returns:
        ``failure`` itself, or a :class:`JwksFetchFailed` carrying the same ``status`` while the source has
        answered 401, 403 or 404 at most ``_LEDGER_TRANSIENT_ANSWERS`` times in a row.
    """
    status = getattr(failure, "status", None)
    if not isinstance(failure, JwksFetchPermanent) or status not in _LEDGER_STATUSES:
        return failure
    with _source_ledger_lock:
        count = _source_ledger.get(label, 0) + 1
        _source_ledger[label] = count
    if count > _LEDGER_TRANSIENT_ANSWERS:
        return failure
    softened = JwksFetchFailed(f"JWKS source answered {status}")
    softened.status = status  # type: ignore[attr-defined]
    return softened


def _source_answered_ok(label: str) -> None:
    """Forget the consecutive 401, 403 and 404 answers of a source that has just served a key set.

    Parameters:
        label: The key source.
    """
    with _source_ledger_lock:
        _source_ledger.pop(label, None)


_fetch_fault_log: dict = {}
_fetch_fault_log_lock = threading.Lock()


def _log_transient_fetch_fault(label: str, error: BaseException) -> None:
    """Log a transient fetch failure: ERROR once a minute per source, DEBUG after (an outage must not flood the log).

    Parameters:
        label: The key source (provider or cluster) that failed.
        error: The failure; its text is logged, never a token.
    """
    now = time.monotonic()
    with _fetch_fault_log_lock:
        last = _fetch_fault_log.get(("transient", label))
        loud = last is None or now - last >= 60.0
        if loud:
            _fetch_fault_log[("transient", label)] = now
    logger.log(logging.ERROR if loud else logging.DEBUG, "Failed to fetch JWKS for %s: %s", label, error)


def _log_permanent_fetch_fault(label: str, error: BaseException) -> None:
    """Name the provider whose key source is misconfigured: ERROR once a minute per source, DEBUG after.

    Parameters:
        label: The key source (provider or cluster) that cannot be used.
        error: The fault; its ``status`` (when set) and class name are logged.
    """
    now = time.monotonic()
    with _fetch_fault_log_lock:
        last = _fetch_fault_log.get(label)
        loud = last is None or now - last >= 60.0
        if loud:
            _fetch_fault_log[label] = now
    status = getattr(error, "status", None)
    if loud and status is not None:
        logger.error("The key source for %s answered %s; check the URL (tokens are refused until it is fixed)", label, status)
    elif loud:
        logger.error("JWKS source for %s cannot be used (not retryable, tokens are refused): %s", label, type(error).__name__)
    else:
        logger.debug("JWKS source for %s still cannot be used: %s", label, type(error).__name__)


def _get_provider_jwks(provider, force_refresh: bool = False) -> dict:
    """Fetch the JWKS for one provider, cached per provider id (#313).

    A provider that names no key source of its own inherits the deployment-wide
    ``OIDC_DISCOVERY_URL``, so it goes through :func:`_get_oidc_jwks` and shares that cache —
    which is what keeps a single-provider deployment behaving exactly as before.

    Parameters:
        provider: The resolved :class:`ProviderConfig`.
        force_refresh: Return keys fetched after this call (see :func:`_load_jwks`; the cached
            keys are kept until then, and returned if a refresh succeeded moments ago). Used on
            ``BadSignatureError`` to pick up a rotated key — and only ever for the provider whose
            signature failed.

    Returns:
        The JWKS payload.

    Raises:
        JwksNeedsFetch: In offline mode, when the keys would have to be fetched.
        requests.exceptions.RequestException: If the fetch fails.
    """
    # A cluster's keys may be written into configuration rather than fetched (#314): the only
    # mode that works when the API server is unreachable from wherever MLflow runs, and the only
    # one with no network in the authentication path at all.
    if getattr(provider, "jwks_inline", None):
        # Parsed once and kept, rather than re-read on every request. It is immutable
        # configuration, and this is the mode whose whole point is that it does no work in the
        # authentication path.
        # Keyed on the material as well as the id: two key sets configured under one provider id
        # — a rotation, or a second deployment reusing the id — must not serve each other's keys.
        cache_key = (provider.id, "jwks_inline", hashlib.sha256(str(provider.jwks_inline).encode()).hexdigest())
        with _provider_jwks_lock:
            cached = _provider_jwks_cache.get(cache_key)
        if cached is not None:
            return cached

        parsed = load_inline_jwks(provider.jwks_inline)
        with _provider_jwks_lock:
            _provider_jwks_cache[cache_key] = parsed
        return parsed

    # A known key-set URL, for a cluster whose discovery document is not anonymously readable —
    # the common case, since system:service-account-issuer-discovery is rarely bound to
    # system:unauthenticated.
    if getattr(provider, "jwks_uri", None):
        return _load_jwks(
            provider.jwks_uri,
            cache=_provider_jwks_cache,
            lock=_provider_jwks_lock,
            cache_key=(provider.id, provider.jwks_uri),
            scope="provider",
            force_refresh=force_refresh,
            label=f"provider {provider.id}",
            direct=True,
            verify=lambda: _verify_for(provider),
            # The only path that presents the pod's own credential: this URL comes from the
            # operator's configuration. It is deliberately not sent on the discovery path, where
            # the second request goes to whatever host the discovery *body* names.
            auth_token=lambda: _in_cluster_token(provider),
        )

    if not provider.discovery_url:
        # A provider that names no source of its own inherits the deployment-wide one. Only the
        # synthesised legacy provider can be in this state, and only when OIDC_DISCOVERY_URL is
        # itself unset — with it set, that provider carries it and takes the cache below.
        return _get_oidc_jwks(force_refresh=force_refresh)

    # Keyed on the source as well as the id, so repointing a provider at a different IdP does
    # not keep serving the previous one's keys for the rest of the TTL.
    return _load_jwks(
        provider.discovery_url,
        cache=_provider_jwks_cache,
        lock=_provider_jwks_lock,
        cache_key=(provider.id, provider.discovery_url),
        scope="provider",
        force_refresh=force_refresh,
        label=f"provider {provider.id}",
        verify=lambda: _verify_for(provider),
    )


def _verify_for(provider):
    """TLS verification for this provider's key fetch.

    A cluster's API server presents a certificate signed by the cluster CA, which no public trust
    store knows, so a CA bundle is a *stricter* setting than the default rather than a looser one
    — it names the single authority allowed to sign, instead of every public root.
    """
    ca_bundle = getattr(provider, "ca_bundle_path", None)
    if ca_bundle:
        return ca_bundle
    if getattr(provider, "in_cluster", False):
        _, ca = in_cluster_credentials()
        if ca:
            return ca
        # Never fall through to the global flag here. OIDC_VERIFY_SSL is commonly set False to
        # work around a private-CA IdP, and inheriting it would mean fetching a cluster's signing
        # keys — and presenting the pod's credential — over an unverified connection. Whoever can
        # answer for the API server's address would then choose which tokens are valid.
        raise ValueError(
            f"Provider '{provider.id}' fetches keys in-cluster but no CA bundle is available: mount "
            "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt or set 'ca_bundle_path'"
        )
    return config.OIDC_VERIFY_SSL


def _in_cluster_token(provider):
    """The pod's own service-account token, when this provider fetches from the API server.

    Kubernetes does not serve ``/openid/v1/jwks`` anonymously on most clusters, so the fetch has
    to authenticate as something — and the pod already holds a credential for exactly this.
    """
    if not getattr(provider, "in_cluster", False):
        return None
    token, _ = in_cluster_credentials()
    if token is None:
        logger.warning(
            "Provider '%s' is configured with in_cluster key fetching, but no service-account token is mounted; "
            "MLflow does not appear to be running in a cluster",
            provider.id,
        )
    return token


def _unverified_issuer(token: str) -> str | None:
    """Read ``iss`` from a token **without verifying anything**.

    This is the one place unverified token content is read, and it is read for exactly one
    purpose: choosing which validator to apply. That is safe only because the choice can never
    grant anything — an unrecognised value selects no validator and the token is refused, and a
    recognised one selects a provider whose keys, algorithms, issuer and audience are then all
    enforced. Nothing here is trusted; it is a lookup key.
    """
    try:
        payload = token.split(".")[1]
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        issuer = json.loads(decoded).get("iss")
    except Exception:
        return None
    return issuer if isinstance(issuer, str) else None


def resolve_token_provider(token: str):
    """The provider whose policy applies to ``token``. See :func:`_resolve_provider`."""
    return _resolve_provider(token)


def _resolve_provider(token: str):
    """Pick the provider whose validator applies to ``token``.

    A deployment with one provider has nothing to choose between: the single validator applies,
    and no unverified token content is consulted at all. This is also what keeps every existing
    single-provider deployment byte-for-byte unchanged.

    With more than one, the token's unverified ``iss`` selects the provider by **exact match**,
    and an issuer that matches nothing is refused. There is deliberately no fallback validator:
    a default would be the one an attacker aims at, since reaching it requires only an ``iss``
    that matches nothing.

    Raises:
        ValueError: If no provider matches, or the registry has none at all.
    """
    providers = [provider for provider in config.AUTH_PROVIDERS.providers if provider.type in TOKEN_PROVIDER_TYPES]
    if not providers:
        raise ValueError("No token-validating provider is configured")

    if len(providers) == 1:
        return providers[0]

    issuer = _unverified_issuer(token)
    if not issuer:
        raise ValueError("Token carries no issuer, and this deployment has more than one provider to choose between")

    for provider in providers:
        if provider.issuer and provider.issuer == issuer:
            return provider

    # Deliberately not logged with the issuer at error level in a way that would let an
    # unauthenticated caller fill the log with arbitrary strings; debug carries the detail.
    logger.debug("No configured provider claims issuer %r", issuer)
    raise ValueError("Token issuer does not match any configured provider")


def _claims_options_for(provider) -> dict | None:
    """Build the claims constraints for one provider.

    Audience is required of every explicitly configured provider (the registry refuses an entry
    without one), so a multi-provider deployment always pins it. The synthesised ``default``
    provider may carry none, which is the pre-#313 behaviour for a deployment that never set
    ``OIDC_AUDIENCE``, preserved so upgrading changes nothing.

    ``exp`` is essential for every provider (#356). The expiry check alone is a no-op when the
    claim is absent, so without this a token minted with no ``exp`` validates forever. The only
    way out is a provider that sets ``allow_tokens_without_expiry`` — refused by the registry on
    anything but a token provider, and logged at load — for legacy Kubernetes service-account
    tokens, which carry no ``exp`` at all.
    """
    options = {}
    if not getattr(provider, "allow_tokens_without_expiry", False):
        options["exp"] = {"essential": True}
    if provider.audience:
        options["aud"] = {"essential": True, "value": provider.audience}
    if provider.issuer:
        options["iss"] = {"essential": True, "value": provider.issuer}
    return options or None


# The largest compact token accepted, in bytes. The per-segment limits below are raised to it so
# the only size bound is this one: joserfc's defaults (512-byte header, 1024-byte signature) would
# refuse a header carrying an ``x5c`` chain or an RSA-8192 signature that has always validated.
_MAX_TOKEN_LENGTH = 256000


class _ClaimsRegistry(jwt.JWTClaimsRegistry):
    """joserfc's claim checks, with ``iss``, ``sub`` and ``aud`` held to the rules they have always had.

    ``exp``, ``nbf`` and ``iat`` use joserfc's checks unchanged: they accept exactly what was
    accepted before. joserfc additionally requires ``iss``, ``sub`` and ``aud`` to be strings
    even when nothing is configured for them; those three are compared here only against a
    configured value, as before, so a token that validated before still validates and one that
    was refused is still refused.
    """

    def validate(self, claims: dict[str, Any]) -> None:
        """Check essential claims, then every claim present.

        An essential claim must be present *and* non-empty: ``""``, ``0``, ``[]`` and ``False``
        are refused as invalid, not accepted as present.

        Raises:
            MissingClaimError: An essential claim is absent.
            InvalidClaimError: An essential claim is empty, or a claim fails its check.
            joserfc.errors.ExpiredTokenError: ``exp`` has passed.
        """
        for name, option in self.options.items():
            if option.get("essential"):
                if name not in claims:
                    raise MissingClaimError(name)
                if not claims.get(name):
                    raise InvalidClaimError(name)
        super().validate(claims)

    def _expected(self, name: str) -> list | None:
        option = self.options.get(name) or {}
        values = option.get("values")
        if not values and option.get("value"):
            values = [option["value"]]
        return values or None

    def validate_iss(self, value: Any) -> None:
        """``iss`` must equal the configured issuer, when one is configured."""
        expected = self._expected("iss")
        if expected and value not in expected:
            raise InvalidClaimError("iss")

    def validate_sub(self, value: Any) -> None:
        """``sub`` must equal a configured value, when one is configured (none is, today)."""
        expected = self._expected("sub")
        if expected and value not in expected:
            raise InvalidClaimError("sub")

    def validate_aud(self, value: Any) -> None:
        """At least one of the token's audiences must be the configured audience.

        ``aud`` may be a string or a list. With no audience configured it is not checked.
        """
        expected = self._expected("aud")
        if not expected or not value:
            return
        audiences = value if isinstance(value, list) else [value]
        if not any(candidate in audiences for candidate in expected):
            raise InvalidClaimError("aud")


class _ValidatedClaims(dict):
    """The claims of a token whose signature has been verified, plus the checks still to run.

    Shaped like the claims object the decoder has always returned — a ``dict`` of claims with a
    ``header`` and a ``validate()`` — so every caller that reads claims keeps working unchanged.
    The signature is checked before this object exists; ``validate()`` then applies the claim
    rules and must be called before any claim is trusted.
    """

    def __init__(self, claims: dict[str, Any], header: dict[str, Any], options: dict | None):
        super().__init__(claims)
        self.header = header
        self.options = options or {}

    def __eq__(self, other: object) -> bool:
        """Equal to a plain dict of the same claims; between two, header and options count too."""
        if isinstance(other, _ValidatedClaims):
            return dict.__eq__(self, other) and self.header == other.header and self.options == other.options
        return dict.__eq__(self, other)

    __hash__ = None  # type: ignore[assignment]  # mutable, like dict

    def validate(self) -> None:
        """Apply the claim rules: essential claims, ``iss``, ``aud``, ``exp``, ``nbf``, ``iat``.

        No leeway, as before. ``exp``, ``nbf`` and ``iat`` are checked whenever present, and
        ``iss``/``aud`` against the values in ``options``.

        Raises:
            joserfc.errors.ClaimError: A claim is missing, malformed, or does not match.
        """
        _ClaimsRegistry(leeway=0, **self.options).validate(dict(self))


class UnknownKeyId(ValueError):
    """The token names a ``kid`` the key set does not hold: the signature of a rotation not yet seen."""


def _select_jwk(jwks: Any, header: dict[str, Any]) -> dict:
    """The single key in ``jwks`` that ``header`` names, or an error.

    The token's ``kid`` must match a key's own ``kid`` exactly. A token with no ``kid`` is
    accepted only when the set holds exactly one key. Nothing is derived — in particular no
    thumbprint is computed for a key that publishes no ``kid``, so a key the provider did not
    label cannot be selected by naming its thumbprint.

    Raises:
        ValueError: No key, or more than one candidate, matches.
    """
    if isinstance(jwks, (list, tuple)):
        jwks = {"keys": jwks}
    if not isinstance(jwks, dict):
        raise ValueError("Invalid JSON Web Key Set")
    if "keys" not in jwks:
        # A bare JWK rather than a set.
        return jwks

    keys = jwks["keys"]
    kid = header.get("kid")
    if kid is not None:
        for candidate in keys:
            if candidate.get("kid") == kid:
                return candidate
        raise UnknownKeyId("Invalid JSON Web Key Set")
    elif len(keys) == 1:
        return keys[0]
    raise ValueError("Invalid JSON Web Key Set")


def _strict_json_segment(segment: str, name: str) -> None:
    """Refuse a base64url segment that is not a UTF-8 JSON object with no byte-order mark.

    Raises:
        DecodeError: The segment does not decode as such.
    """
    try:
        text = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)).decode("utf-8")
        if not isinstance(json.loads(text), dict):
            raise ValueError(f"{name} is not a JSON object")
    except (UnicodeDecodeError, ValueError) as exc:
        raise DecodeError(f"Invalid {name}") from exc


class _TokenDecoder:
    """Verify a compact JWS against a key set, accepting only a pinned set of algorithms.

    The algorithm is chosen by the verifier: ``alg`` in the token header must be one of
    ``algorithms`` or the token is refused before any key is used.
    """

    def __init__(self, algorithms: list[str]):
        self.algorithms = list(algorithms)
        # Header parameters outside the JWS registry are ignored rather than refused (some IdPs
        # add their own, such as Entra's ``nonce``); ``crit`` still refuses any it does not know.
        self._registry = JWSRegistry(algorithms=self.algorithms, strict_check_header=False)
        # RFC 7797 unencoded payloads are not accepted: removing ``b64`` from the registry makes a
        # token that lists it in ``crit`` fail the critical-header check.
        self._registry.header_registry.pop("b64", None)
        self._registry.max_header_length = _MAX_TOKEN_LENGTH
        self._registry.max_payload_length = _MAX_TOKEN_LENGTH
        self._registry.max_signature_length = _MAX_TOKEN_LENGTH

    def decode(self, token: str, jwks: Any, claims_options: dict | None = None) -> _ValidatedClaims:
        """Verify ``token``'s signature with the key its header names in ``jwks``.

        Parameters:
            token: A compact-serialised JWS.
            jwks: The provider's key set (``{"keys": [...]}``), a list of keys, or one JWK.
            claims_options: Rules applied by :meth:`_ValidatedClaims.validate`.

        Returns:
            The claims, not yet validated.

        Raises:
            joserfc.errors.BadSignatureError: The signature does not verify.
            joserfc.errors.JoseError: The token is malformed or names a disallowed algorithm.
            ValueError: No key in ``jwks`` matches, or the token is too large.
        """
        if isinstance(token, bytes):
            token = token.decode("utf-8")
        if len(token) > _MAX_TOKEN_LENGTH:
            raise ValueError("Serialization is too long.")
        # Only JWS. A five-segment value is a JWE, which is never a valid token here.
        if token.count(".") != 2:
            raise DecodeError("Invalid input segments length")

        def load_key(obj) -> Key:
            data = _select_jwk(jwks, obj.headers())
            if not isinstance(data, dict):
                raise ValueError("Invalid JSON Web Key")
            return JWKRegistry.import_key(data)

        # The header is JSON in UTF-8 and nothing else. ``json.loads`` on bytes would also guess
        # UTF-16, UTF-32 and a UTF-8 BOM, so the header is checked here before joserfc reads it.
        _strict_json_segment(token.split(".", 1)[0], "header")

        verified = jws.deserialize_compact(token, load_key, algorithms=self.algorithms, registry=self._registry)
        try:
            claims = json.loads(verified.payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise InvalidPayloadError("Invalid payload value") from exc
        if not isinstance(claims, dict):
            raise InvalidPayloadError("Invalid payload type")
        return _ValidatedClaims(claims, verified.headers(), claims_options)


def _jwt_for(provider) -> _TokenDecoder:
    """A decoder pinned to this provider's accepted algorithms.

    Per-provider rather than global because a Kubernetes issuer and an Entra tenant need not
    agree on an algorithm set, and the registry already refuses a symmetric one — so whatever is
    here is asymmetric, and the token's own header still chooses nothing.
    """
    algorithms = [algorithm for algorithm in provider.allowed_algorithms if algorithm in _ACCEPTED_ALGORITHMS]
    if not algorithms:
        raise ValueError(f"Provider '{provider.id}' has no usable signing algorithm")
    return _TokenDecoder(algorithms)


# Set by ``validate_token`` to a dict that ``_load_jwks`` marks when a refresh it asked for was
# suppressed by the window (it was answered with the keys already held, not fresh ones).
_jwks_refresh_suppressed: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("jwks_refresh_suppressed", default=None)
# When the first attempt of an async validation began, carried across its retries (inline pass, leader on a
# pool thread, the pass after a wait), so "a fetch completed since this request began" counts from the request.
_jwks_validation_origin: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("jwks_validation_origin", default=None)
_jwks_validation_started: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("jwks_validation_started", default=None)


_unknown_kid_log: dict = {}  # per provider id, like _bad_signature_log
_unknown_kid_log_lock = threading.Lock()
_UNKNOWN_KID_LOG_WINDOW_SECONDS = 60.0


def _may_predate_rotation(token: str, error: BaseException, fetched_wall: Optional[float]) -> bool:
    """Whether a token the held keys reject might be valid against keys rotated since they were fetched.

    Only consulted when the refresh window refused a fetch. 503 (not judged) when the fetch time is
    unknown, or when the token's ``iat`` / ``nbf`` is within ``_ROTATION_CLOCK_SKEW_SECONDS`` of or later
    than when the held keys were fetched (a just-rotated key could have signed it), or when it names an
    unknown ``kid`` and carries no readable time claim to tell. A token whose time claims are all from
    before the fetch (less the skew) was signed, if at all, before the held keys were fetched: with a
    known ``kid`` the signature is wrong, with an unknown one the key is retired. Either is a 401, as is a
    known ``kid`` with no ``iat`` / ``nbf`` at all. The claims are read unverified, only to choose between
    two refusals, so an unverified value can at worst turn a 401 into a retryable 503.

    Parameters:
        token: The compact JWT.
        error: What the decode raised.
        fetched_wall: Wall-clock time the held keys' fetch began, or None if unknown.

    Returns:
        True to answer 503; False to answer 401.
    """
    unknown_kid = isinstance(error, UnknownKeyId)
    if fetched_wall is None:
        return True
    try:
        segment = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
        times = [claims[name] for name in ("iat", "nbf") if isinstance(claims.get(name), (int, float)) and not isinstance(claims.get(name), bool)]
    except Exception:
        return unknown_kid
    if not times:
        return unknown_kid
    return max(times) >= fetched_wall - _ROTATION_CLOCK_SKEW_SECONDS


# An IdP's clock may run behind ours (the claims carry its clock, the fetch time is ours): a token minted
# just after a rotation can read as older than the keys' fetch. A minute of leeway, at least the usual JWT skew.
_ROTATION_CLOCK_SKEW_SECONDS = 60.0


_bad_signature_log: dict = {}
_bad_signature_log_lock = threading.Lock()


def _log_bad_signature(provider) -> None:
    """A bad signature: ERROR once per window per issuer, DEBUG after (any caller can send a token with a bad signature).

    Parameters:
        provider: The provider whose keys rejected the token.
    """
    now = time.monotonic()
    with _bad_signature_log_lock:
        state = _bad_signature_log.setdefault(provider.id, {"start": None, "suppressed": 0})
        if state["start"] is None or now - state["start"] >= _UNKNOWN_KID_LOG_WINDOW_SECONDS:
            held_back, state["start"], state["suppressed"] = state["suppressed"], now, 0
            loud = True
        else:
            state["suppressed"] += 1
            loud, held_back = False, 0
    if loud:
        logger.error(
            "Token validation failed with bad signature for provider %s%s",
            provider.id,
            f" ({held_back} similar events in the previous window logged at DEBUG)" if held_back else "",
        )
    else:
        logger.debug("Token validation failed with bad signature for provider %s", provider.id)


def _log_signature_failure(provider, error: BaseException) -> None:
    """Log why a signature could not be checked, by the type of the failure.

    A bad signature keeps its ERROR line. An unknown signing key id is a different event (usually a
    rotation, sometimes a probe) and is logged as a WARNING, once per window, with the rest at DEBUG.

    Parameters:
        provider: The provider whose keys were consulted.
        error: The ``BadSignatureError`` or ``UnknownKeyId``.
    """
    if not isinstance(error, UnknownKeyId):
        _log_bad_signature(provider)
        return
    now = time.monotonic()
    with _unknown_kid_log_lock:
        state = _unknown_kid_log.setdefault(provider.id, {"start": None, "suppressed": 0})
        if state["start"] is None or now - state["start"] >= _UNKNOWN_KID_LOG_WINDOW_SECONDS:
            held_back, state["start"], state["suppressed"] = state["suppressed"], now, 0
            loud = True
        else:
            state["suppressed"] += 1
            loud, held_back = False, 0
    if loud:
        logger.warning(
            "Token names an unknown signing key id for provider %s%s",
            provider.id,
            f" ({held_back} similar events in the previous window logged at DEBUG)" if held_back else "",
        )
    else:
        logger.debug("Token names an unknown signing key id for provider %s", provider.id)


def validate_token(token: str):
    """Validate a bearer token against the provider that issued it.

    The provider is chosen first (see :func:`_resolve_provider`), and everything after that —
    keys, accepted algorithms, expected issuer, expected audience — comes from that provider
    alone. No union of keys across providers is ever offered to the decoder, so a ``kid`` can
    only ever select a key belonging to the issuer the token claims.

    Returns:
        The validated claims.

    Raises:
        ValueError: If no provider matches the token's issuer.
        Exception: Whatever joserfc raises for a token that does not validate.
    """
    started = _jwks_validation_started.set(_jwks_validation_origin.get() or time.monotonic_ns())
    marker = _jwks_refresh_suppressed.set({})
    try:
        return _validate_token(token)
    finally:
        _jwks_refresh_suppressed.reset(marker)
        _jwks_validation_started.reset(started)


def _validate_token(token: str):
    """The body of :func:`validate_token`.

    Parameters:
        token: The bearer token to validate.

    Returns:
        The validated claims.

    Raises:
        JwksNeedsFetch: In offline mode, the key set must be fetched first.
        AuthUnavailable: The keys could not be had (a failed fetch or a refresh refused by the rate limit).
        Exception: Any validation failure of the token itself (bad signature, expired, wrong issuer or audience).
    """
    provider = _resolve_provider(token)
    claims_options = _claims_options_for(provider)
    decoder = _jwt_for(provider)

    try:
        jwks = _get_provider_jwks(provider)
        payload = decoder.decode(token, jwks, claims_options=claims_options)
        payload.validate()
        return payload
    except (BadSignatureError, UnknownKeyId) as e:
        # An unknown ``kid`` is how a rotation first shows: same refresh, same cooldown, as a bad signature.
        # Refresh *this* provider's keys and retry once, for key rotation. Logged once, by the pass
        # that decides: an offline pass that has to hand over to the pool raises first, silently.
        try:
            jwks = _get_provider_jwks(provider, force_refresh=True)
        except JwksNeedsFetch:
            raise
        except Exception as refresh_error:
            if isinstance(refresh_error, TimeoutError):
                # A waiter that gave up on the refresh fetch in flight: raised from inside this handler, so the
                # outer ``except TimeoutError`` never sees it. Logged here, throttled like any transient fault.
                _log_transient_fetch_fault(f"provider {getattr(provider, 'id', '?')}", refresh_error)
            _log_signature_failure(provider, e)
            raise
        _log_signature_failure(provider, e)
        try:
            payload = decoder.decode(token, jwks, claims_options=claims_options)
        except (BadSignatureError, UnknownKeyId) as e2:
            # One rule: a token is a 401 only if a key set fetched after this request began still
            # rejects it. If the window suppressed the refresh, the keys held may predate a rotation
            # (an unknown kid, the same kid re-keyed, a single key replaced), so the token is not
            # judged: a retryable 503 once the window allows a refresh. Nothing is granted either way.
            marker = _jwks_refresh_suppressed.get() or {}
            if marker.get("yes") and _may_predate_rotation(token, e2, marker.get("fetched_wall")):
                raise JwksRefreshSuppressed("signing keys may have rotated; retry shortly") from None
            raise
        payload.validate()
        return payload
    except JwksNeedsFetch:
        raise
    except TimeoutError as e:
        # A waiter that gave up on a fetch already in flight (the leader's own faults are logged by the fetch, but this wait is not).
        _log_transient_fetch_fault(f"provider {getattr(provider, 'id', '?')}", e)
        raise
    except (JwksFetchPermanent, requests.exceptions.RequestException, JwksFetchFailed):
        raise  # a key-source fault was already logged, once per window, by the fetch itself: not again per request
    except Exception as e:
        logger.error("Unexpected error during token validation: %s", str(e))
        raise


async def _wait_flight_async(flight: _JwksFlight, timeout: float) -> None:
    """Wait for a fetch in flight without holding a thread.

    Parameters:
        flight: The fetch to wait for.
        timeout: Seconds to wait at most.

    Raises:
        TimeoutError: The fetch did not finish in time.
    """
    loop = asyncio.get_running_loop()
    arrived = loop.create_future()

    def wake(_future: Future) -> None:
        try:
            loop.call_soon_threadsafe(lambda: arrived.done() or arrived.set_result(None))
        except RuntimeError:  # the loop is gone; nobody is waiting
            pass

    flight.future.add_done_callback(wake)
    try:
        await asyncio.wait_for(arrived, max(0.0, timeout))
    except asyncio.TimeoutError:
        raise TimeoutError("timed out waiting for a JWKS fetch already in progress") from None


async def validate_token_async(token: str, validator: Optional[Callable[[str], Any]] = None) -> Any:
    """Validate a bearer token without ever blocking the event loop or parking a pool thread.

    1. Try inline with :func:`jwks_offline`: a token whose keys are cached is validated right
       here (CPU only).
    2. If a fetch for the keys is already in flight, await it asynchronously (no thread held) and
       try again inline against what it cached.
    3. Only when this caller would have to *start* the fetch does the validation go to the
       bounded pool. That is at most one per key at a time; when the pool and its queue are full
       the token is refused with :class:`BearerAuthSaturated`.

    ``AuthMiddleware`` is the only caller: the FastAPI dependencies validate nothing (they are
    identity-only), so no synchronous validation can reach the loop from there.

    Parameters:
        token: The raw bearer token.
        validator: The function that validates a token; :func:`validate_token` when None. Callers
            pass the name they imported, so a patched one is honoured.

    Returns:
        The validated claims.

    Raises:
        AuthUnavailable: The token could not be judged because its keys could not be fetched
            (:class:`BearerAuthSaturated` when the pool is full, :class:`JwksUnavailable` for a
            failed, slow or backed-off fetch). Not raised for any fault of the token itself.
        Exception: Whatever :func:`validate_token` raises for a token that does not validate.
    """
    try:
        return await _validate_token_async(token, validator or validate_token)
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, JwksFetchFailed, TimeoutError) as e:
        # Only the key-fetch path raises these, and only for a transient fault of the IdP or the
        # network. A permanent one (``JwksFetchPermanent``) is not here: it is a 401.
        raise JwksUnavailable(f"identity provider keys unavailable: {type(e).__name__}") from e


async def _validate_token_async(token: str, validator: Callable[[str], Any]) -> Any:
    """The body of :func:`validate_token_async`, before fetch failures are classified.

    Parameters:
        token: The bearer token to validate.
        validator: The synchronous validation to run; it raises :class:`JwksNeedsFetch` when keys are missing.

    Returns:
        What ``validator`` returned for the token.

    Raises:
        AuthUnavailable: The keys could not be had.
        Exception: Whatever ``validator`` raised about the token.
    """
    origin = _jwks_validation_origin.set(time.monotonic_ns())
    try:
        return await _validate_token_attempts(token, validator)
    finally:
        _jwks_validation_origin.reset(origin)


async def _validate_token_attempts(token: str, validator: Callable[[str], Any]) -> Any:
    """Every attempt of one async validation, all measured from the first (see ``_jwks_validation_origin``).

    Parameters:
        token: The bearer token to validate.
        validator: The synchronous validation to run for each attempt.

    Returns:
        What ``validator`` returned once the keys were available.

    Raises:
        AuthUnavailable: The keys could not be had within the deadline.
        Exception: Whatever ``validator`` raised about the token.
    """
    global _bearer_pending
    deadline = time.monotonic() + _jwks_wait_limit()
    lead = None
    # Wait out whatever is in flight and try again, as many times as it takes within the deadline
    # (a cap guards against a pathological churn of flights). The last pass is always an attempt
    # inline, never a wait: a token is refused as unavailable only if it still needs a fetch then.
    for attempt in range(_MAX_FLIGHT_WAITS + 1):
        try:
            with jwks_offline():
                return validator(token)
        except JwksNeedsFetch as need:
            if need.flight is None:
                lead = need.lead
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or attempt >= _MAX_FLIGHT_WAITS:
                raise JwksUnavailable("identity provider keys not available yet") from None
            await _wait_flight_async(need.flight, remaining)
    if lead is None:
        # Told to fetch with nothing registered to lead: do not start an unleadered fetch in the
        # pool. Not judged, not granted.
        raise JwksUnavailable("identity provider keys not available yet")

    def release(_future: Future) -> None:
        global _bearer_pending
        with _bearer_pending_lock:
            _bearer_pending -= 1
        _abandon_flight(lead)

    with _bearer_pending_lock:
        saturated = _bearer_pending >= _BEARER_AUTH_MAX_QUEUED + _BEARER_AUTH_WORKERS
        if not saturated:
            _bearer_pending += 1
    if saturated:
        _abandon_flight(lead)
        raise BearerAuthSaturated("too many bearer validations are waiting on the identity provider")
    # Submitted directly, and released by the future's own completion: a cancelled caller that
    # leaves a running validation behind keeps its slot until the thread is actually free.
    try:
        work = _BEARER_AUTH_EXECUTOR.submit(contextvars.copy_context().run, _run_as_leader, validator, token, lead)
    except Exception as e:  # e.g. the executor was shut down: give back the slot and the flight
        with _bearer_pending_lock:
            _bearer_pending -= 1
        _abandon_flight(lead)
        raise AuthUnavailable("could not start the identity provider key fetch") from e
    except BaseException:  # cancellation or exit: release, then let it propagate
        with _bearer_pending_lock:
            _bearer_pending -= 1
        _abandon_flight(lead)
        raise
    work.add_done_callback(release)
    try:
        return await asyncio.wrap_future(work)
    except asyncio.CancelledError:
        from mlflow_oidc_auth.bounded_pool import shutdown_cancelled

        if shutdown_cancelled(work):
            raise AuthUnavailable("the bearer validation pool was shut down") from None
        raise
    except JwksNeedsFetch as e:
        # The leader met another flight (typically a refresh) it must not block on. Wait it out
        # without a thread and look once more against what it left; only if that still needs a
        # fetch is the request not judged.
        if e.flight is None:
            if e.lead is not None:
                _abandon_flight(e.lead)
            raise JwksUnavailable("identity provider keys not available yet") from e
        await _wait_flight_async(e.flight, max(0.0, deadline - time.monotonic()))
        try:
            with jwks_offline():
                return validator(token)
        except JwksNeedsFetch as again:
            # This pass may have registered a fetch for a leader that will never run (this caller is
            # giving up): release it, or the next request would wait on a flight nobody is running.
            if again.lead is not None:
                _abandon_flight(again.lead)
            raise JwksUnavailable("identity provider keys not available yet") from again


def _reset_after_fork() -> None:
    """In a forked child: fresh locks, no in-flight fetches, no pending counts, a fresh executor.

    Threads do not survive a fork, so a flight the parent was running would never finish and a lock
    another thread held would stay held. The cached keys and the windows are kept (they are data).
    """
    global _jwks_cache_lock, _provider_jwks_lock, _jwks_flights_lock, _fetch_fault_log_lock, _unknown_kid_log_lock
    global _bad_signature_log_lock, _bearer_pending_lock, _bearer_pending, _BEARER_AUTH_EXECUTOR, _source_ledger_lock
    _jwks_cache_lock = threading.Lock()
    _provider_jwks_lock = threading.Lock()
    _jwks_flights_lock = threading.Lock()
    _fetch_fault_log_lock = threading.Lock()
    _unknown_kid_log_lock = threading.Lock()
    _bad_signature_log_lock = threading.Lock()
    _bearer_pending_lock = threading.Lock()
    _source_ledger_lock = threading.Lock()
    _bearer_pending = 0
    _jwks_flights.clear()
    _BEARER_AUTH_EXECUTOR = DaemonThreadPool(_BEARER_AUTH_WORKERS, "mlflow-oidc-bearer-auth")


def shutdown_bearer_pool() -> None:
    """Stop the bearer-validation threads without waiting for a fetch in progress; queued work is cancelled.

    The pool takes work again afterwards (a fresh executor, threads started on demand).
    """
    global _BEARER_AUTH_EXECUTOR
    old, _BEARER_AUTH_EXECUTOR = _BEARER_AUTH_EXECUTOR, DaemonThreadPool(_BEARER_AUTH_WORKERS, "mlflow-oidc-bearer-auth")
    old.shutdown(wait=False, cancel_futures=True)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)
