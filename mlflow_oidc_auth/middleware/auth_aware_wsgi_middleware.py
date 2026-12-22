"""
Auth Passing WSGI Middleware

This middleware passes FastAPI authentication information to Flask via WSGI environ.
It acts as a bridge between FastAPI's authentication middleware and Flask's WSGI application.
"""

import contextvars
import itertools
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Optional

from asgiref.sync import sync_to_async
from asgiref.wsgi import WsgiToAsgi, WsgiToAsgiInstance

from starlette.types import Receive, Scope, Send
import asyncio
from types import TracebackType

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.entities.auth_context import AUTH_CONTEXT_KEY, AuthContext
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.middleware.request_gate import is_probe

logger = get_logger()

#: asgiref's own ``run_wsgi_app``, without its ``@sync_to_async`` (see ``_ThreadPoolWsgiToAsgiInstance``).
_RUN_WSGI_APP = WsgiToAsgiInstance.__dict__["run_wsgi_app"].func

#: Runs the Flask requests of this process: ``WSGI_THREADS`` threads (default 4). Its threads start
#: on first use, so a server that forks its workers after importing the app still gets one pool each.
_WSGI_EXECUTOR = ThreadPoolExecutor(max_workers=config.WSGI_THREADS, thread_name_prefix="mlflow-oidc-wsgi")


#: Reads the further chunks of streamed responses. Not ``_WSGI_EXECUTOR``: a download would wait for
#: every long request in progress, at every chunk.
_STREAM_EXECUTOR = ThreadPoolExecutor(max_workers=config.WSGI_THREADS, thread_name_prefix="mlflow-oidc-wsgi-stream")

#: The responses that may be streamed without a thread at a time. MLflow keeps a copy of a remote
#: artifact on disk until its download ends, so their number stays bounded: any more hold a thread each.
_STREAMS = threading.BoundedSemaphore(4 * config.WSGI_THREADS)


class _Streaming(Exception):
    """Raised through asgiref's ``run_wsgi_app`` to end it: the response is sent from the event loop."""


class _ThreadPoolWsgiToAsgiInstance(WsgiToAsgiInstance):
    """asgiref's per-request WSGI adapter, with the WSGI call on a bounded thread pool.

    asgiref decorates ``WsgiToAsgiInstance.run_wsgi_app`` with a bare ``@sync_to_async``, which is
    ``thread_sensitive=True``. Outside Django nothing sets a thread-sensitive context, so every call
    in the process runs on ``SyncToAsync.single_thread_executor``: one thread for all Flask requests
    of a uvicorn worker. A long request then delays every other request of that worker, for its
    whole run and for as long as its response takes to drain to a slow client.

    ``thread_sensitive=False`` runs each request on ``_WSGI_EXECUTOR`` instead. Not on the event
    loop's default executor, which has ``min(32, CPUs + 4)`` threads: every request in flight holds
    its response in memory, and CPU-bound requests do not finish sooner in parallel under the GIL.
    With 8 large searches at once, the default executor doubled a worker's memory and made the
    slowest search 2.5 times longer, for no more searches served; 4 threads kept writes passing the
    searches and bounded both (issue #482).

    Admin demo generation runs alone among the requests of the process; the gate that does it is
    ASGI middleware (``middleware/request_gate.py``), so requests wait for it on the event loop and
    hold no thread of this pool meanwhile.

    A response that arrives in several chunks, an artifact download above all, gives its thread back
    after the first one (issue #551). Each further chunk is read on ``_STREAM_EXECUTOR`` and sent from
    the event loop, so a client that stops reading holds no thread. A response already in memory keeps
    its thread until it is sent: that is what bounds the memory such responses take.
    """

    def __init__(self, wsgi_application: Callable[..., Iterable[bytes]], duplicate_header_limit: Optional[int] = 100) -> None:
        super().__init__(self._until_streaming, duplicate_header_limit)
        self._application = wsgi_application
        # Runs the application and every chunk of its body: a generator that enters a context (Flask's
        # ``stream_with_context``) has to leave it in the same one.
        self._context = contextvars.copy_context()
        self._chunks: Iterator[bytes] = iter(())
        self._close: Callable[[], object] = lambda: None
        # Who closes a body that is to be streamed when the request is cancelled at that moment.
        self._handover = threading.Lock()
        self._handed_over = self._abandoned = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self._send = send
        await super().__call__(scope, receive, send)

    def _until_streaming(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        """The application as asgiref runs it: raises :class:`_Streaming`, before anything is sent, to give the thread back."""
        body = self._context.run(self._application, environ, start_response)
        self._close = getattr(body, "close", self._close)
        chunks = iter(body)
        first = next((chunk for chunk in iter(lambda: self._context.run(next, chunks, None), None) if chunk), b"")
        rest = iter(lambda: self._context.run(next, chunks, None), None)
        self._chunks = itertools.chain((first,), rest)
        if self._is_whole(first) or not _STREAMS.acquire(blocking=False):
            return self._chunks
        raise _Streaming

    def _is_whole(self, first: bytes) -> bool:
        """Whether ``first`` is all of the body, or as good as: larger than any file is read at a time."""
        return not first or len(first) == self.response_content_length or len(first) > STREAMED_RESPONSE_THRESHOLD_BYTES

    def _run(self, body: Any) -> bool:
        """Run the application and send its response; True when the response is left for the event loop to stream."""
        try:
            _RUN_WSGI_APP(self, body)
        except _Streaming:
            with self._handover:
                self._handed_over = not self._abandoned
            if not self._handed_over:
                self._finish()
            return self._handed_over
        except BaseException:
            self._close_body()
            raise
        self._close_body()
        return False

    _run_on_thread = sync_to_async(_run, thread_sensitive=False, executor=_WSGI_EXECUTOR)

    async def run_wsgi_app(self, body: Any) -> None:
        try:
            streaming = await self._run_on_thread(body)
        except BaseException:
            # Cancelled, most likely, while the thread went on: it closes the body unless it has just handed it over.
            with self._handover:
                self._abandoned = True
            if self._handed_over:
                _STREAM_EXECUTOR.submit(self._finish)
            raise
        if streaming:
            await self._stream()

    async def _stream(self) -> None:
        """Send the response chunk by chunk, holding a thread only while a chunk is read."""
        reading: Future[Optional[bytes]] = Future()
        reading.set_result(None)
        try:
            await self._send(self.response_start)
            left = self.response_content_length
            while left is None or left > 0:
                reading = _STREAM_EXECUTOR.submit(next, self._chunks, None)
                chunk = await asyncio.wrap_future(reading)
                if chunk is None:
                    break
                if left is not None:
                    chunk = chunk[:left]
                    left -= len(chunk)
                await self._send({"type": "http.response.body", "body": chunk, "more_body": True})
            await self._send({"type": "http.response.body"})
        finally:
            # After the read in progress, which a cancelled request leaves running.
            reading.add_done_callback(lambda _: _STREAM_EXECUTOR.submit(self._finish))

    def _finish(self) -> None:
        try:
            self._close_body()
        finally:
            _STREAMS.release()

    def _close_body(self) -> None:
        """Close the response body, which asgiref leaves to garbage collection: MLflow deletes a downloaded copy then."""
        try:
            self._context.run(self._close)
        except Exception as e:
            logger.warning("Closing a response failed: %s: %s", type(e).__name__, e)


#: Runs the Flask requests to ``request_gate.GATE_FREE_PATHS`` (``/health``, ``/version``, see ``request_gate.is_probe``), so a liveness probe
#: still answers when clients that stop reading their responses hold every thread of ``_WSGI_EXECUTOR``.
_GATE_FREE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mlflow-oidc-wsgi-probe")


class _GateFreeWsgiToAsgiInstance(WsgiToAsgiInstance):
    """asgiref's per-request WSGI adapter for the gate-free paths, on their own pool."""

    run_wsgi_app = sync_to_async(_RUN_WSGI_APP, thread_sensitive=False, executor=_GATE_FREE_EXECUTOR)


class WSGIMiddleware(WsgiToAsgi):
    """``asgiref.wsgi.WsgiToAsgi`` that runs the WSGI application on a thread pool.

    See ``_ThreadPoolWsgiToAsgiInstance`` for why the stock adapter is not used.
    """

    async def __call__(self, scope, receive, send):
        instance = _GateFreeWsgiToAsgiInstance if scope.get("type") == "http" and is_probe(scope) else _ThreadPoolWsgiToAsgiInstance
        await instance(self.wsgi_application, self.duplicate_header_limit)(scope, receive, send)


#: A non-HEAD ``200`` response declaring more than this many bytes is sent without ``Content-Length``,
#: so Uvicorn sends it chunked. Proxies that cap non-streamed responses then stream it through
#: instead of failing it (Cloud Run refuses non-streamed HTTP/1 responses over 32 MiB). MLflow pages
#: its reads by item count, not size, so any read can get there: a run search page, a whole trace, an
#: artifact. Smaller responses, the bulk of the traffic, keep their exact length.
STREAMED_RESPONSE_THRESHOLD_BYTES = 16 << 20


def _declared_length(value: str) -> int:
    """The byte count a ``Content-Length`` value declares.

    Parameters:
        value: The header value. Only ASCII digits are a length (RFC 9110), so ``+1``, ``1_000`` or ``1e9`` are not.

    Returns:
        The declared length, or -1 when ``value`` is not one.
    """
    value = value.strip()
    return int(value) if value.isascii() and value.isdigit() else -1


def _without_large_content_length(method: str, status: str, headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """``headers`` with ``Content-Length`` removed when it declares a large ``200`` body.

    HEAD keeps its length: it reports the size of the GET body, which a client may rely on. Any other
    status (a ``206`` range reply above all) keeps its framing, as does a length that is not a number.

    Parameters:
        method: The request method (WSGI ``REQUEST_METHOD``).
        status: The WSGI status line, e.g. ``"200 OK"``.
        headers: The response headers as Flask passes them to ``start_response``.

    Returns:
        The headers to send, a new list when one is removed.
    """
    if method == "HEAD" or status.split(" ", 1)[0] != "200":
        return headers
    if not any(name.lower() == "content-length" and _declared_length(value) > STREAMED_RESPONSE_THRESHOLD_BYTES for name, value in headers):
        return headers
    return [(name, value) for name, value in headers if name.lower() != "content-length"]


class AuthInjectingWSGIApp:
    """
    WSGI app wrapper that injects FastAPI authentication info into environ.

    This wrapper sits between WSGIMiddleware and the Flask app to inject
    authentication information from the ASGI scope into the WSGI environ.
    """

    def __init__(self, flask_app, scope: Scope):
        self.flask_app = flask_app
        self.scope = scope

    def __call__(self, environ, start_response):
        """WSGI app callable that injects auth info before calling Flask app."""

        # Extract AuthContext from ASGI scope (set by AuthMiddleware)
        auth_context = self.scope.get(AUTH_CONTEXT_KEY)
        if isinstance(auth_context, AuthContext):
            logger.debug(
                f"Injecting AuthContext into WSGI environ: username={auth_context.username}, is_admin={auth_context.is_admin}, workspace={auth_context.workspace}"
            )
            # Inject AuthContext as a single object — bridge functions read from this
            environ[AUTH_CONTEXT_KEY] = auth_context

        def start_response_with_framing(
            status: str,
            headers: list[tuple[str, str]],
            exc_info: tuple[type[BaseException], BaseException, TracebackType | None] | None = None,
        ) -> object:
            # Flask's response hooks have run, so this is the final length of the filtered body.
            headers = _without_large_content_length(environ.get("REQUEST_METHOD", ""), status, headers)
            return start_response(status, headers, exc_info)

        return self.flask_app(environ, start_response_with_framing)


class AuthAwareWSGIMiddleware:
    """
    Custom WSGI Middleware that passes FastAPI authentication information to Flask.

    This middleware:
    1. Extracts the ASGI scope
    2. Creates an auth-injecting wrapper around the Flask app
    3. Uses WSGIMiddleware to handle the ASGI-to-WSGI conversion
    """

    def __init__(self, flask_app):
        self.flask_app = flask_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            # Create auth-injecting wrapper for this request
            auth_injecting_app = AuthInjectingWSGIApp(self.flask_app, scope)

            # asgiref's WsgiToAsgi adapter (on a thread pool, see WSGIMiddleware) handles the
            # ASGI-to-WSGI conversion. This avoids depending on Starlette's deprecated WSGI adapter.
            wsgi_adapter = WSGIMiddleware(auth_injecting_app)
            await wsgi_adapter(scope, receive, send)
        else:
            # For non-HTTP requests (websocket/lifespan) try calling the
            # provided Flask app directly. If it is a callable that returns
            # an awaitable (e.g. AsyncMock or an ASGI-wrapped app), await it.
            # Otherwise, fall back to WSGI->ASGI adaptation which will likely
            # raise for unsupported scope types (mirroring asgiref behaviour).
            if callable(self.flask_app):
                result = self.flask_app(scope, receive, send)
                # If the call returned an awaitable, await it.
                if asyncio.iscoroutine(result) or asyncio.isfuture(result):
                    await result
                    return

            # Fall back to WSGI->ASGI adaptation for non-callable or sync WSGI apps
            adapter = WSGIMiddleware(self.flask_app)
            await adapter(scope, receive, send)
