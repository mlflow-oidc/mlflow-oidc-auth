"""The one place basic-auth credential verification runs, shared by the middleware and the FastAPI dependencies.

Verifying an access token is a database read and a password hash, so it stays off the event loop and
on a single thread (an unauthenticated caller must not be able to fan out verifications and exhaust
the database pool). A single thread with an unbounded queue, though, lets a flood of bad credentials
sit in front of valid ones indefinitely, so the queue is bounded: past the bound a request is told
the service is busy (a retryable 503 through :class:`BasicAuthSaturated`), never that its
credentials are wrong.

Equalising a failure's cost with a legacy verification takes no CPU and no thread: while legacy
secrets exist, a failed verification is padded in the async layer with ``asyncio.sleep`` up to the
measured cost of one legacy verify. Nothing can switch that off by keeping workers busy, and a junk
request costs the server a timer, not a hash.
"""

import asyncio
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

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
    except BaseException as e:
        release(None)  # type: ignore[arg-type]
        raise BasicAuthSaturated("basic-auth verification is not available") from e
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
    started = time.perf_counter()
    outcome = await _run_on_verifier(check, username, password)
    if not outcome:
        remaining = legacy_padding_seconds() - (time.perf_counter() - started)
        if remaining > 0:
            await asyncio.sleep(remaining)
    return outcome
