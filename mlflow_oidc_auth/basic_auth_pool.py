"""The one place basic-auth credential verification runs, shared by the middleware and the FastAPI dependencies.

Verifying an access token is a database read and a password hash, so it stays off the event loop and
on a single thread (an unauthenticated caller must not be able to fan out verifications and exhaust
the database pool). A single thread with an unbounded queue, though, lets a flood of bad credentials
sit in front of valid ones indefinitely, so the queue is bounded: past the bound a request is told
the service is busy (a retryable 503 through :class:`BasicAuthSaturated`), never that its
credentials are wrong.

The slow part of equalising a failure's cost — the scrypt dummy, needed only while legacy secrets
remain — never runs on the verification thread: it runs on a separate tiny pool and is skipped when
that pool is busy. So a failure waits for the dummy (which is what keeps its latency equal to a
legacy row's) only while the system is not saturated; under a flood the equalisation degrades first,
and valid verifications never queue behind it. Equalisation is best-effort under flood by design.
"""

import asyncio
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Tuple

from mlflow_oidc_auth.auth import AuthUnavailable
from mlflow_oidc_auth.config import config

# One verification at a time; at most ``config.BASIC_AUTH_MAX_QUEUED`` more may wait (0: unbounded).
# Beyond it: 503, never 401.
_BASIC_AUTH_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlflow-oidc-basic-auth")
_pending = 0
_pending_lock = threading.Lock()

# The scrypt dummy's own pool. ``_DUMMY_SLOTS`` is taken before submitting, so nothing ever queues.
_DUMMY_WORKERS = 2
_DUMMY_EXECUTOR = ThreadPoolExecutor(max_workers=_DUMMY_WORKERS, thread_name_prefix="mlflow-oidc-basic-dummy")
_DUMMY_SLOTS = threading.BoundedSemaphore(_DUMMY_WORKERS)


def spend_legacy_dummy(plaintext: str) -> None:
    """Run the scrypt dummy verification (imported lazily: the repository package imports this module's callers)."""
    from mlflow_oidc_auth.repository import user_token

    user_token.spend_legacy_dummy(plaintext)


class BasicAuthSaturated(AuthUnavailable):
    """The basic-auth verification queue is full; the request is not judged (fail closed, retryable)."""


def verify_and_collect(check: Callable[[str, str], Any], username: str, password: str) -> Tuple[Any, bool]:
    """Run ``check`` on the verification thread, holding back the scrypt dummy it would have run.

    Parameters:
        check: Verifies one credential and returns a truthy outcome when valid.
        username: The normalised username.
        password: The presented secret.

    Returns:
        ``(outcome, owed)``: the outcome, and whether a legacy-cost dummy verification is still owed.
    """
    from mlflow_oidc_auth.repository.user_token import defer_legacy_dummy

    with defer_legacy_dummy() as owed:
        outcome = check(username, password)
        return outcome, owed()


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
    outcome, owed = await _run_on_verifier(verify_and_collect, check, username, password)
    if owed and not outcome and _DUMMY_SLOTS.acquire(blocking=False):

        def run_dummy() -> None:
            try:
                spend_legacy_dummy(password)
            finally:
                _DUMMY_SLOTS.release()

        try:
            dummy = _DUMMY_EXECUTOR.submit(run_dummy)
        except BaseException:
            _DUMMY_SLOTS.release()  # the task that would have released it never started
            raise
        await asyncio.wrap_future(dummy)
    return outcome
