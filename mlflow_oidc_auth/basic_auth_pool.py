"""The one place basic-auth credential verification runs: ``AuthMiddleware`` is the only authenticator.

The FastAPI dependencies (``utils/request_helpers_fastapi.py``) verify nothing: they are identity-only,
and read what the middleware established (or the session).

Verifying an access token is a database read and a password hash, so it stays off the event loop and
on a single thread (an unauthenticated caller must not be able to fan out verifications and exhaust
the database pool). The queue is bounded only when ``BASIC_AUTH_MAX_QUEUED`` is set (default 0:
unbounded; an opt-in): past the bound a request is told
the service is busy (a retryable 503 through :class:`BasicAuthSaturated`), never that its
credentials are wrong. There is no per-client limit.

A junk credential (no such account, no such prefix, or empty) never reaches the verification thread:
its one cheap query runs on a small lookup pool (the session closed before anything else happens), and
its timing is matched to a real verification with ``asyncio.sleep``, which holds no thread and no
connection. Only a credential whose account and prefix match pays a real hash on the verification
thread, bounded by ``BASIC_AUTH_MAX_QUEUED`` when that is set.

Equalising a failure's cost with the slowest legacy verification takes no CPU and no thread: while
legacy secrets exist, a failed verification is padded in the async layer with ``asyncio.sleep``,
counted from when the verification began on its thread (not from when it queued). Nothing can switch
that off by keeping workers busy, and a junk request costs the server a timer, not a hash.
"""

import asyncio
import os
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable, Tuple

from mlflow_oidc_auth.auth import AuthUnavailable
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.bounded_pool import BoundedPool, _consume, _retrieve, shutdown_cancelled
from mlflow_oidc_auth.inmemory_db import users_db_is_in_memory
from mlflow_oidc_auth.daemon_pool import DaemonThreadPool
from mlflow_oidc_auth.repository.user_token import TokenCheck, cheap_verification_seconds, legacy_padding_seconds

# One verification at a time; at most ``config.BASIC_AUTH_MAX_QUEUED`` more may wait (0: unbounded).
# Beyond it: 503, never 401.
_BASIC_AUTH_EXECUTOR = DaemonThreadPool(1, "mlflow-oidc-basic-auth")
_pending = 0
_pending_lock = threading.Lock()
#: Longest a basic-auth request waits for the lookup stage and, separately, for the verification thread. Past it the
#: request is answered 503 (never 401) and its work is dropped if it has not started.
BASIC_AUTH_WAIT_SECONDS = 30.0
# The cheap lookup stage of a staged verification (see :func:`verify_basic_credential_staged`): junk is answered from here.
_LOOKUP_POOL = BoundedPool(workers=2, name="mlflow-oidc-basic-lookup", max_queued=lambda: config.BASIC_AUTH_MAX_QUEUED)
#: Returned by a lookup stage that cannot split (a store without the two stages): the caller verifies in one piece on the verification thread.
RUN_UNSPLIT = object()


class BasicAuthSaturated(AuthUnavailable):
    """The basic-auth verification queue is full; the request is not judged (fail closed, retryable)."""


def _timed(check: Callable[[str, str], Any], username: str, password: str) -> Tuple[Any, float]:
    """Run ``check`` and report when it began, measured on the verification thread.

    The padding is counted from here, not from when the request queued, so a wait for the single
    verification thread never eats into it (a failure answered after queueing must still cost as
    much as the slowest legacy verification).

    Parameters:
        check: The synchronous verification.
        username: The normalised username.
        password: The presented secret (never logged).

    Returns:
        ``(outcome of check, perf_counter reading when it began)``.
    """
    began = time.perf_counter()
    return check(username, password), began


async def _run_on_verifier(fn: Callable[..., Any], *args: Any, enforce_bound: bool = True) -> Any:
    """Run ``fn`` on the single verification thread, or raise :class:`BasicAuthSaturated` when its queue is full.

    Parameters:
        fn: The work.
        args: Its arguments.
        enforce_bound: False for a candidate that already passed the saturation check before its lookup: it is
            enqueued without a second look at the bound, so the queue can exceed ``BASIC_AUTH_MAX_QUEUED`` by
            the number of requests that passed that check while it was being looked up. A refusal here would
            make a real candidate's answer differ from a junk credential's.

    Returns:
        What ``fn`` returned.

    Raises:
        BasicAuthSaturated: The queue is full (``enforce_bound``), or the work was not done in time.
    """
    global _pending
    if users_db_is_in_memory():
        return fn(*args)  # only the connecting thread sees an in-memory database
    with _pending_lock:
        limit = int(config.BASIC_AUTH_MAX_QUEUED)
        if enforce_bound and limit > 0 and _pending >= 1 + limit:
            raise BasicAuthSaturated("too many basic-auth verifications are waiting")
        _pending += 1

    def release(_future: Future) -> None:
        global _pending
        with _pending_lock:
            _pending -= 1

    try:
        work = _BASIC_AUTH_EXECUTOR.submit(fn, *args)
    except Exception as e:
        release(None)  # type: ignore[arg-type]
        raise BasicAuthSaturated("basic-auth verification is not available") from e
    except BaseException:  # cancellation or exit: give the slot back, then let it propagate
        release(None)  # type: ignore[arg-type]
        raise
    work.add_done_callback(release)
    waiting = asyncio.wrap_future(work)
    work.add_done_callback(_retrieve)
    waiting.add_done_callback(_consume)
    try:
        # Shielded: giving up must not cancel the worker's future, which still has to finish and release its slot.
        return await asyncio.wait_for(asyncio.shield(waiting), BASIC_AUTH_WAIT_SECONDS)
    except asyncio.CancelledError:
        if shutdown_cancelled(work):
            raise BasicAuthSaturated("the basic-auth pool was shut down") from None
        work.cancel()  # the client went away: a verification that has not started never runs
        raise
    except asyncio.TimeoutError:
        if waiting.done() and not waiting.cancelled():
            # Python 3.11+: a TimeoutError raised by the worker is the same class as the wait's own: it finished.
            if waiting.exception() is not None:
                raise waiting.exception()
            return waiting.result()
        work.cancel()  # not started: dropped; running: left to finish
        raise BasicAuthSaturated("a basic-auth verification did not start or finish in time") from None


async def verify_basic_credential(check: Callable[[str, str], Any], username: str, password: str, enforce_bound: bool = True) -> Any:
    """Verify one basic-auth credential without blocking the loop or starving other verifications.

    Parameters:
        check: The synchronous verification, called as ``check(username, password)``.
        username: The normalised username.
        password: The presented secret (never logged).

    Returns:
        The outcome of ``check`` (truthy only when the credential is valid).

    Raises:
        BasicAuthSaturated: The verification queue is full.
    """
    outcome, began = await _run_on_verifier(_timed, check, username, password, enforce_bound=enforce_bound)
    if not outcome:
        remaining = legacy_padding_seconds() - (time.perf_counter() - began)
        if remaining > 0:
            await asyncio.sleep(remaining)
    return outcome


def _timed_seconds(fn: Callable[..., Any], *args: Any) -> Tuple[Any, float]:
    """Run ``fn(*args)`` and report how long it took, measured on the worker thread.

    Parameters:
        fn: The stage to run.
        args: Its arguments.

    Returns:
        ``(result, seconds)``.
    """
    began = time.perf_counter()
    return fn(*args), time.perf_counter() - began


async def verify_basic_credential_staged(
    lookup: Callable[[str, str], Any], verify: Callable[[Any, str], Any], unsplit: Callable[[str, str], Any], username: str, password: str
) -> Any:
    """Verify a basic-auth credential in two stages so that junk never takes the verification thread.

    Parameters:
        lookup: ``lookup(username, password)``: the query. Returns a :class:`TokenCheck` when there is
            nothing to verify against (junk), :data:`RUN_UNSPLIT` when it cannot split, else a candidate.
        verify: ``verify(candidate, password)``: the hash verification, run on the verification thread.
        unsplit: The one-piece check, used when ``lookup`` answers :data:`RUN_UNSPLIT`.
        username: The normalised username.
        password: The presented secret (never logged).

    Returns:
        The outcome (truthy only when valid).

    Raises:
        AuthUnavailable: :class:`BasicAuthSaturated` (the verification queue is full, checked once before the lookup) or
            :class:`~mlflow_oidc_auth.bounded_pool.AuthPoolSaturated` (the lookup queue is full): not judged.
    """
    # Saturation is decided once, before the lookup: with a full queue every request (junk included) is the same
    # 503, so the answer says nothing about the account. A request that passed is then enqueued without a
    # second look at the bound (a small overshoot, by the requests that passed while it was being looked up).
    if verifier_saturated():
        raise BasicAuthSaturated("too many basic-auth verifications are waiting")
    found, looked_up = await _LOOKUP_POOL.run(_timed_seconds, lookup, username, password, timeout=BASIC_AUTH_WAIT_SECONDS)
    if found is RUN_UNSPLIT:
        return await verify_basic_credential(unsplit, username, password, enforce_bound=False)
    if isinstance(found, TokenCheck):
        # Junk: nothing to hash. Look like one real verification with a timer (no thread, no connection),
        # then pad to the legacy cost like any other failure.
        cost = cheap_verification_seconds()
        await asyncio.sleep(cost)
        remaining = legacy_padding_seconds() - (looked_up + cost)
        if remaining > 0:
            await asyncio.sleep(remaining)
        return found
    outcome, verified = await _run_on_verifier(_timed_seconds, verify, found, password, enforce_bound=False)
    if not outcome:
        remaining = legacy_padding_seconds() - (looked_up + verified)
        if remaining > 0:
            await asyncio.sleep(remaining)
    return outcome


def shutdown() -> None:
    """Stop the verification and lookup threads without waiting for a call in progress; queued work is cancelled.

    Both take work again afterwards (fresh executors, threads started on demand).
    """
    global _BASIC_AUTH_EXECUTOR
    old, _BASIC_AUTH_EXECUTOR = _BASIC_AUTH_EXECUTOR, DaemonThreadPool(1, "mlflow-oidc-basic-auth")
    old.shutdown(wait=False, cancel_futures=True)
    _LOOKUP_POOL.shutdown()


def verifier_saturated() -> bool:
    """Whether the verification queue is full (only ever with ``BASIC_AUTH_MAX_QUEUED`` set).

    Returns:
        True when the next verification would be refused as saturated.
    """
    with _pending_lock:
        limit = int(config.BASIC_AUTH_MAX_QUEUED)
        return limit > 0 and _pending >= 1 + limit


def _reset_after_fork() -> None:
    """In a forked child: fresh lock, counter and executors (threads do not survive a fork; the new ones start on first use)."""
    global _BASIC_AUTH_EXECUTOR, _pending, _pending_lock
    _BASIC_AUTH_EXECUTOR = DaemonThreadPool(1, "mlflow-oidc-basic-auth")
    _pending = 0
    _pending_lock = threading.Lock()
    _LOOKUP_POOL.reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)
