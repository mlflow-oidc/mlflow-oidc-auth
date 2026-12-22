"""
FastAPI dependency functions for the MLflow OIDC Auth Plugin.

This module provides dependency functions that can be used with FastAPI's
dependency injection system for common authorization and validation tasks.
"""

from typing import Annotated, Optional

from fastapi import Depends, Request, HTTPException, Path, Query

from mlflow_oidc_auth.auth_pools import raise_503_if_not_judged

from mlflow_oidc_auth.utils import (
    can_manage_experiment,
    can_manage_scorer,
    get_is_admin,
    get_username,
)
from mlflow_oidc_auth.repository.user import normalize_username
from mlflow_oidc_auth.utils.prompt_kind import effective_registry_permission
from mlflow_oidc_auth.entities.auth_context import AUTH_METHOD_BEARER, AUTH_METHOD_SESSION
from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached


async def check_admin_permission(
    request: Request,
) -> str:
    """
    Verify that the current user has administrator privileges.

    This dependency checks if the authenticated user has admin permissions
    and raises an HTTPException if they don't.

    Parameters:
    -----------
    request : Request
        The FastAPI request object containing session information.

    Returns:
    --------
    str
        The username of the authenticated admin user.

    Raises:
    -------
    HTTPException
        If the user is not authenticated or doesn't have admin permissions.
    """
    try:
        username = await get_username(request=request)
        is_admin = await get_is_admin(request=request)
    except Exception as e:
        raise_503_if_not_judged(e)  # not judged stays a 503, never a 403
        # Keep behavior simple for callers: admin-only endpoints always respond
        # with 403 when the user cannot be identified or checked.
        raise HTTPException(
            status_code=403,
            detail="Administrator privileges required for this operation",
        )

    if not is_admin:
        raise HTTPException(
            status_code=403,
            detail="Administrator privileges required for this operation",
        )

    return username


async def check_may_ask_about_user(
    username: Annotated[
        Optional[str],
        Query(
            min_length=1,
            max_length=1000,
            pattern=r"^[^\x00-\x1f\x7f-\x9f]+$",
            description="The user to ask about; the caller when omitted. Administrators only.",
        ),
    ] = None,
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> str:
    """
    Verify that the caller may ask about the user the ``username`` query parameter names.

    Everyone may ask about themself, in any capitalization; only administrators about someone else.

    Returns:
    --------
    str
        The user asked about: the caller, or the name an administrator gave, which may not exist.

    Raises:
    -------
    HTTPException
        403 for anyone else, whether or not the named user exists.
    """
    if username is None or normalize_username(username) == normalize_username(current_username):
        return current_username
    if not is_admin:
        raise HTTPException(status_code=403, detail="Only administrators may ask about another user")
    return username


async def require_interactive_login(request: Request) -> None:
    """Refuse a request that authenticated with one of our access tokens (issue #189).

    Issuing an access token needs a sign-in through the identity provider — a browser session or
    an IdP bearer token. Otherwise a leaked access token could mint replacements for itself that
    outlive its own deletion. A token from a non-interactive provider — a Kubernetes service
    account, a CI workload-identity issuer — is refused for the same reason: a short-lived
    workload credential must not mint a year-long one. Deny by default: a request whose
    method is unknown is refused too.

    Raises:
        HTTPException: 403 unless the request was authenticated by a session or an IdP token.
    """
    if getattr(request.state, "auth_method", None) not in (AUTH_METHOD_SESSION, AUTH_METHOD_BEARER):
        raise HTTPException(
            status_code=403,
            detail="Access tokens can only be issued from an interactive sign-in (a signed-in session or an IdP user token)",
        )


async def check_experiment_manage_permission(
    experiment_id: str = Path(..., description="The experiment ID"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """
    Check if the current user can manage the specified experiment.

    This dependency checks if the authenticated user is an admin or has
    manage permissions for the specified experiment.

    Parameters:
    -----------
    experiment_id : str
        The ID of the experiment to check permissions for.
    request : Request
        The FastAPI request object.

    Returns:
    --------
    str
        The username of the authenticated user.

    Raises:
    -------
    HTTPException
        If the user doesn't have management permission for the experiment.
    """
    if not is_admin and not can_manage_experiment(experiment_id, current_username):
        raise HTTPException(
            status_code=403,
            detail=f"Insufficient permissions to manage experiment {experiment_id}",
        )

    return None


def _can_manage_registry_target(name: str, username: str) -> bool:
    """MANAGE on a registered model or prompt, judged by the target's real kind (#479).

    The registered-model and prompt grant routes write the same exact-name grant table, so a gate
    that judged by the route's kind could be used to grant on a target of the other kind.

    Parameters:
        name: The registered model or prompt.
        username: The caller.

    Returns:
        True when the caller holds MANAGE on it.
    """
    return effective_registry_permission(name, username).permission.can_manage


def _require_registry_manage(name: str, username: str, is_admin: bool, detail: str) -> None:
    """The decision every registered-model and prompt grant gate makes: an admin, or MANAGE.

    The gates below differ only in their path parameter and 403 text; this keeps the decision
    itself in one place.

    Parameters:
        name: The registered model or prompt, from the route path.
        username: The caller.
        is_admin: Whether the caller is an admin.
        detail: The 403 message.

    Raises:
        HTTPException: 403 if the caller is not an admin and cannot manage ``name``.
    """
    if not is_admin and not _can_manage_registry_target(name, username):
        raise HTTPException(status_code=403, detail=detail)


async def check_registered_model_manage_permission(
    name: str = Path(..., description="Registered model or prompt name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Gate of the user registered-model grant routes: an admin, or MANAGE on the target.

    Judged by the target's real kind, like every registered-model and prompt grant gate (#479).

    Parameters:
        name: The registered model or prompt, from the route path.
        current_username: The caller.
        is_admin: Whether the caller is an admin.

    Raises:
        HTTPException: 403 if the caller is not an admin and cannot manage the target.
    """
    _require_registry_manage(name, current_username, is_admin, f"Insufficient permissions to manage {name}")


async def check_prompt_manage_permission(
    prompt_name: str = Path(..., description="Prompt name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Gate of the prompt permission routes: an admin, or MANAGE on the prompt.

    Judged by the target's real kind, like every registered-model and prompt grant gate (#479).

    Parameters:
        prompt_name: The prompt, from the route path.
        current_username: The caller.
        is_admin: Whether the caller is an admin.

    Raises:
        HTTPException: 403 if the caller is not an admin and cannot manage the prompt.
    """
    _require_registry_manage(prompt_name, current_username, is_admin, f"Insufficient permissions to manage {prompt_name}")


async def check_user_prompt_manage_permission(
    # Same text as check_registered_model_manage_permission, which gated these routes before: the
    # last declaration of a path parameter is the one FastAPI documents.
    name: str = Path(..., description="Registered model or prompt name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Gate of the user prompt grant routes: an admin, or MANAGE on the prompt.

    Judged by the target's real kind, like every registered-model and prompt grant gate (#479).

    Parameters:
        name: The prompt, from the route path.
        current_username: The caller.
        is_admin: Whether the caller is an admin.

    Raises:
        HTTPException: 403 if the caller is not an admin and cannot manage the prompt.
    """
    _require_registry_manage(name, current_username, is_admin, f"Insufficient permissions to manage {name}")


async def check_group_registered_model_manage_permission(
    name: str = Path(..., description="Registered model name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Gate of the group registered-model grant routes: an admin, or MANAGE on the model.

    Judged by the target's real kind, like every registered-model and prompt grant gate (#479).

    Parameters:
        name: The registered model, from the route path.
        current_username: The caller.
        is_admin: Whether the caller is an admin.

    Raises:
        HTTPException: 403 if the caller is not an admin and cannot manage the model.
    """
    _require_registry_manage(name, current_username, is_admin, f"Insufficient permissions to manage registered model {name}")


async def check_group_prompt_manage_permission(
    prompt_name: str = Path(..., description="Prompt name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Gate of the group prompt grant routes: an admin, or MANAGE on the prompt.

    Judged by the target's real kind, like every registered-model and prompt grant gate (#479).

    Parameters:
        prompt_name: The prompt, from the route path.
        current_username: The caller.
        is_admin: Whether the caller is an admin.

    Raises:
        HTTPException: 403 if the caller is not an admin and cannot manage the prompt.
    """
    _require_registry_manage(prompt_name, current_username, is_admin, f"Insufficient permissions to manage prompt {prompt_name}")


async def check_gateway_endpoint_manage_permission(
    name: str = Path(..., description="Gateway endpoint name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Check if the current user can manage the specified gateway endpoint.

    This mirrors gateway checks but targets endpoint-scoped permissions.
    """
    from mlflow_oidc_auth.utils.permissions import can_manage_gateway_endpoint

    if not is_admin and not can_manage_gateway_endpoint(name, current_username):
        raise HTTPException(
            status_code=403,
            detail=f"Insufficient permissions to manage endpoint {name}",
        )

    return None


async def check_gateway_secret_manage_permission(
    name: str = Path(..., description="Gateway secret name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Check if the current user can manage the specified gateway secret.

    This mirrors gateway checks but targets secret-scoped permissions.
    """
    from mlflow_oidc_auth.utils.permissions import can_manage_gateway_secret

    if not is_admin and not can_manage_gateway_secret(name, current_username):
        raise HTTPException(status_code=403, detail=f"Insufficient permissions to manage secret {name}")

    return None


async def check_gateway_model_definition_manage_permission(
    name: str = Path(..., description="Gateway model definition name"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Check if the current user can manage the specified gateway model definition.

    This mirrors gateway checks but targets model definition-scoped permissions.
    """
    from mlflow_oidc_auth.utils.permissions import can_manage_gateway_model_definition

    if not is_admin and not can_manage_gateway_model_definition(name, current_username):
        raise HTTPException(
            status_code=403,
            detail=f"Insufficient permissions to manage model definition {name}",
        )

    return None


async def check_mcp_server_manage_permission(
    name: str = Path(..., description="MCP server name (<namespace>/<slug>)"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> str:
    """Check that the current user may manage the grants on an MCP server of the request's workspace.

    Admins, and users whose permission on the server resolves to MANAGE (a grant of their own or a
    group's, else their permission on the request's workspace), may proceed.

    Returns:
        The current username.

    Raises:
        HTTPException: 403 when the user cannot manage the server.
    """
    from mlflow_oidc_auth.utils.permissions import can_manage_mcp_server

    if not is_admin and not can_manage_mcp_server(name, current_username):
        raise HTTPException(status_code=403, detail=f"Insufficient permissions to manage MCP server {name}")

    return current_username


async def check_skill_manage_permission(
    name: str = Path(..., description="Skill key: <name> or @<organization>/<name>"),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> str:
    """Check that the current user may manage the grants on a skill of the request's workspace.

    Admins, and users whose permission on the skill resolves to MANAGE (a grant of their own or a
    group's, else their permission on the request's workspace), may proceed. The key is validated
    first, for admins too: a grant under a key no skill can have would never be reached again.

    Returns:
        The current username.

    Raises:
        HTTPException: 400 for a key that names no possible skill; 403 when the user cannot
            manage the skill.
    """
    from mlflow_oidc_auth.utils.permissions import can_manage_skill
    from mlflow_oidc_auth.utils.skill_key import parse_skill_key

    try:
        parse_skill_key(name)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid skill name")
    if not is_admin and not can_manage_skill(name, current_username):
        raise HTTPException(status_code=403, detail=f"Insufficient permissions to manage skill {name}")

    return current_username


async def check_scorer_manage_permission(
    request: Request,
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> None:
    """Check if the current user can manage the scorer from the incoming request.

    This dependency supports MLflow v3 scorer permission routes:
    - GET: parameters in query string
    - POST/PATCH/DELETE: parameters in JSON body (with query fallback)
    """

    experiment_id = request.query_params.get("experiment_id") or request.path_params.get("experiment_id")
    scorer_name = request.query_params.get("scorer_name") or request.path_params.get("scorer_name")

    if request.method in {"POST", "PATCH", "DELETE"}:
        try:
            body = await request.json()
        except Exception:
            body = None

        if isinstance(body, dict):
            experiment_id = experiment_id or body.get("experiment_id")
            scorer_name = scorer_name or body.get("scorer_name")

    if not experiment_id or not scorer_name:
        raise HTTPException(
            status_code=400,
            detail="Missing required parameters: experiment_id and scorer_name",
        )

    if not is_admin and not can_manage_scorer(str(experiment_id), str(scorer_name), str(current_username)):
        raise HTTPException(
            status_code=403,
            detail=f"Insufficient permissions to manage scorer {scorer_name}",
        )

    return None


async def check_workspace_manage_permission(
    workspace: str = Path(..., description="The workspace name"),
    request: Request = None,
) -> str:
    """Verify global admin OR workspace MANAGE permission (per D-03).

    Used on create/update/delete workspace permission endpoints.

    Returns:
        The username of the authenticated user.
    """
    try:
        username = await get_username(request=request)
        is_admin = await get_is_admin(request=request)
    except Exception as e:
        raise_503_if_not_judged(e)  # not judged stays a 503, never a 403
        raise HTTPException(status_code=403, detail="Authentication required")

    if is_admin:
        return username

    from mlflow_oidc_auth.config import config

    if not config.MLFLOW_ENABLE_WORKSPACES:
        raise HTTPException(status_code=403, detail="Workspaces are not enabled")

    perm = get_workspace_permission_cached(username, workspace)
    if perm is None or not perm.can_manage:
        raise HTTPException(
            status_code=403,
            detail=f"MANAGE permission required on workspace '{workspace}'",
        )

    return username


async def check_workspace_read_permission(
    workspace: str = Path(..., description="The workspace name"),
    request: Request = None,
) -> str:
    """Verify global admin OR at least workspace READ permission.

    Used on list workspace permission endpoints.

    Returns:
        The username of the authenticated user.
    """
    try:
        username = await get_username(request=request)
        is_admin = await get_is_admin(request=request)
    except Exception as e:
        raise_503_if_not_judged(e)  # not judged stays a 503, never a 403
        raise HTTPException(status_code=403, detail="Authentication required")

    if is_admin:
        return username

    from mlflow_oidc_auth.config import config

    if not config.MLFLOW_ENABLE_WORKSPACES:
        raise HTTPException(status_code=403, detail="Workspaces are not enabled")

    perm = get_workspace_permission_cached(username, workspace)
    if perm is None or not perm.can_read:
        raise HTTPException(
            status_code=403,
            detail=f"READ permission required on workspace '{workspace}'",
        )

    return username


async def check_workspace_member_list_permission(
    workspace: str = Path(..., description="The workspace name"),
    request: Request = None,
) -> str:
    """Verify the caller may list a workspace's members.

    READ on the workspace is enough by default. With ``RESTRICT_USER_AND_GROUP_LISTING`` on, the
    member lists name users and groups the caller could otherwise not see, so they need MANAGE,
    the same level the "who has access" lists of every other resource need.

    Parameters:
        workspace: The workspace name.
        request: The incoming request.

    Returns:
        The username of the authenticated user.

    Raises:
        HTTPException: 403 when the caller lacks the required permission.
    """
    from mlflow_oidc_auth.config import config

    if config.RESTRICT_USER_AND_GROUP_LISTING:
        return await check_workspace_manage_permission(workspace=workspace, request=request)
    return await check_workspace_read_permission(workspace=workspace, request=request)


# ---------------------------------------------------------------------------------------------
# SCIM (#321)
# ---------------------------------------------------------------------------------------------


class ScimRateLimiter:
    """Token bucket per SCIM token, in process.

    **Multi-replica caveat:** each replica keeps its own buckets, so with N replicas behind a load
    balancer a token may make up to N times the configured rate. That is acceptable for its
    purpose — stopping a runaway directory sync from saturating one process — and is not a
    security boundary. A shared limit belongs at the ingress.
    """

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self._buckets: dict = {}

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def allow(self, key, per_minute: int) -> bool:
        """Take one request from ``key``'s bucket. ``per_minute <= 0`` disables the limit."""
        import time

        if per_minute <= 0:
            return True
        now = time.monotonic()
        rate = per_minute / 60.0
        with self._lock:
            tokens, last = self._buckets.get(key, (float(per_minute), now))
            tokens = min(float(per_minute), tokens + (now - last) * rate)
            if tokens < 1.0:
                self._buckets[key] = (tokens, now)
                return False
            self._buckets[key] = (tokens - 1.0, now)
            return True


scim_rate_limiter = ScimRateLimiter()

#: Failed authentications, keyed by client address. Same multi-replica caveat as above. The
#: address is the direct connection's, or — when that connection is a proxy listed in
#: ``TRUSTED_PROXIES`` — the client address ``ProxyHeadersMiddleware`` took from
#: ``X-Forwarded-For``. It bounds noise and CPU, it is not a lockout.
scim_auth_failure_limiter = ScimRateLimiter()


class _AuthFailureAudit:
    """At most one ``scim.auth_failed`` audit event per client per minute.

    The event carries how many failures the client had in the window that just closed, so the
    count is not lost — only the repetition is.
    """

    WINDOW_SECONDS = 60.0

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self._windows: dict = {}

    def reset(self) -> None:
        with self._lock:
            self._windows.clear()

    def record(self, client: str, method: str, path: str) -> bool:
        """Count one failure. Returns True when this one was written out, False when absorbed.

        The SCIM activity log (#325) follows the same cadence: it records an ``auth_failed`` row
        only when this returns True, so an anonymous client cannot flood that table either.
        """
        import time

        from mlflow_oidc_auth.audit import emit_audit_event

        now = time.monotonic()
        with self._lock:
            if len(self._windows) > 10_000:
                # Bounded: an attacker rotating addresses costs at most a duplicate line each.
                self._windows.clear()
            started, count = self._windows.get(client, (None, 0))
            if started is not None and now - started < self.WINDOW_SECONDS:
                self._windows[client] = (started, count + 1)
                return False
            self._windows[client] = (now, 1)
        emit_audit_event(
            "scim.auth_failed",
            actor="anonymous",
            resource_type="scim",
            resource_id=path,
            detail={"client": client, "method": method, "path": path, "failures_in_previous_window": count},
            status="denied",
        )
        return True


scim_auth_failure_audit = _AuthFailureAudit()


async def require_scim_token(request: Request):
    """Authenticate a SCIM request by its dedicated bearer token, and nothing else.

    ``/scim/v2`` is carved out of :class:`~mlflow_oidc_auth.middleware.AuthMiddleware`, so this is
    the *only* authentication those routes see: a browser session, a basic-auth user token or an
    OIDC bearer token does not authenticate here, whoever it belongs to — admins included. A SCIM
    token in turn authenticates nowhere else: it names no user, so the middleware rejects it.

    Returns:
        ScimTokenRecord: The authenticated token, also placed on ``request.state.scim_token``.

    Raises:
        HTTPException: 401 with ``WWW-Authenticate: Bearer`` when the token is missing, unknown,
            revoked or expired; 429 when the token has exhausted its rate budget; 503 with ``Retry-After`` when the
            store could not be read (not counted as a failed authentication).
    """
    import asyncio

    from mlflow_oidc_auth.config import config
    from mlflow_oidc_auth.store import store

    header = request.headers.get("authorization", "")
    scheme, _, presented = header.partition(" ")
    record = None
    if scheme.lower() == "bearer" and presented.strip():
        try:
            # Hash verification and a database round trip: off the event loop.
            record = await asyncio.get_running_loop().run_in_executor(None, store.authenticate_scim_token, presented.strip())
        except Exception as e:
            # A store that cannot answer is not a verdict on the token: a retryable 503, and not counted as a failed
            # authentication. Raised before the limiter below.
            raise_503_if_not_judged(e)
            # Fail closed. Nothing about the failure is returned to the caller.
            record = None
    if record is None:
        from mlflow_oidc_auth.middleware.proxy_headers_middleware import client_address

        client = client_address(request.scope) or "unknown"
        request.state.scim_auth_failure_recorded = scim_auth_failure_audit.record(client, request.method, request.url.path)
        if not scim_auth_failure_limiter.allow(("auth-failed", client), int(getattr(config, "SCIM_AUTH_FAILURE_LIMIT_PER_MINUTE", 60) or 0)):
            raise HTTPException(status_code=429, detail="Too many failed SCIM authentications", headers={"Retry-After": "60"})
        raise HTTPException(status_code=401, detail="A valid SCIM bearer token is required", headers={"WWW-Authenticate": 'Bearer realm="scim"'})

    request.state.scim_token = record
    if not scim_rate_limiter.allow(record.id, int(getattr(config, "SCIM_RATE_LIMIT_PER_MINUTE", 600) or 0)):
        raise HTTPException(status_code=429, detail="SCIM rate limit exceeded", headers={"Retry-After": "60"})
    return record
