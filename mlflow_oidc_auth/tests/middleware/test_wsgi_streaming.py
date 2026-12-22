"""A streamed response holds no WSGI thread while its client reads (issue #551)."""

import asyncio
import contextvars
import threading

import pytest
from flask import Flask, Response, request, stream_with_context

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.middleware import auth_aware_wsgi_middleware as bridge
from mlflow_oidc_auth.middleware.auth_aware_wsgi_middleware import AuthAwareWSGIMiddleware


def _scope(path="/"):
    return {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
    }


async def _receive():
    return {"type": "http.request", "body": b"", "more_body": False}


async def _get(app, path="/", send=None):
    sent = []

    async def collect(message):
        sent.append(message)

    await AuthAwareWSGIMiddleware(app)(_scope(path), _receive, send or collect)
    return sent


def _body(sent):
    return b"".join(message.get("body", b"") for message in sent)


class _Chunks:
    """A WSGI body that records when it is closed."""

    def __init__(self, chunks, before=lambda index: None):
        self.chunks, self.before, self.index, self.closed = chunks, before, 0, threading.Event()

    def __iter__(self):
        return self

    def __next__(self):
        if self.index == len(self.chunks):
            raise StopIteration
        self.before(self.index)
        self.index += 1
        return self.chunks[self.index - 1]

    def close(self):
        assert not self.closed.is_set(), "closed twice"
        self.closed.set()


def _serving(body, headers=()):
    def app(environ, start_response):
        if environ["PATH_INFO"] == "/other":
            start_response("200 OK", [("Content-Length", "2")])
            return [b"ok"]
        start_response("200 OK", list(headers))
        return body() if callable(body) else body

    return app


@pytest.fixture(autouse=True)
def _every_stream_is_given_back():
    yield
    limit = 4 * config.WSGI_THREADS
    deadline = threading.Event()
    for _ in range(100):
        if bridge._STREAMS._value == limit:
            return
        deadline.wait(0.05)
    pytest.fail(f"{limit - bridge._STREAMS._value} streams were never given back")


class TestAStalledClient:
    async def _stall(self, app, count):
        """``count`` clients that read the first chunk and then nothing; returns their tasks once all have it."""
        waiting, never = [asyncio.Event() for _ in range(count)], asyncio.Event()

        def client(ready):
            async def send(message):
                if message["type"] == "http.response.body":
                    ready.set()
                    await never.wait()

            return send

        tasks = [asyncio.ensure_future(_get(app, send=client(ready))) for ready in waiting]
        await asyncio.wait_for(asyncio.gather(*(ready.wait() for ready in waiting)), 10)
        return tasks

    async def test_other_requests_are_still_answered(self):
        bodies = []

        def body():
            bodies.append(_Chunks([b"a"] * 3))
            return bodies[-1]

        app = _serving(body)
        tasks = await self._stall(app, config.WSGI_THREADS * 2)
        try:
            sent = await asyncio.wait_for(_get(app, "/other"), 5)
            assert _body(sent) == b"ok"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        assert await asyncio.to_thread(lambda: all(body.closed.wait(5) for body in bodies)), "a client that left keeps its file"

    async def test_past_the_limit_a_response_holds_its_thread(self):
        """So the copies MLflow keeps on disk stay bounded."""
        limit = 4 * config.WSGI_THREADS
        app = _serving(lambda: _Chunks([b"a"] * 3))
        tasks = await self._stall(app, limit)
        try:
            assert not bridge._STREAMS.acquire(blocking=False)
            assert _body(await asyncio.wait_for(_get(app), 5)) == b"aaa", "one more is still served"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class TestTheResponse:
    @pytest.mark.parametrize("chunks", [[b"one"], [b"one", b"", b"two"], [b"", b"one", b"two"], [b""], []])
    @pytest.mark.parametrize("declared", [True, False])
    async def test_arrives_whole_and_is_closed(self, chunks, declared):
        body, whole = _Chunks(chunks), b"".join(chunks)
        sent = await _get(_serving(body, [("Content-Length", str(len(whole)))] if declared else []))
        assert _body(sent) == whole
        assert [message["type"] for message in sent].count("http.response.start") == 1
        assert sent[0]["status"] == 200 and not sent[-1].get("more_body")
        assert await asyncio.to_thread(body.closed.wait, 5)

    async def test_never_exceeds_its_declared_length(self):
        sent = await _get(_serving(_Chunks([b"abc", b"def", b"ghi"]), [("Content-Length", "5")]))
        assert _body(sent) == b"abcde"

    async def test_one_already_in_memory_keeps_its_thread(self, monkeypatch):
        """The threads bound the memory that large query results take."""
        large = b"x" * (bridge.STREAMED_RESPONSE_THRESHOLD_BYTES + 1)
        with monkeypatch.context() as patched:
            patched.setattr(bridge, "_STREAMS", None)
            for body in ([b"small"], [large]):
                assert _body(await _get(_serving(body, [("Content-Length", str(len(body[0])))]))) == body[0]

    async def test_a_failure_midway_is_raised_and_the_body_closed(self):
        def fail(index):
            if index == 1:
                raise OSError("disk")

        body = _Chunks([b"a", b"b"], before=fail)
        with pytest.raises(OSError, match="disk"):
            await _get(_serving(body))
        assert await asyncio.to_thread(body.closed.wait, 5)

    async def test_a_failure_of_the_first_chunk_closes_the_body(self):
        def fail(index):
            raise OSError("disk")

        body = _Chunks([b"a", b"b"], before=fail)
        with pytest.raises(OSError, match="disk"):
            await _get(_serving(body))
        assert body.closed.is_set()

    async def test_a_client_leaving_before_the_first_chunk_leaks_nothing(self):
        """The thread goes on after the request is gone; the fixture above counts the streams."""
        started, go_on, body = threading.Event(), threading.Event(), _Chunks([b"a", b"b"])

        def slow():
            started.set()
            go_on.wait(10)
            return body

        task = asyncio.ensure_future(_get(_serving(slow)))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        go_on.set()
        await asyncio.gather(task, return_exceptions=True)
        assert await asyncio.to_thread(body.closed.wait, 5)

    async def test_a_body_handed_over_to_a_cancelled_request_is_closed_once(self, monkeypatch):
        """The request is cancelled after the thread handed the body over, before the event loop took it."""
        body = _Chunks([b"a", b"b"])
        run = bridge._ThreadPoolWsgiToAsgiInstance.__dict__["_run_on_thread"]

        async def cancelled(self, request_body):
            assert await run.__get__(self, type(self))(request_body)
            raise asyncio.CancelledError

        monkeypatch.setattr(bridge._ThreadPoolWsgiToAsgiInstance, "_run_on_thread", cancelled)
        with pytest.raises(asyncio.CancelledError):
            await _get(_serving(body))
        assert await asyncio.to_thread(body.closed.wait, 5)

    async def test_a_failing_close_does_not_fail_the_response(self):
        body = _Chunks([b"a", b"b"])
        body.close = lambda: 1 / 0
        assert _body(await _get(_serving(body))) == b"ab"

    async def test_a_client_leaving_during_a_read_closes_the_body_after_it(self):
        reading, go_on = threading.Event(), threading.Event()

        def block(index):
            if index == 1:
                reading.set()
                go_on.wait(10)

        body = _Chunks([b"a", b"b"], before=block)
        task = asyncio.ensure_future(_get(_serving(body)))
        assert await asyncio.to_thread(reading.wait, 5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not body.closed.is_set(), "closed while it was being read"
        go_on.set()
        assert await asyncio.to_thread(body.closed.wait, 5)

    async def test_a_generator_keeps_its_flask_context(self):
        """Every chunk may run on another thread; the context the first one entered is left in the same one."""
        app, seen = Flask(__name__), []
        setting = contextvars.ContextVar("setting", default="unset")

        @app.get("/")
        def view():
            setting.set("mine")

            def generate():
                for _ in range(3):
                    seen.append((request.path, setting.get()))
                    yield b"x"

            return Response(stream_with_context(generate()))

        assert _body(await _get(app)) == b"xxx"
        assert seen == [("/", "mine")] * 3
