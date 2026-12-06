"""A small bounded thread pool for the blocking database work of the authentication path.

``AuthMiddleware`` runs on the ASGI event loop; the store is synchronous, so any lookup made there
stalls every other request for as long as the database takes. Work handed to :meth:`BoundedPool.run`
runs on a worker thread in a copy of the caller's context (``contextvars.copy_context()``), so
context-bound state it reads is the same. It must not *write* ContextVars the caller needs: a
worker's context is a copy, so the caller sets those itself from what the function returns.

The queue is bounded only when ``max_queued`` says so (0, the default, is unbounded): past it a request is
told the service is busy (:class:`AuthPoolSaturated`, an :class:`~mlflow_oidc_auth.auth.AuthUnavailable`,
answered as a retryable 503), never that its credentials are wrong.
"""

import asyncio
import contextvars
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable, Optional

from mlflow_oidc_auth.auth import AuthUnavailable
from mlflow_oidc_auth.daemon_pool import DaemonThreadPool
from mlflow_oidc_auth.inmemory_db import users_db_is_in_memory
from mlflow_oidc_auth.logger import get_logger

logger = get_logger()

#: ``time.monotonic()`` by which the caller of :meth:`BoundedPool.run` stops waiting (None: it waits for as long as it takes).
#: Set in the worker's context copy, so the work can tell when its caller has already given up.
call_deadline: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar("mlflow_oidc_auth_call_deadline", default=None)


def _consume(future: "asyncio.Future") -> None:
    """Mark an asyncio future's outcome as retrieved, whoever awaits it (so an abandoned one is never reported).

    Parameters:
        future: The wrapped worker future.
    """
    if not future.cancelled():
        future.exception()


def _retrieve(future: Future) -> None:
    """Retrieve the outcome of work whose caller stopped waiting, so it is never left unretrieved (DEBUG only).

    Parameters:
        future: The finished (or cancelled) work.
    """
    if not future.cancelled() and future.exception() is not None:
        logger.debug("Abandoned authentication work ended with %s", type(future.exception()).__name__)


def shutdown_cancelled(work: Future) -> bool:
    """Whether a ``CancelledError`` in the awaiting task came from the worker's future being cancelled (a pool shutdown).

    A task that was itself cancelled (a client disconnect) has ``cancelling() > 0`` and must keep its cancellation;
    one whose worker future was cancelled underneath it was not cancelled by anyone and is answered as unavailable.

    Parameters:
        work: The worker's future.

    Returns:
        True when the cancellation is the pool's, not the task's own.
    """
    task = asyncio.current_task()
    cancelling = getattr(task, "cancelling", None)
    if cancelling is None or cancelling() > 0:
        return False  # unknown (an old Python) or genuinely cancelled: propagate
    return work.cancelled()


class AuthPoolSaturated(AuthUnavailable):
    """The pool's queue is full; the request is not judged (fail closed, retryable)."""


class BoundedPool:
    """``workers`` threads and a bounded queue; see the module docstring.

    Parameters:
        workers: Number of threads.
        name: Thread-name prefix.
        max_queued: Returns how many more calls may wait than there are workers; 0 (the default) means unbounded.

    With an in-memory SQLite user database (:func:`~mlflow_oidc_auth.inmemory_db.users_db_is_in_memory`) a worker thread
    would see an empty database, so :meth:`run` calls the function inline on the calling thread, with no deadline or bound.
    """

    def __init__(self, workers: int, name: str, max_queued: Callable[[], int] = lambda: 0) -> None:
        """Create the pool; no thread starts until work is submitted.

        Parameters:
            workers: How many worker threads to run.
            name: The thread name prefix.
            max_queued: Returns the queue bound read at each submission; 0 or less means unbounded.
        """
        self._workers = workers
        self._name = name
        self._max_queued = max_queued
        self._executor = DaemonThreadPool(workers, name)
        self._pending = 0
        self._lock = threading.Lock()

    def reset_after_fork(self) -> None:
        """Forget the parent's threads, queue and counters, in a child process right after ``fork``.

        Threads do not survive a fork and a lock another thread held stays held, so the executor, the
        lock and the pending count are replaced by fresh ones; the new executor starts its threads on
        first use.
        """
        self._executor = DaemonThreadPool(self._workers, self._name)
        self._pending = 0
        self._lock = threading.Lock()

    def shutdown(self) -> None:
        """Stop the workers without waiting for a call in progress, and cancel queued work.

        The pool takes work again afterwards (on a fresh executor, its threads started on demand), so an
        application that restarts in one process keeps working.
        """
        old, self._executor = self._executor, DaemonThreadPool(self._workers, self._name)
        old.shutdown(wait=False, cancel_futures=True)

    async def drain(self, timeout: float) -> bool:
        """Wait, at most ``timeout`` seconds, until no call is queued or running; never cancels or interrupts anything.

        Parameters:
            timeout: The longest wait, in seconds.

        Returns:
            True when the pool was idle in time, False when work was still pending at the deadline.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._lock:
                if self._pending <= 0:
                    return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.02)

    async def run(self, fn: Callable[..., Any], *args: Any, timeout: Optional[float] = None) -> Any:
        """Run ``fn(*args)`` on a worker thread in a copy of the current context and return its result.

        Parameters:
            fn: The blocking function.
            args: Its arguments.
            timeout: Longest this caller waits for the result, in seconds; None waits for it. On expiry the
                caller gets :class:`AuthPoolSaturated`, but the worker is not interrupted: it runs to the end
                and releases whatever it holds (a lock) itself.

        Returns:
            What ``fn`` returned.

        Raises:
            AuthPoolSaturated: The queue is full, the pool could not take the work, or ``timeout`` passed.
            Exception: Whatever ``fn`` raised.
        """
        if users_db_is_in_memory():
            return fn(*args)  # only the connecting thread sees an in-memory database
        limit = int(self._max_queued())
        with self._lock:
            if limit > 0 and self._pending >= self._workers + limit:
                raise AuthPoolSaturated("too many authentication lookups are waiting")
            self._pending += 1

        def release(_future: Future) -> None:
            with self._lock:
                self._pending -= 1

        context = contextvars.copy_context()
        if timeout is not None:
            context.run(call_deadline.set, time.monotonic() + timeout)
        try:
            work = self._executor.submit(context.run, fn, *args)
        except Exception as e:
            release(None)  # type: ignore[arg-type]
            raise AuthPoolSaturated("the authentication lookup pool is not available") from e
        except BaseException:  # cancellation or exit: give the slot back, then let it propagate
            release(None)  # type: ignore[arg-type]
            raise
        work.add_done_callback(release)
        waiting = asyncio.wrap_future(work)
        # Retrieved on every path, however the wait ends (an outer cancel included): the outcome is never left unread.
        work.add_done_callback(_retrieve)
        waiting.add_done_callback(_consume)
        try:
            if timeout is None:
                return await waiting
            # Shielded: giving up on the wait must not cancel the worker's future, which still has to finish.
            return await asyncio.wait_for(asyncio.shield(waiting), timeout)
        except asyncio.CancelledError:
            if shutdown_cancelled(work):
                raise AuthPoolSaturated("the authentication pool was shut down") from None
            work.cancel()  # the caller is gone (a client disconnect): work that has not started never runs; a running call finishes
            raise
        except asyncio.TimeoutError:
            if waiting.done() and not waiting.cancelled():
                # Python 3.11+: a TimeoutError raised by the worker is the same class as the wait's own. The
                # worker finished, so this is its outcome and not an expiry.
                if waiting.exception() is not None:
                    raise waiting.exception()
                return waiting.result()
            # Work that has not started is withdrawn (it would only run for a caller that has gone); work
            # that has keeps running to its end. Whatever it ends with is retrieved, so nothing is left unretrieved.
            work.cancel()
            raise AuthPoolSaturated("the authentication lookup did not finish in time") from None
