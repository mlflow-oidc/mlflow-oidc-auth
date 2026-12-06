"""The one place basic-auth credential verification runs: ``AuthMiddleware`` is the only authenticator.

The FastAPI dependencies (``utils/request_helpers_fastapi.py``) verify nothing: they are identity-only,
and read what the middleware established (or the session).

Verifying an access token is a database read and a password hash, so it stays off the event loop and
on a single thread (an unauthenticated caller must not be able to fan out verifications and exhaust
the database pool). Main had that one thread with an unbounded queue; the queue is now bounded by
``BASIC_AUTH_MAX_QUEUED`` (default 0: unbounded, as before; an opt-in): past the bound a request is told
the service is busy (a retryable 503 through :class:`BasicAuthSaturated`), never that its
credentials are wrong. There is no per-client limit: what a flood costs the server is unchanged from main.

Equalising a failure's cost with the slowest legacy verification takes no CPU and no thread: while
legacy secrets exist, a failed verification is padded in the async layer with ``asyncio.sleep``,
counted from when the verification began on its thread (not from when it queued). Nothing can switch
that off by keeping workers busy, and a junk request costs the server a timer, not a hash.
"""

import asyncio
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Tuple

from mlflow_oidc_auth.auth import AuthUnavailable
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.repository.user_token import legacy_padding_seconds

# One verification at a time; at most ``config.BASIC_AUTH_MAX_QUEUED`` more may wait (0: unbounded).
# Beyond it: 503, never 401.
_BASIC_AUTH_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlflow-oidc-basic-auth")
_pending = 0
_pending_lock = threading.Lock()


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


async def _run_on_verifier(fn: Callable[..., Any], *args: Any) -> Any:
    """Run ``fn`` on the single verification thread, or raise :class:`BasicAuthSaturated` when its queue is full."""
    global _pending
    with _pending_lock:
        limit = int(config.BASIC_AUTH_MAX_QUEUED)
        if limit > 0 and _pending >= 1 + limit:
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
    return await asyncio.wrap_future(work)


async def verify_basic_credential(check: Callable[[str, str], Any], username: str, password: str) -> Any:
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
    outcome, began = await _run_on_verifier(_timed, check, username, password)
    if not outcome:
        remaining = legacy_padding_seconds() - (time.perf_counter() - began)
        if remaining > 0:
            await asyncio.sleep(remaining)
    return outcome
