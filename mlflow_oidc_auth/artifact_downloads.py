"""Proxied artifact downloads on MLflow's FastAPI router, so a slow client holds no Flask thread (issue #551).

Flask requests share ``WSGI_THREADS`` threads per worker (default 4), and a download through Flask
keeps one until its client has read the last byte: a few slow downloads stop the worker from
answering anything else on MLflow's API. MLflow's FastAPI router sends files from the event loop.

Only downloads are taken from it. Uploads stay on Flask: the WSGI bridge spools a body to disk before
it takes a thread, and is several times faster than the router's upload.
"""

import functools
from collections.abc import Callable
from typing import Any, Optional

from fastapi import APIRouter
from fastapi.responses import FileResponse
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from mlflow_oidc_auth.middleware.auth_aware_wsgi_middleware import without_large_content_length
from mlflow_oidc_auth.middleware.route_path import artifact_download_prefixes

#: What MLflow's Flask handler sends at a time. Every chunk crosses every middleware, and Starlette's
#: 64 KiB made large downloads a third slower (``scripts/bench_artifact_download.py``).
CHUNK_BYTES = 1 << 20


class _Download(Response):
    """MLflow's file response, framed as the WSGI bridge frames it: no ``Content-Length`` on a large ``200``."""

    def __init__(self, file: FileResponse) -> None:
        super().__init__(status_code=file.status_code)
        file.chunk_size = CHUNK_BYTES
        self._file = file

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def reframe(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = [(name.decode("latin-1"), value.decode("latin-1")) for name, value in message.get("headers", [])]
                kept = without_large_content_length(scope["method"], str(message["status"]), headers)
                message = {**message, "headers": [(name.encode("latin-1"), value.encode("latin-1")) for name, value in kept]}
            await send(message)

        await self._file(scope, receive, reframe)


def _framed(endpoint: Callable[..., Any]) -> Callable[..., Any]:
    # ``wraps`` keeps the signature FastAPI reads, and leaves the endpoint MLflow's to the route walk,
    # which refuses it to non-admins should no validator cover it.
    @functools.wraps(endpoint)
    async def download(*args: Any, **kwargs: Any) -> Any:
        response = await endpoint(*args, **kwargs)
        return _Download(response) if isinstance(response, FileResponse) else response

    return download


def _build() -> Optional[APIRouter]:
    if not artifact_download_prefixes():
        return None
    from mlflow.server.artifact_router import artifact_router

    router = APIRouter()
    for route in artifact_router.routes:
        if getattr(route, "methods", None) == {"GET"}:
            router.add_api_route(route.path, _framed(route.endpoint), methods=["GET"], dependencies=route.dependencies)
    return router


#: The download routes, or None on an MLflow whose downloads stay on Flask.
artifact_download_router = _build()
