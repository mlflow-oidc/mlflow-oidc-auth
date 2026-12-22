"""
FastAPI Permission Middleware for MLflow OIDC Auth.

This middleware enforces authorization on FastAPI-native routes (gateway invocations,
OTel trace ingestion, assistant, job API, MCP server registry, skill registry, MCP endpoint) that bypass Flask and
therefore bypass the Flask ``before_request_hook``. Any other FastAPI route that is not the
plugin's own (those authorize in their dependencies) and has no validator is refused to
non-admins, as is any mount other than MLflow's Flask app: an unmapped route is an unauthorized
route.

It mirrors the upstream ``add_fastapi_permission_middleware`` from
``mlflow/server/auth/__init__.py`` but uses our OIDC-based authentication context
(set by ``AuthMiddleware``) instead of upstream's Basic-Auth-only approach.
"""

from __future__ import annotations

import asyncio
import functools
import importlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.routing import APIRoute, APIWebSocketRoute
from mlflow.protos.databricks_pb2 import PERMISSION_DENIED, UNAUTHENTICATED
from starlette.responses import JSONResponse, Response
from starlette.routing import Match, Mount, Route, WebSocketRoute, compile_path

from mlflow_oidc_auth.bridge.user import clear_auth_context, set_auth_context
from mlflow_oidc_auth.entities.auth_context import AUTH_CONTEXT_KEY, AUTH_METHOD_BASIC, AUTH_METHOD_BEARER, AUTH_METHOD_WORKLOAD, AuthContext
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.middleware.mcp_http import mcp_path, serves_mcp
from mlflow_oidc_auth.responses.client_error import fail_closed_body, mlflow_error_body
from mlflow_oidc_auth.middleware.auth_aware_wsgi_middleware import AuthAwareWSGIMiddleware
from mlflow_oidc_auth.middleware.mcp_server_registry import finalize_mcp_response, get_mcp_server_validator, is_mcp_server_path
from mlflow_oidc_auth.middleware.skill_registry import (
    finalize_skill_response,
    get_skill_registry_validator,
    is_skill_registry_path,
    prepare_admin_skill_request,
)
from mlflow_oidc_auth.middleware.route_path import is_unprotected_route, routed_path
from mlflow_oidc_auth.utils.permissions import can_use_gateway_endpoint
from mlflow_oidc_auth.validators.job_submission import can_submit_job

logger = get_logger()


# ---------------------------------------------------------------------------
# Route patterns that need the request body to extract the endpoint name
# (passthrough / chat-completion / embeddings / responses / messages)
# ---------------------------------------------------------------------------
_ROUTES_NEEDING_BODY = frozenset(
    (
        "/gateway/mlflow/v1/chat/completions",
        "/gateway/openai/v1/chat/completions",
        "/gateway/openai/v1/embeddings",
        "/gateway/openai/v1/responses",
        "/gateway/anthropic/v1/messages",
        # MLflow 3.17+: TypeSafe System One passthrough (mlflow.server.gateway_api)
        "/gateway/typesafe/v1/systemone",
    )
)

# MLflow 3.17+: OpenAI-compatible model discovery. Each listed model's ``id`` is a gateway endpoint
# name; the list is narrowed to the endpoints the caller may USE (see
# _filtered_gateway_models_response), as MLflow's own auth plugin does.
_GATEWAY_MODELS_PATH = "/gateway/mlflow/v1/models"

# Compiled patterns for Gemini routes that embed the endpoint name in the URL
_GEMINI_GENERATE = re.compile(r"^/gateway/gemini/v1beta/models/([^/:]+):generateContent$")
_GEMINI_STREAM = re.compile(r"^/gateway/gemini/v1beta/models/([^/:]+):streamGenerateContent$")

# Pattern: /gateway/{endpoint_name}/mlflow/invocations
_INVOCATIONS_RE = re.compile(r"^/gateway/([^/]+)/mlflow/invocations$")

# Pattern: /gateway/proxy/{endpoint_name}/{path:path} — MLflow's raw provider passthrough
# (mlflow.server.gateway_api.raw_proxy). The endpoint is the first segment after /proxy/; the rest
# is the provider path, which — like Starlette's ``{path:path}`` — may be empty.
_RAW_PROXY_RE = re.compile(r"^/gateway/proxy/([^/]+)/.*$")

# MLflow's FastAPI job API (mlflow.server.job_api.job_api_router)
_JOBS_PREFIX = "/ajax-api/3.0/jobs"
_JOBS_SEARCH_PATH = _JOBS_PREFIX + "/search"
_ASSISTANT_PREFIX = "/ajax-api/3.0/mlflow/assistant"


# This plugin's credentials: the session cookie and the Basic/Bearer ``Authorization`` header.
# MLflow's gateway forwards the caller's headers to the endpoint's provider on its passthrough and
# proxy routes, stripping only its own ``X-MLflow-Authorization`` — see _strip_client_credentials.
_GATEWAY_PREFIX = "/gateway/"

# The gateway routes that never forward the caller's headers to a provider: MLflow's typed
# invocations and chat-completions handlers call the provider's own chat/embeddings methods, which
# send only the provider's headers. ``Authorization`` is kept on these, because a "sanitize"
# guardrail makes MLflow call back into its own invocations route with the caller's Authorization.
_TYPED_GATEWAY_ROUTE = re.compile(r"^/gateway/(?:[^/]+/mlflow/invocations|mlflow/v1/chat/completions)$")


def _strip_client_credentials(request: Request, path: str) -> None:
    """Remove this plugin's credentials from a gateway request before MLflow handles it.

    MLflow's AI gateway copies the caller's headers onto the request it sends to a third-party
    provider (``dict(request.headers)`` on the passthrough and proxy routes, merged under the
    provider's own headers). The session cookie would then reach every provider, and the caller's
    IdP token or access token would reach any provider that puts its API key in a header of its own
    (``api-key``, ``x-api-key``, ``x-goog-api-key``). Authentication and authorization have already
    run when this is called.

    The cookie is removed on every gateway route: nothing downstream reads it. ``Authorization`` is
    removed everywhere except the typed routes that never forward headers (``_TYPED_GATEWAY_ROUTE``)
    — including on any gateway route MLflow adds later, so an unknown route is the safe case. The
    one thing that costs: a sanitize guardrail on a passthrough or proxy route cannot call back into
    MLflow with the caller's token, so it fails closed.

    Mutates ``request.scope["headers"]``, which the route handler reads.
    """
    drop = {b"cookie"} if _TYPED_GATEWAY_ROUTE.match(path) else {b"cookie", b"authorization"}
    request.scope["headers"] = [(name, value) for name, value in request.scope.get("headers", []) if name.lower() not in drop]


# ---------------------------------------------------------------------------
# Endpoint-name extraction (mirrors upstream _extract_gateway_endpoint_name)
# ---------------------------------------------------------------------------


def _extract_gateway_endpoint_name(path: str, body: dict[str, Any] | None) -> str | None:
    """Extract endpoint name from gateway routes.

    Supports:
    - ``/gateway/{endpoint_name}/mlflow/invocations``
    - Passthrough routes (endpoint in request body as ``model``)
    - Gemini routes (endpoint in URL path segment)
    - ``/gateway/proxy/{endpoint_name}/{path}`` (raw provider passthrough)
    """
    # Pattern 1: /gateway/{endpoint_name}/mlflow/invocations
    if match := _INVOCATIONS_RE.match(path):
        return match.group(1)

    # Pattern 2-6: Passthrough routes (endpoint in request body as "model")
    if path in _ROUTES_NEEDING_BODY:
        if body:
            return body.get("model")
        return None

    # Pattern 7-8: Gemini routes (endpoint in URL path)
    if match := _GEMINI_GENERATE.match(path):
        return match.group(1)
    if match := _GEMINI_STREAM.match(path):
        return match.group(1)

    # Pattern 9: raw provider passthrough, endpoint in the first path segment after /proxy/
    if match := _RAW_PROXY_RE.match(path):
        return match.group(1)

    return None


# ---------------------------------------------------------------------------
# Per-route validator factories
# ---------------------------------------------------------------------------


def _get_gateway_validator(
    path: str,
) -> Callable[[str, Request], Awaitable[bool]] | None:
    """Return an async validator for gateway invocation routes.

    Validates that the user has USE permission on the target gateway endpoint. Model discovery
    names no endpoint: any authenticated user may list, and the response is filtered instead.
    """
    if path == _GATEWAY_MODELS_PATH:
        return _get_require_authentication_validator()

    async def validator(username: str, request: Request) -> bool:
        body: dict[str, Any] | None = None
        if path in _ROUTES_NEEDING_BODY:
            try:
                body = await request.json()
                # Cache parsed body so the downstream route handler can reuse it
                # (Starlette request body can only be read once).
                request.state.cached_body = body
            except Exception:
                return False

        endpoint_name = _extract_gateway_endpoint_name(path, body)
        if endpoint_name is None:
            logger.warning("Gateway validator: no endpoint name found in request path %s", path)
            return False

        return can_use_gateway_endpoint(endpoint_name, username)

    return validator


def _otlp_tags_permitted(export: Any) -> bool:
    """Whether an export leaves the tags that say where a trace's files are alone.

    MLflow turns ``mlflow.traceTag.*`` span attributes and resource attributes into trace tags.
    """
    from mlflow.server import otel_api

    from mlflow_oidc_auth.validators._trace_storage import tags_leave_storage_alone

    prefix = "mlflow.traceTag."
    spans = (span for resource in export.resource_spans for scope in resource.scope_spans for span in scope.spans)
    span_tags = ((a.key[len(prefix) :], None) for span in spans for a in span.attributes if a.key.startswith(prefix))
    resource_tags = ((a.key, None) for resource in export.resource_spans for a in resource.resource.attributes)
    return tags_leave_storage_alone(span_tags, mlflow_drops=hasattr(otel_api, "_HANDLER_BLOCKED_TRACE_TAGS")) and tags_leave_storage_alone(
        resource_tags, mlflow_drops=True
    )


def _otlp_trace_ids(body: bytes, media_type: str | None, encoding: str | None) -> list[str]:
    """The ids of the traces an OTLP export writes spans into, read with MLflow's own decoders.

    Raises:
        ValueError: More spans than MLflow takes in one export, or a tag only MLflow may write.
        Exception: Whatever the decoders raise for a body MLflow would refuse too.
    """
    from mlflow import environment_variables
    from google.protobuf.json_format import Parse
    from mlflow.server.otel_api import _convert_otlp_json_ids_to_base64
    from mlflow.tracing.utils import generate_mlflow_trace_id_from_otel_trace_id
    from mlflow.tracing.utils.otlp import decompress_otlp_body
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    if encoding:
        body = decompress_otlp_body(body, encoding.lower())
    export = ExportTraceServiceRequest()
    if media_type == "application/json":
        Parse(_convert_otlp_json_ids_to_base64(body), export, ignore_unknown_fields=True)
    else:
        export.ParseFromString(body)
    limit = getattr(environment_variables, "MLFLOW_OTLP_MAX_SPANS_PER_REQUEST", None)  # MLflow 3.19
    if limit is not None and sum(len(scope.spans) for resource in export.resource_spans for scope in resource.scope_spans) > limit.get():
        raise ValueError("too many spans in one export")
    if not _otlp_tags_permitted(export):
        raise ValueError("a tag only MLflow may write")
    raw_ids = {span.trace_id for resource in export.resource_spans for scope in resource.scope_spans for span in scope.spans if span.trace_id}
    return [generate_mlflow_trace_id_from_otel_trace_id(int.from_bytes(raw, "big")) for raw in raw_ids]


def _experiments_of_existing_traces(body: bytes, media_type: str | None, encoding: str | None) -> set[str]:
    """The experiments of the traces in an OTLP export that already exist."""
    from mlflow.server.handlers import _get_tracking_store

    from mlflow_oidc_auth.validators._trace_storage import experiments_of_existing_traces

    return experiments_of_existing_traces(_get_tracking_store(), _otlp_trace_ids(body, media_type, encoding))


def _get_otel_validator(path: str) -> Callable[[str, Request], Awaitable[bool]] | None:
    """Return an async validator for OTel trace ingestion routes.

    Requires UPDATE permission on the traces of the experiment identified by the
    ``X-Mlflow-Experiment-Id`` header, and on the experiment of every run named in
    ``X-Mlflow-Run-Id``, which MLflow links the ingested traces to. Linking traces to a run
    through its own route takes the same permission. A run that cannot be resolved is refused.
    Spans of a trace that already exists need UPDATE on that trace's experiment, as
    ``StartTraceV3`` does.
    """

    async def validator(username: str, request: Request) -> bool:
        from mlflow_oidc_auth.utils import effective_experiment_permission
        from mlflow_oidc_auth.validators._referenced import referenced_run_permission

        experiment_id = request.headers.get("x-mlflow-experiment-id")
        if not experiment_id:
            logger.warning("OTel validator: missing X-Mlflow-Experiment-Id header")
            return False

        if not effective_experiment_permission(experiment_id, username).trace_permission.can_update:
            return False
        # An empty header names no run: MLflow links nothing then.
        run_ids = {run_id for run_id in request.headers.getlist("x-mlflow-run-id") if run_id}
        try:
            if not all(referenced_run_permission(run_id, username, traces=True).can_update for run_id in run_ids):
                return False
            media_type = (request.headers.get("content-type") or "").split(";")[0].strip()
            if media_type not in _OTLP_MEDIA_TYPES:
                return True  # MLflow answers 400 and stores nothing.
            # Decoding a large export would hold up every other request on the event loop.
            existing = await asyncio.to_thread(_experiments_of_existing_traces, await request.body(), media_type, request.headers.get("content-encoding"))
            return all(effective_experiment_permission(e, username).trace_permission.can_update for e in existing - {experiment_id})
        except Exception as e:
            logger.warning("OTel validator: could not resolve what the export writes to (%s); denying", type(e).__name__)
            return False

    return validator


def _get_require_authentication_validator() -> Callable[[str, Request], Awaitable[bool]]:
    """Return a validator that allows any authenticated user."""

    async def validator(username: str, request: Request) -> bool:
        return True

    return validator


def _get_assistant_validator(path: str) -> Callable[[str, Request], Awaitable[bool]]:
    """Return a validator for MLflow's assistant API (admins never reach it).

    Reads need only a signed-in user, except one that names a ``base_url``, which is part of setting
    a provider up. The only changes open to a user are to a conversation: sending a message and
    acting on a session. Everything else changes the whole server, such as the assistant's settings
    or its installed skills, and is refused (#537), as is any change a later MLflow adds. A message
    may name an experiment, whose configured project directory the assistant's file and shell tools
    then work in: that takes READ on the experiment.
    """

    async def validator(username: str, request: Request) -> bool:
        if path != path.strip():
            return False  # No assistant route is spelled so.
        if path.startswith(f"{_ASSISTANT_PREFIX}/sessions/"):
            return True
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return "base_url" not in request.query_params
        if request.method != "POST" or path.rstrip("/") != f"{_ASSISTANT_PREFIX}/message":
            return False
        try:
            payload = await request.json()
        except Exception:
            return False
        if not isinstance(payload, dict):
            return False
        experiment_id = payload.get("experiment_id")
        if experiment_id is None or experiment_id == "":
            return True
        from mlflow_oidc_auth.validators._referenced import referenced_experiment_permission

        return referenced_experiment_permission(str(experiment_id), username).can_read

    return validator


def _job_id_from_path(path: str) -> str | None:
    """Return the job id a job API path addresses, or None for the submit and search routes.

    ``GET /jobs/{job_id}`` and ``PATCH /jobs/cancel/{job_id}`` carry a job id. ``POST /jobs/``
    (submit) and ``POST /jobs/search`` do not. Any other path under the prefix is treated as
    addressing a job, so it goes through the ownership check and fails closed.

    Parameters:
        path: Routed request path, starting with the job API prefix.

    Returns:
        The job id, or None when the path addresses no single job.
    """
    tail = path[len(_JOBS_PREFIX) :].strip("/")
    if not tail or tail == "search":
        return None
    if tail.startswith("cancel/"):
        return tail[len("cancel/") :]
    return tail


def _job_entity(job_id: str) -> Any:
    """MLflow's record of a job, or None if it cannot be read."""
    try:
        from mlflow.server.jobs import get_job

        return get_job(job_id)
    except Exception:
        logger.debug("Could not resolve job for authorization")
        return None


def _job_creator(job_id: str) -> str | None:
    """Return the username recorded as the creator of a job, or None if it cannot be resolved.

    Parameters:
        job_id: The job id.

    Returns:
        The creator's username; None if the job does not exist, has no recorded creator, or the
        lookup fails.
    """
    return _creator_of(_job_entity(job_id))


def _creator_of(job: Any) -> str | None:
    creator = getattr(job, "creator", None)
    return creator if isinstance(creator, str) and creator else None


def _may_see_job(job_name: Any, params: Any, username: str) -> bool:
    """Whether a job's result may be shown to its creator: not once its traces are out of their reach."""
    from mlflow_oidc_auth.validators.job import can_read_traces_of_job

    try:
        return can_read_traces_of_job(job_name, params, username)
    except Exception as e:
        logger.warning("Could not check the traces of a job (%s); denying", type(e).__name__)
        return False


def _is_job_search(path: str, request: Request) -> bool:
    """True when the request is a job search, whose response is narrowed to the caller's jobs."""
    return request.method == "POST" and path.rstrip("/") == _JOBS_SEARCH_PATH


def _get_job_validator(path: str) -> Callable[[str, Request], Awaitable[bool]]:
    """Return a validator for MLflow's FastAPI job API.

    Jobs carry no experiment scope on this API, so the recorded creator is the boundary, as in
    MLflow's own auth plugin: fetching or cancelling a job by id requires being its creator
    (admins never reach the validator), and to see the result of a job that works on traces,
    still being allowed to read them. A job that does not exist or has no recorded creator is
    denied. Searching jobs needs only authentication; the results are narrowed to the caller's
    own jobs after the handler runs. Submitting a job (``POST`` on the prefix) is authorized
    against the resources its params name (see ``validators.job_submission``). Any other method
    on the prefix is refused.
    """
    job_id = _job_id_from_path(path)

    async def validator(username: str, request: Request) -> bool:
        if job_id is None:
            if path[len(_JOBS_PREFIX) :].strip("/") == "search":
                return _is_job_search(path, request)
            if request.method != "POST":
                return False
            try:
                payload = await request.json()
            except Exception:
                return False
            return can_submit_job(payload, username)
        job = _job_entity(job_id)
        creator = _creator_of(job)
        if creator is None or creator != username:
            return False
        # Cancelling shows no result, and stopping a job stays open to whoever started it.
        cancels = request.method == "PATCH" and path[len(_JOBS_PREFIX) :].startswith("/cancel/")
        return cancels or _may_see_job(getattr(job, "job_name", None), getattr(job, "params", None), username)

    return validator


def _filter_job_search_response(username: str, body: bytes) -> bytes:
    """Keep only the jobs created by ``username`` in a job search response body.

    The creator is taken from each job's ``creator`` field when MLflow includes it, otherwise
    looked up in the job store. A job whose creator cannot be resolved is dropped.

    Parameters:
        username: The caller.
        body: The JSON body returned by the search handler.

    Returns:
        The filtered JSON body.

    Raises:
        ValueError: If the body is not a job search response.
    """
    data = json.loads(body)
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise ValueError("unexpected job search response")
    kept = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        if "creator" in job:
            creator = job.get("creator")
        else:
            job_id = job.get("job_id")
            creator = _job_creator(str(job_id)) if job_id else None
        if creator is not None and creator == username and _may_see_job(job.get("job_name"), job.get("params"), username):
            kept.append(job)
    data["jobs"] = kept
    return json.dumps(data).encode()


async def _filtered_job_search_response(username: str, response: Response) -> Response:
    """Buffer a job search response and return it narrowed to the caller's jobs.

    Non-2xx responses carry no job list and are returned unchanged. If the body cannot be
    filtered, an error is returned instead of the unfiltered list.
    """
    if not 200 <= response.status_code < 300:
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    try:
        filtered = _filter_job_search_response(username, body)
    except Exception:
        logger.error("Failed to filter job search response")
        return JSONResponse(status_code=500, content=fail_closed_body("Failed to filter response"))
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    return Response(content=filtered, status_code=response.status_code, headers=headers, media_type=response.media_type)


def _is_gateway_models_list(path: str, request: Request) -> bool:
    """True for model discovery, whose response is narrowed to the endpoints the caller may USE."""
    return request.method == "GET" and path == _GATEWAY_MODELS_PATH


def _filter_gateway_models_response(username: str, body: bytes) -> bytes:
    """Keep only the models backed by gateway endpoints ``username`` may USE.

    Each model's ``id`` is the endpoint name MLflow's chat and passthrough routes take in
    ``model``. A model whose permission lookup fails is left out rather than shown.

    Raises:
        ValueError: The body is not a models list.
    """
    data = json.loads(body)
    models = data.get("data") if isinstance(data, dict) else None
    if not isinstance(models, list):
        raise ValueError("models response carries no data list")
    visible = []
    for model in models:
        endpoint_name = model.get("id") if isinstance(model, dict) else None
        if not isinstance(endpoint_name, str) or not endpoint_name:
            continue
        try:
            if can_use_gateway_endpoint(endpoint_name, username):
                visible.append(model)
        except Exception as e:
            logger.error("Gateway model discovery: permission check failed: %s", type(e).__name__)
    data["data"] = visible
    return json.dumps(data).encode()


async def _filtered_gateway_models_response(username: str, response: Response, auth_context: Any) -> Response:
    """Buffer a model discovery response and return it narrowed to the caller's usable endpoints.

    The caller's ``AuthContext`` is bridged while the permissions are resolved, as it is for the
    validators: with workspaces enabled, an endpoint with no grant of its own falls back to the
    caller's workspace permission, which cannot be found without it. Non-2xx responses carry no
    list and are returned unchanged; a body that cannot be filtered is an error, never the
    unfiltered list. Response headers are kept, repeated ones included.
    """
    return await _narrowed_response(username, response, auth_context, _filter_gateway_models_response, "gateway model discovery")


async def _narrowed_response(username: str, response: Response, auth_context: Any, narrow: Callable[[str, bytes], bytes], what: str) -> Response:
    """``response`` with its body passed through ``narrow``, under the caller's ``AuthContext``."""
    if not 200 <= response.status_code < 300:
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    token = set_auth_context(auth_context) if isinstance(auth_context, AuthContext) else None
    try:
        filtered = narrow(username, body)
    except Exception as e:
        logger.error("Failed to filter %s response: %s", what, type(e).__name__)
        return JSONResponse(status_code=500, content=fail_closed_body("Failed to filter response"))
    finally:
        if token is not None:
            clear_auth_context(token)
    filtered_response = Response(content=filtered, status_code=response.status_code, media_type="application/json", background=response.background)
    filtered_response.raw_headers.extend((k, v) for k, v in response.raw_headers if k.lower() not in (b"content-length", b"content-type"))
    return filtered_response


def _is_assistant_config(path: str, request: Request) -> bool:
    """True for reading the assistant's settings, which name every experiment with a project."""
    return request.method == "GET" and path.rstrip("/") == f"{_ASSISTANT_PREFIX}/config"


def _filter_assistant_config_response(username: str, body: bytes) -> bytes:
    """Keep only the projects of experiments ``username`` may read, without their server paths.

    MLflow leaves the paths out for remote callers only, and goes by the caller's address; here only
    an admin may set them, so only an admin sees them.

    Raises:
        ValueError: The body is not the settings object.
    """
    from mlflow_oidc_auth.validators._referenced import referenced_experiment_permission

    data = json.loads(body)
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        raise ValueError("assistant settings carry no projects")
    visible = {}
    for experiment_id, project in projects.items():
        try:
            readable = referenced_experiment_permission(str(experiment_id), username).can_read
        except Exception as e:
            logger.warning("Leaving an assistant project out: its experiment could not be checked (%s)", type(e).__name__)
            continue
        if readable and isinstance(project, dict):
            visible[experiment_id] = {k: v for k, v in project.items() if k != "location"}
    return json.dumps({**data, "projects": visible}).encode("utf-8")


def _is_assistant_gateway_models(path: str, request: Request) -> bool:
    """True for the assistant's list of the server's own gateway endpoints."""
    return request.method == "GET" and path.rstrip("/") == f"{_ASSISTANT_PREFIX}/providers/mlflow_gateway/models"


def _filter_assistant_gateway_models_response(username: str, body: bytes) -> bytes:
    """Keep only the gateway endpoints ``username`` may USE, as in gateway model discovery.

    Raises:
        ValueError: The body is not a models list.
    """
    data = json.loads(body)
    names = data.get("models") if isinstance(data, dict) else None
    if not isinstance(names, list):
        raise ValueError("assistant models response carries no models list")
    visible = []
    for name in names:
        try:
            if isinstance(name, str) and name and can_use_gateway_endpoint(name, username):
                visible.append(name)
        except Exception as e:
            logger.error("Assistant gateway models: permission check failed: %s", type(e).__name__)
    return json.dumps({**data, "models": visible}).encode("utf-8")


async def _filtered_assistant_config_response(username: str, response: Response, auth_context: Any) -> Response:
    """The assistant settings narrowed to the caller's projects; an error if they cannot be."""
    return await _narrowed_response(username, response, auth_context, _filter_assistant_config_response, "assistant settings")


def _is_mcp_server_path(path: str) -> bool:
    """Whether ``path`` is on the MCP server registry, with or without MLflow's static prefix.

    See :mod:`mlflow_oidc_auth.middleware.mcp_server_registry`, which also holds the validator.
    """
    return is_mcp_server_path(path)


# ---------------------------------------------------------------------------
# Route → validator dispatcher
# ---------------------------------------------------------------------------


def _under(path: str, prefix: str) -> bool:
    """Whether ``path`` is ``prefix`` or below it at a ``/`` boundary (``/v1/tracesX`` is not)."""
    return path == prefix or path.startswith(prefix + "/")


def _find_fastapi_validator(
    path: str,
) -> Callable[[str, Request], Awaitable[bool]] | None:
    """Find the validator for a FastAPI-native route.

    Returns a validator function for routes that need permission checks, or ``None`` when no
    validator covers the path. ``None`` does not mean "allowed": the request then goes to the
    Flask mount (which authorizes on its own), to a plugin route (which authorizes in its
    dependencies), or is refused to non-admins by :func:`_is_unvalidated_route`.
    """
    if path.startswith("/gateway/"):
        return _get_gateway_validator(path)

    if _under(path, "/v1/traces"):
        return _get_otel_validator(path)

    if _under(path, _JOBS_PREFIX):
        return _get_job_validator(path)

    if _under(path, _ASSISTANT_PREFIX):
        return _get_assistant_validator(path)

    if _is_mcp_server_path(path):
        return get_mcp_server_validator(path)

    if is_skill_registry_path(path):
        return get_skill_registry_validator(path)

    if path == mcp_path():
        # Every tool call comes back as a request of its own and is authorized there; the credential
        # it needs for that is checked in the middleware, for administrators too.
        return _get_require_authentication_validator()

    return None


# ---------------------------------------------------------------------------
# Which application serves a request
# ---------------------------------------------------------------------------


def _dispatches_to_flask_mount(request: Request) -> bool:
    """Return True when the router will hand this request to the Flask WSGI mount.

    Walks the application's routes in order, as the router does, and reports whether the first
    full match is the mount that wraps MLflow's Flask app. That mount authorizes every request
    itself (``before_request_hook`` denies without an ``AuthContext``); anything else — a FastAPI
    route, another mount, or no match at all — is the responsibility of this middleware.

    Parameters:
        request: Incoming request; ``request.scope["app"]`` is the application being served.

    Returns:
        True only when the request will be served by the Flask mount.
    """
    router = getattr(request.scope.get("app"), "router", None)
    for route in getattr(router, "routes", ()):
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            return isinstance(route, Mount) and isinstance(route.app, AuthAwareWSGIMiddleware)
    return False


# ---------------------------------------------------------------------------
# FastAPI routes without a validator
# ---------------------------------------------------------------------------

_PLUGIN_PACKAGE = "mlflow_oidc_auth"
_AUTHORIZATION_HEADER_METHODS = (AUTH_METHOD_BASIC, AUTH_METHOD_BEARER, AUTH_METHOD_WORKLOAD)
_OTLP_MEDIA_TYPES = ("application/x-protobuf", "application/json")
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_MATCH_ANYTHING = re.compile(r"^.*$", re.DOTALL)
_STANDARD_MATCHES = (APIRoute.matches, Route.matches, Mount.matches)
_TABLE_STATE_KEY = "mlflow_oidc_auth_route_table"
_NESTED_PATH_KEY = "mlflow_oidc_auth.nested_route_path"
_FAILURE_STATE_KEY = "mlflow_oidc_auth_route_table_failed_at"
_REBUILD_BACKOFF_SECONDS = 60.0
# MLflow's FastAPI routers create_app includes, and the function naming the prefixes each is
# mounted under (None: included without one). The walk must find every route of each at its
# real path; see expected_mlflow_routes.
_MLFLOW_ROUTERS = (
    ("mlflow.server.otel_api", "otel_router", None),
    ("mlflow.server.job_api", "job_api_router", None),
    ("mlflow.server.gateway_api", "gateway_router", None),
    ("mlflow.server.assistant.api", "assistant_router", None),
    ("mlflow.server.mcp_server_api", "mcp_server_router", "get_mcp_server_api_route_prefixes"),
    ("mlflow.server.skill_registry_api", "skill_registry_router", "get_skill_registry_api_route_prefixes"),
)


class UnreadableRoute:
    """Stand-in for a route the walk cannot read; it is refused wherever it would serve.

    Parameters:
        route: The route object the walk could not read.
    """

    def __init__(self, route: Any) -> None:
        self.route = route


def _included_router(route: Any) -> tuple[Any, str] | None | UnreadableRoute:
    """The router an included-router entry wraps, and its include prefix.

    FastAPI before 0.140 copies an included router's routes onto the parent; later versions keep an
    ``_IncludedRouter`` entry with the router in ``original_router`` and the prefix in
    ``include_context``. The one place that reads that layout, so the walk, the cache and the
    dispatch cannot disagree about it.

    An include the walk cannot follow literally (a prefix with a path parameter, or a route inside
    whose path does not start with ``/``, which FastAPI joins to the prefix as one pattern) is
    unreadable too, so it is refused rather than misjudged.

    Parameters:
        route: An entry of a routes list (any route kind; only included routers are unwrapped).

    Returns:
        ``(router, prefix)`` for an included router, None for any other entry, and an
        :class:`UnreadableRoute` for an included router whose layout cannot be read.
    """
    included = getattr(route, "original_router", None)
    if included is None:
        return None
    prefix = getattr(getattr(route, "include_context", None), "prefix", None)
    routes = getattr(included, "routes", None)
    if not isinstance(prefix, str) or not isinstance(routes, list) or "{" in prefix:
        return UnreadableRoute(route)
    if prefix and any(isinstance(getattr(r, "path", None), str) and r.path and not r.path.startswith("/") for r in routes):
        return UnreadableRoute(route)
    return included, prefix


def iter_served_routes(routes: Iterable[Any], prefix: str = "") -> Iterator[tuple[Any, str]]:
    """Yield ``(route, full_path)`` for the application's routes, in the router's dispatch order.

    Descends into included routers (:func:`_included_router`). Mounts are yielded but not
    descended. A route the walk cannot read is yielded as an :class:`UnreadableRoute` at the
    current prefix, so the caller refuses it rather than skips it.

    Parameters:
        routes: A router's ``routes`` list.
        prefix: The path prefix of the router being walked.

    Yields:
        Each mount, each route with an endpoint and each unreadable route, with its full path.
    """
    for route in routes:
        if isinstance(route, Mount):
            yield route, prefix + route.path
            continue
        included = _included_router(route)
        if isinstance(included, UnreadableRoute):
            yield included, prefix
            continue
        if included is not None:
            yield from iter_served_routes(included[0].routes, prefix + included[1])
            continue
        if getattr(route, "endpoint", None) is not None and isinstance(getattr(route, "path", None), str):
            yield route, prefix + route.path
            continue
        yield UnreadableRoute(route), prefix


def _endpoint_module(route: Any) -> str:
    """The module the route's endpoint is really defined in, looking through ``partial`` and ``wraps``."""
    endpoint = getattr(route, "endpoint", None)
    for _ in range(32):
        inner = getattr(endpoint, "func", None) if isinstance(endpoint, functools.partial) else getattr(endpoint, "__wrapped__", None)
        if inner is None:
            break
        endpoint = inner
    return getattr(endpoint, "__module__", "") or ""


def is_plugin_route(route: Any) -> bool:
    """Whether the route's endpoint is this plugin's own.

    The plugin's routes authorize in their own dependencies (rule 2 in AGENTS.md: every API is
    gated with ``Depends()``), so this check leaves them alone; it exists for MLflow's routes.

    Parameters:
        route: A route yielded by :func:`iter_served_routes`.

    Returns:
        True when the endpoint is defined in the ``mlflow_oidc_auth`` package.
    """
    module = _endpoint_module(route)
    return module == _PLUGIN_PACKAGE or module.startswith(_PLUGIN_PACKAGE + ".")


def _is_websocket_route(route: Any) -> bool:
    """Whether the route serves websockets (the HTTP middleware never sees those)."""
    return isinstance(route, (WebSocketRoute, APIWebSocketRoute))


def _is_api_docs_route(app: Any, route: Any, full_path: str) -> bool:
    """FastAPI's own API docs routes, which the plugin configures (``ENABLE_API_DOCS``) and opens by policy."""
    paths = {getattr(app, name, None) for name in ("docs_url", "redoc_url", "openapi_url", "swagger_ui_oauth2_redirect_url")}
    module = _endpoint_module(route)
    return full_path in paths and (module == "fastapi" or module.startswith("fastapi."))


def _is_foreign(app: Any, route: Any, full_path: str) -> bool:
    """Whether a non-admin must be refused the route unless a validator covers the request path.

    True for an unreadable route, a mount other than MLflow's Flask mount (which authorizes on its
    own), and an HTTP route that is neither the plugin's own nor FastAPI's API docs. Websocket
    routes are refused by :class:`_WebsocketGuard`, never here.
    """
    if isinstance(route, UnreadableRoute):
        return True
    if isinstance(route, Mount):
        return not isinstance(route.app, AuthAwareWSGIMiddleware)
    return not (_is_websocket_route(route) or is_plugin_route(route) or _is_api_docs_route(app, route, full_path))


def _describe(route: Any) -> str:
    methods = getattr(route, "methods", None) if not isinstance(route, (Mount, UnreadableRoute)) else None
    return ",".join(sorted(methods)) if methods else "*"


@dataclass(frozen=True)
class _Classification:
    """One walk of the application's routes, judged once."""

    refused: tuple[tuple[Any, str], ...]
    websockets: tuple[str, ...]


def _classify(app: Any) -> _Classification:
    """Walk the application's routes and pick out the refused routes and foreign websocket routes.

    A route is refused when it is foreign (:func:`_is_foreign`) and no validator covers its path
    template. Every validator family is a literal path prefix, so a template under one covers
    every concrete path the route can serve.
    """
    refused = []
    websockets = []
    for route, full_path in iter_served_routes(app.router.routes):
        if _is_websocket_route(route):
            websockets.append(full_path)  # the plugin's own too: the guard refuses every handshake
        elif _is_foreign(app, route, full_path) and (isinstance(route, (Mount, UnreadableRoute)) or _find_fastapi_validator(full_path) is None):
            refused.append((route, full_path))
    return _Classification(refused=tuple(refused), websockets=tuple(websockets))


def unvalidated_routes(app: Any) -> list[tuple[str, frozenset[str] | None]]:
    """Routes the middleware refuses to non-admins, as the startup log names them.

    MLflow's FastAPI routers are included by ``create_app``; a route an MLflow release adds to one
    of them outside the paths its validator covers lands here until it is mapped in
    :func:`_find_fastapi_validator`.

    Parameters:
        app: The FastAPI application being served.

    Returns:
        ``(full_path, methods)`` for each such route; ``methods`` is None for a route that
        declares none (a mount, an unreadable route).
    """
    found = []
    for route, full_path in _classify(app).refused:
        methods = getattr(route, "methods", None) if not isinstance(route, (Mount, UnreadableRoute)) else None
        found.append((full_path, frozenset(methods) if methods else None))
    return found


def websocket_routes(app: Any) -> list[str]:
    """Every websocket route the application serves, the plugin's own included.

    :class:`_WebsocketGuard` refuses every handshake, so each of these would be refused; neither
    MLflow nor the plugin serves one today, and the coverage test fails if one appears, so the
    refusal is noticed rather than silent.

    Parameters:
        app: The FastAPI application being served.

    Returns:
        The full path of each such route.
    """
    return list(_classify(app).websockets)


@dataclass(frozen=True)
class _RouteTable:
    """Compiled patterns of the refused routes, for a cheap pre-check, and a snapshot of the routes.

    The snapshot keeps the route objects alive, so comparing ids cannot mistake a new route for a
    freed one, and compares by identity (Starlette's ``Route`` defines ``__eq__``). The table lives
    on the application's ``state`` and is collected with it.
    """

    route_lists: tuple[tuple[Any, list, tuple[Any, ...], tuple[int, ...]], ...]
    refused: tuple[re.Pattern[str], ...]
    refusals_logged: set[str] = field(default_factory=set)


def _route_lists(owner: Any) -> Iterator[tuple[Any, list]]:
    """``(owner, routes)`` for every routes list the router dispatches through."""
    routes = owner.routes
    yield owner, routes
    for route in routes:
        included = _included_router(route)
        if included is not None and not isinstance(included, UnreadableRoute):
            yield from _route_lists(included[0])


def _is_current(table: _RouteTable, app: Any) -> bool:
    """Whether every routes list the table was built from is in place, holding the same route objects.

    ``tuple(map(id, routes))`` runs in C: a few microseconds for the plugin's few hundred routes.
    """
    if not table.route_lists or table.route_lists[0][0] is not app.router:
        return False
    return all(owner.routes is routes and tuple(map(id, routes)) == ids for owner, routes, _, ids in table.route_lists)


def _app_state(app: Any) -> Any:
    return getattr(app, "state", None)


def _uses_standard_matching(route: Any) -> bool:
    """Whether the route matches like Starlette's own classes, so a compiled pattern predicts it."""
    return getattr(type(route), "matches", None) in _STANDARD_MATCHES


def _route_table(app: Any) -> _RouteTable:
    """Compile and cache the refused routes' patterns, logging the routes refused.

    Rebuilt when any routes list is replaced or holds different route objects. A refused route that
    matches in its own way, or cannot be read, gets a pattern matching every path, so every request
    is then resolved precisely.

    Parameters:
        app: The FastAPI application being served.

    Returns:
        The cached table.
    """
    state = _app_state(app)
    table = getattr(state, _TABLE_STATE_KEY, None) if state is not None else None
    if table is not None and _is_current(table, app):
        return table
    route_lists = tuple((owner, routes, tuple(routes), tuple(map(id, routes))) for owner, routes in _route_lists(app.router))
    classification = _classify(app)
    patterns = []
    for route, full_path in classification.refused:
        if isinstance(route, UnreadableRoute):
            logger.error("Route walk: cannot read a route of kind %s; refusing everything it might serve", type(route.route).__name__)
            patterns.append(_MATCH_ANYTHING)
        elif not _uses_standard_matching(route):
            patterns.append(_MATCH_ANYTHING)
        else:
            try:
                template = full_path.rstrip("/") + "/{path:path}" if isinstance(route, Mount) else full_path
                patterns.append(compile_path(template)[0])
            except Exception:
                patterns.append(_MATCH_ANYTHING)  # cannot predict it: resolve every request precisely
    if classification.refused:
        logger.warning(
            "FastAPI routes without a validator are refused to non-admins: %s",
            ", ".join(f"{_describe(route)} {full_path}" for route, full_path in classification.refused),
        )
    if classification.websockets:
        logger.warning("Websocket routes are refused (no layer authenticates websockets): %s", ", ".join(classification.websockets))
    table = _RouteTable(route_lists=route_lists, refused=tuple(patterns))
    if state is not None:
        setattr(state, _TABLE_STATE_KEY, table)
        setattr(state, _FAILURE_STATE_KEY, None)
    return table


def expected_mlflow_routes() -> set[tuple[Any, str]]:
    """``(endpoint, full_path)`` for every route of MLflow's FastAPI routers that ``create_app`` includes.

    A router this MLflow does not ship (or that fails to import) is skipped, as ``create_app``
    skips it; nothing is raised.

    Returns:
        The routes the walk must find, each at the path it is served under.
    """
    expected = set()
    for module_name, router_name, prefixes_name in _MLFLOW_ROUTERS:
        try:
            module = importlib.import_module(module_name)
            router = getattr(module, router_name)
            prefixes = getattr(module, prefixes_name)() if prefixes_name else ("",)
        except Exception:
            continue
        for prefix in prefixes:
            expected |= {(route.endpoint, prefix + route.path) for route in router.routes if getattr(route, "endpoint", None) is not None}
    return expected


def missed_mlflow_routes(app: Any) -> set[tuple[Any, str]]:
    """The routes of MLflow's routers that the walk does not find at their real path.

    Parameters:
        app: The FastAPI application being served.

    Returns:
        ``(endpoint, full_path)`` for each missed route; empty when the walk reads the layout.
    """
    found = {(route.endpoint, path) for route, path in iter_served_routes(app.router.routes) if getattr(route, "endpoint", None) is not None}
    return expected_mlflow_routes() - found


def prime_unvalidated_routes(app: FastAPI) -> None:
    """Build the route table at startup, so refused routes are logged before the first request.

    Never stops the server: an error is logged, and requests then follow
    :func:`_is_unvalidated_route`'s degraded rule until the table builds. Also warns when the walk
    misses routes of MLflow's own FastAPI routers (a FastAPI layout it misreads).

    Parameters:
        app: The fully built application (all routers included, Flask mounted).
    """
    try:
        _route_table(app)
    except Exception as e:
        logger.error("Could not build the FastAPI route table (%s); see _is_unvalidated_route for how requests are judged meanwhile", type(e).__name__)
        return
    try:
        missed = missed_mlflow_routes(app)
    except Exception as e:
        logger.warning("Could not check the route walk against MLflow's routers (%s)", type(e).__name__)
        return
    if missed:
        logger.warning(
            "Route walk missed %d route(s) of MLflow's FastAPI routers (e.g. %s); check iter_served_routes against the installed FastAPI",
            len(missed),
            sorted(path for _, path in missed)[0],
        )


def _dispatched_route(routes: Iterable[Any], scope: Any, prefix: str = "") -> tuple[Any, str] | None:
    """The route the router will serve this scope from, using each route's own ``matches()``.

    Starlette serves the first route that matches fully (path and method); one that matches only
    the path answers 405 without running a handler, so it is not "served". An included router is
    descended only when the routed path continues its prefix at a ``/`` boundary (FastAPI matches
    ``prefix + route.path``), with a child scope whose path is the rest and whose ``root_path`` is
    empty, so the routes inside judge the rest themselves (custom ``matches()`` included) whatever
    forwarded prefix the request carries.

    Parameters:
        routes: The routes list to search, in dispatch order.
        scope: The ASGI scope of the request.
        prefix: The include prefix of ``routes``.

    Returns:
        ``(route, full_path)`` for the serving route (an :class:`UnreadableRoute` for one that
        cannot be matched), or None when nothing serves the scope.
    """
    for route in routes:
        included = _included_router(route)
        if isinstance(included, UnreadableRoute):
            return included, prefix
        if included is not None:
            router, include_prefix = included
            # Inside an included router, the raw rest of the path ("" stays ""), as FastAPI matches it.
            current = scope[_NESTED_PATH_KEY] if _NESTED_PATH_KEY in scope else routed_path(scope)
            if not current.startswith(include_prefix):
                continue
            rest = current[len(include_prefix) :]
            if include_prefix and rest and not rest.startswith("/"):
                continue
            served = _dispatched_route(router.routes, {**scope, "path": rest, "root_path": "", _NESTED_PATH_KEY: rest}, prefix + include_prefix)
            if served is not None:
                return served
            continue
        matches = getattr(route, "matches", None)
        if matches is None:
            return UnreadableRoute(route), prefix
        match, _ = matches(scope)
        if match is Match.FULL:
            path = getattr(route, "path", "")
            return route, prefix + (path if isinstance(path, str) else "")
    return None


def _degraded(request: Request, path: str) -> bool:
    """The answer when the route table cannot be built or a route cannot be read.

    The serving route is resolved without the table: the plugin's own routes, MLflow's Flask mount
    (whose hooks authorize) and FastAPI's API docs pass, any other route is refused, and a request
    nothing serves passes (it gets a 404). Only when the serving route itself cannot be resolved
    does an unprotected path (:func:`is_unprotected_route`, a prefix match) keep the behaviour it
    had before this check existed, so login and health probes stay answerable; that is an
    availability trade-off for a broken layout, not a policy.

    Parameters:
        request: The incoming request.
        path: The routed path.

    Returns:
        True when the request must be refused.
    """
    app = request.scope.get("app")
    served: tuple[Any, str] | None = (UnreadableRoute(None), "")
    if app is not None and getattr(app, "router", None) is not None:
        try:
            served = _dispatched_route(app.router.routes, request.scope)
        except Exception:
            served = (UnreadableRoute(None), "")
    if served is None:
        return False
    route, full_path = served
    if isinstance(route, UnreadableRoute):
        return not is_unprotected_route(path)
    return _is_foreign(app, route, full_path)


def _is_unvalidated_route(request: Request, path: str) -> bool:
    """Whether the router will serve this request from a route that must be refused to non-admins.

    Called only for a request no validator covers. A pre-check against the refused routes'
    patterns keeps the usual request (no refused route at all) at a cache check; only a request
    that might hit one is dispatched precisely with :func:`_dispatched_route`. When the routes
    cannot be read the request is judged by :func:`_degraded`; a failed build is retried at most
    once a minute and logged once per failure.

    Parameters:
        request: The incoming request.
        path: The routed path (:func:`routed_path`).

    Returns:
        True when the request must be refused.
    """
    app = request.scope.get("app")
    state = _app_state(app)
    if app is None or getattr(app, "router", None) is None:
        return _degraded(request, path)
    failed_at = getattr(state, _FAILURE_STATE_KEY, None) if state is not None else None
    if failed_at is not None and time.monotonic() - failed_at < _REBUILD_BACKOFF_SECONDS:
        return _degraded(request, path)
    try:
        table = _route_table(app)
    except Exception as e:
        # The whole table failed: back off rebuilding, log once per backoff window.
        logger.error("Could not build the FastAPI route table (%s); refusing requests outside unprotected paths until it builds", type(e).__name__)
        if state is not None:
            setattr(state, _FAILURE_STATE_KEY, time.monotonic())
        return _degraded(request, path)
    if not table.refused or not any(regex.match(path) for regex in table.refused):
        return False
    try:
        served = _dispatched_route(app.router.routes, request.scope)
    except Exception as e:
        # Only this request could not be resolved (a crafted path, say): refuse it alone.
        logger.warning("Could not resolve the route for a request (%s); refusing it", type(e).__name__)
        return True
    if served is None:
        return False
    route, full_path = served
    if isinstance(route, UnreadableRoute):
        return _degraded(request, path)
    # Decided on the request's own path: this is only reached when no validator covers it.
    if not _is_foreign(app, route, full_path):
        return False
    if full_path not in table.refusals_logged:
        table.refusals_logged.add(full_path)
        logger.warning("Refusing non-admin requests to %s %s: no validator covers this FastAPI route", _describe(route), full_path)
    return True


class _WebsocketGuard:
    """Refuses every websocket handshake.

    Every other layer of the stack (session, authentication, permission) is an HTTP middleware that
    passes websocket scopes through untouched, so nothing would authenticate one. Neither MLflow
    nor the plugin serves websockets today; this keeps a future one from being served unchecked.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": "websockets are not authorized by mlflow-oidc-auth"})
            return
        await self.app(scope, receive, send)


def _permission_denied() -> JSONResponse:
    """The 403 for a refused request, in MLflow's error shape so its client reports a 403."""
    return JSONResponse(status_code=403, content=mlflow_error_body(PERMISSION_DENIED, "Permission denied"))


def _authentication_required() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={**mlflow_error_body(UNAUTHENTICATED, "Authentication required"), "detail": "Authentication required"},
        headers={"WWW-Authenticate": 'Basic realm="mlflow"'},
    )


# ---------------------------------------------------------------------------
# Middleware registration
# ---------------------------------------------------------------------------


def add_fastapi_permission_middleware(app: FastAPI) -> None:
    """Add OIDC-aware permission middleware for FastAPI-native routes.

    This middleware runs AFTER ``AuthMiddleware`` (which has already set
    ``request.state.username`` / ``request.state.is_admin`` and the ASGI
    scope ``mlflow_oidc_auth`` dict). Routes with a validator (gateway, otel, assistant, job API,
    MCP and skill registries) are judged by it. A request the router would serve from any other
    route that is not the plugin's own, or from a mount other than MLflow's Flask app, is refused
    to non-admins (401 when anonymous). Everything else falls through: to the Flask WSGI mount,
    where the Flask hooks authorize, or to the plugin's routes, which authorize in their
    dependencies. Also registers :class:`_WebsocketGuard` innermost.

    Parameters:
        app: The application to install the middleware on.
    """

    # Innermost of all: websocket scopes pass through every HTTP middleware untouched.
    app.add_middleware(_WebsocketGuard)

    @app.middleware("http")
    async def fastapi_permission_middleware(request: Request, call_next):
        # Match validators on the path the router dispatches, never the raw request path.
        path = routed_path(request.scope)
        username = getattr(request.state, "username", None)

        # No FastAPI route has a control character in its path, this plugin's own included, so
        # nobody is served one. MLflow's Flask app decides about its paths itself.
        if _CONTROL_CHARACTER.search(path) and not _dispatches_to_flask_mount(request):
            return _permission_denied() if username else _authentication_required()

        # Find validator for this route — returns None for Flask-handled routes
        validator = _find_fastapi_validator(path)
        if validator is None:
            # Fail closed: AuthMiddleware only lets a request through without a user on an
            # unprotected route. Anything else served outside the Flask mount (which authorizes
            # on its own) must still carry an authenticated user, whether or not a validator
            # has been written for it yet.
            if not username and not is_unprotected_route(path) and not _dispatches_to_flask_mount(request):
                return _authentication_required()
            # Deny by default: a FastAPI route that is not the plugin's own (those authorize in
            # their dependencies) and has no validator would reach its handler unchecked — even on
            # an unprotected path, where an anonymous request gets this far.
            if not getattr(request.state, "is_admin", False) and _is_unvalidated_route(request, path):
                return _permission_denied() if username else _authentication_required()
            # Routes without a validator authorize in their own dependencies (this plugin's
            # permission API, among others). Bridge the caller's AuthContext for them as for the
            # validators, so a resource without a grant of its own falls back to the caller's
            # permission on the request's workspace rather than the global default. Flask reads
            # the same context from its environ, so bridging it for the mount changes nothing.
            auth_context = request.scope.get(AUTH_CONTEXT_KEY)
            auth_context_token = set_auth_context(auth_context) if isinstance(auth_context, AuthContext) else None
            try:
                return await call_next(request)
            finally:
                if auth_context_token is not None:
                    clear_auth_context(auth_context_token)

        # Check authentication context (already set by AuthMiddleware)
        if not username:
            return _authentication_required()

        # MLflow passes a tool call's Authorization on, not its cookie: a browser session could list
        # the tools but not use one. Refused here, before the administrators' shortcut below.
        if path == mcp_path() and serves_mcp(request.app) and getattr(request.state, "auth_method", None) not in _AUTHORIZATION_HEADER_METHODS:
            return _authentication_required()

        # Admins have full access — but their credentials must not reach a provider either.
        is_admin = getattr(request.state, "is_admin", False)
        if is_admin:
            if path.startswith(_GATEWAY_PREFIX):
                _strip_client_credentials(request, path)
            if is_skill_registry_path(path):
                # So MLflow reports which skills an admin's registration created (their leftover grants go).
                try:
                    refusal = await prepare_admin_skill_request(path, request, request.scope.get(AUTH_CONTEXT_KEY))
                except Exception as e:
                    logger.error("Skill registry: could not prepare an admin registration: %s", type(e).__name__)
                    return JSONResponse(status_code=500, content=fail_closed_body("Failed to authorize the request"))
                if refusal is not None:
                    return refusal
            response = await call_next(request)
            if _is_mcp_server_path(path):
                # Admins are never filtered or granted anything, but a server they delete takes its grants with it.
                return await finalize_mcp_response(path, username, request, response, request.scope.get(AUTH_CONTEXT_KEY), is_admin=True)
            if is_skill_registry_path(path):
                return await finalize_skill_response(path, username, request, response, request.scope.get(AUTH_CONTEXT_KEY), is_admin=True)
            return response

        # Bridge AuthContext into ContextVar so downstream permission code
        # (e.g. _apply_workspace_fallback) can resolve the workspace even
        # though these routes never enter Flask
        auth_context = request.scope.get(AUTH_CONTEXT_KEY)
        auth_context_token = set_auth_context(auth_context) if isinstance(auth_context, AuthContext) else None

        # Run the validator
        try:
            if not await validator(username, request):
                return _permission_denied()
        except Exception as e:
            logger.error("FastAPI permission middleware error: %s", type(e).__name__)
            return _permission_denied()
        finally:
            if auth_context_token is not None:
                clear_auth_context(auth_context_token)

        if path.startswith(_GATEWAY_PREFIX):
            _strip_client_credentials(request, path)
        response = await call_next(request)
        if _is_job_search(path, request):
            return await _filtered_job_search_response(username, response)
        if _is_gateway_models_list(path, request):
            return await _filtered_gateway_models_response(username, response, auth_context)
        if _is_assistant_gateway_models(path, request):
            return await _narrowed_response(username, response, auth_context, _filter_assistant_gateway_models_response, "assistant gateway models")
        if _is_assistant_config(path, request):
            return await _filtered_assistant_config_response(username, response, auth_context)
        if _is_mcp_server_path(path):
            return await finalize_mcp_response(path, username, request, response, auth_context)
        if is_skill_registry_path(path):
            return await finalize_skill_response(path, username, request, response, auth_context)
        return response
