"""A thread pool whose workers cannot keep the process alive (no import of the rest of the plugin)."""

import queue
import threading
from concurrent.futures import Future
from typing import Any, Callable


class DaemonThreadPool:
    """A minimal thread pool whose workers are daemon threads, so a hung worker can never keep the process from exiting.

    ``concurrent.futures.ThreadPoolExecutor`` joins its workers at interpreter exit, so one stuck in a
    database or identity-provider call would hang shutdown whatever ``shutdown(wait=False)`` was told.
    Threads start on demand, up to ``max_workers``.

    Parameters:
        max_workers: Most threads that run at once.
        thread_name_prefix: Prefix of the thread names.
    """

    def __init__(self, max_workers: int, thread_name_prefix: str = "") -> None:
        """Create the pool; worker threads start lazily as work arrives.

        Parameters:
            max_workers: The most threads to run.
            thread_name_prefix: The worker thread name prefix.
        """
        self._max_workers = max_workers
        self._prefix = thread_name_prefix
        self._queue: "queue.SimpleQueue" = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._threads: list = []
        self._idle = 0
        self._queued = 0
        self._closed = False

    def submit(self, fn: Callable[..., Any], *args: Any) -> Future:
        """Queue ``fn(*args)``.

        Parameters:
            fn: The function.
            args: Its arguments.

        Returns:
            A future for its result.

        Raises:
            RuntimeError: The pool has been shut down.
        """
        future: Future = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._queued += 1
            self._queue.put((future, fn, args))
            if self._queued > self._idle and len(self._threads) < self._max_workers:
                thread = threading.Thread(target=self._work, name="%s_%d" % (self._prefix, len(self._threads)), daemon=True)
                self._threads.append(thread)
                thread.start()
        return future

    def _work(self) -> None:
        """Worker loop: take work until told to stop (``None``)."""
        while True:
            with self._lock:
                self._idle += 1
            item = self._queue.get()
            with self._lock:
                self._idle -= 1
                if item is not None:
                    self._queued -= 1
            if item is None:
                return
            future, fn, args = item
            if not future.set_running_or_notify_cancel():
                del item, future, fn, args
                continue
            try:
                result = fn(*args)
            except BaseException as e:  # the caller of the future decides what a failure means
                future.set_exception(e)
                del e
            else:
                future.set_result(result)
                del result
            # Nothing from this call stays referenced while the worker idles (arguments can carry credentials).
            del item, future, fn, args

    def shutdown(self, wait: bool = False, cancel_futures: bool = True) -> None:
        """Stop taking work; optionally cancel what has not started and wait for the workers.

        Parameters:
            wait: Join the workers. False (the default) never blocks, however long a running call takes.
            cancel_futures: Cancel the work still queued.
        """
        with self._lock:
            self._closed = True
            threads = list(self._threads)
        if cancel_futures:
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                if item is not None:
                    item[0].cancel()
                    with self._lock:
                        self._queued -= 1
        for _ in threads:
            self._queue.put(None)
        if wait:
            for thread in threads:
                thread.join()
