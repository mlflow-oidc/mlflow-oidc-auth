"""MLflow's tracking tools over HTTP, for MCP clients such as AI assistants (issue #552).

MLflow 3.19 can serve its tracking tools at ``/mcp`` (``MLFLOW_SERVER_ENABLE_MCP``, off by default). A
tool does not touch MLflow's store: it sends an ordinary tracking API request, in process, back
through the whole application with the caller's ``Authorization`` and ``X-MLFLOW-WORKSPACE``. That
request is authenticated and authorized like any other, so a tool can do what its caller can and no
more. The session cookie is not passed on, hence ``/mcp`` takes ``Authorization`` credentials only.
"""

import os
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import Any

from fastapi import FastAPI

from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.middleware.route_path import static_prefix

logger = get_logger()

_STATE_KEY = "mlflow_oidc_auth_mcp"


def mcp_path() -> str:
    """The path of the MCP endpoint: ``/mcp``, under MLflow's ``--static-prefix`` when one is set."""
    return f"{static_prefix()}/mcp"


def is_mcp_enabled() -> bool:
    """Whether MLflow is asked to serve the endpoint; False on an MLflow older than 3.19."""
    try:
        from mlflow.environment_variables import MLFLOW_SERVER_ENABLE_MCP
    except ImportError:
        if os.environ.get("MLFLOW_SERVER_ENABLE_MCP", "").lower() in ("true", "1"):
            logger.warning("MLFLOW_SERVER_ENABLE_MCP has no effect: it needs MLflow 3.19 or later")
        return False
    return bool(MLFLOW_SERVER_ENABLE_MCP.get())


def include_mcp(app: FastAPI) -> None:
    """Serve MLflow's MCP endpoint from ``app``, when it is enabled.

    A server that cannot offer it (the ``mlflow[mcp]`` extra is missing, a setting is invalid) still
    starts, without the endpoint and with an error in the log.

    Parameters:
        app: The complete application, middleware included: every tool call goes through it.
    """
    if not is_mcp_enabled():
        return
    path = mcp_path()
    try:
        from mlflow.mcp.http_server import create_server_mcp_app
        from mlflow.server.fastapi_security import init_fastapi_security

        mcp = create_server_mcp_app(path, app)
        # MLflow's Host and Origin checks, which it applies to its whole app: a tool's own request does
        # not carry the Origin, so nothing behind this route could refuse a page of another site.
        init_fastapi_security(mcp)
    except ImportError as e:
        logger.error("MLFLOW_SERVER_ENABLE_MCP is set, but %s is not served: install 'mlflow[mcp]' (%s)", path, e)
        return
    except Exception as e:
        logger.error("MLFLOW_SERVER_ENABLE_MCP is set, but %s is not served: %s: %s", path, type(e).__name__, e)
        return
    # A route, as MLflow adds it: a mount would redirect /mcp to /mcp/, which not every client follows.
    app.add_route(path, mcp, methods=["GET", "POST", "DELETE"])
    setattr(app.state, _STATE_KEY, mcp)
    logger.info("Serving MLflow's tracking tools to MCP clients at %s", path)


def serves_mcp(app: Any) -> bool:
    """Whether ``app`` serves the MCP endpoint."""
    return getattr(getattr(app, "state", None), _STATE_KEY, None) is not None


def mcp_lifespan(app: FastAPI) -> AbstractAsyncContextManager[Any]:
    """What has to run for as long as ``app`` serves the MCP endpoint; nothing when it does not."""
    mcp = getattr(app.state, _STATE_KEY, None)
    return mcp.router.lifespan_context(mcp) if mcp is not None else nullcontext()
