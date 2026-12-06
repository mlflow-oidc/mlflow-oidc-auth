from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials, HTTPBearer
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE, UNAUTHENTICATED

from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.store import store

# OpenAPI markers only: they put the Basic and Bearer schemes in the generated spec (and the /docs
# Authorize button). ``auto_error=False`` and nothing reads the parsed values, so they
# validate and authenticate nothing.
basic_security = HTTPBasic(auto_error=False)
bearer_security = HTTPBearer(auto_error=False)

logger = get_logger()


def raise_503_if_not_judged(error: BaseException) -> None:
    """Raise a retryable 503 ``HTTPException`` when ``error`` means the caller could not be judged; otherwise return.

    "Not judged" is a saturated or shut-down authentication pool, or an unreachable user store (also when wrapped);
    it must never be answered as a 401 or 403, which say the credentials or the rights are wrong.

    Parameters:
        error: The exception being handled.

    Raises:
        HTTPException: 503 with ``Retry-After``: ``error`` already is one, or is an ``AuthUnavailable`` or a store outage.
    """
    from mlflow_oidc_auth.auth import AuthUnavailable
    from mlflow_oidc_auth.middleware.auth_middleware import _is_store_unavailable
    from mlflow_oidc_auth.responses.client_error import AUTH_UNAVAILABLE_MESSAGE, AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS

    if isinstance(error, HTTPException):
        if error.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            raise error
        return
    if isinstance(error, AuthUnavailable) or _is_store_unavailable(error):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_UNAVAILABLE_MESSAGE,
            headers={"Retry-After": str(AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS)},
        ) from None


async def get_username_from_session(request: Request) -> Optional[str]:
    """
    Extract username from the session or request state.

    This function first checks request.state (set by AuthMiddleware) and then
    falls back to the session for backward compatibility.

    Parameters:
    -----------
    request : Request
        The FastAPI request object containing the session or state.

    Returns:
    --------
    Optional[str]
        The authenticated username or None if not found.
    """
    # First try to get username from request state (set by AuthMiddleware)
    if hasattr(request.state, "username") and request.state.username:
        logger.debug(f"Username from request state: {request.state.username}")
        return request.state.username
    else:
        logger.debug(f"Request state username not found. Has username attr: {hasattr(request.state, 'username')}")
        if hasattr(request.state, "username"):
            logger.debug(f"Request state username value: {request.state.username}")

    # Fallback to the server-side session. Since #310 the cookie carries only an opaque id, so
    # the username comes from the row it names — never from the cookie itself, which is what
    # made a session impossible to revoke.
    try:
        from mlflow_oidc_auth.store import store

        session = request.session
        session_id = session.get("session_id", "")
        if not session_id:
            logger.debug("No username found in request state or session")
            return None  # an anonymous request: no hop to the pool
        # Off the event loop, on the pool of the other auth-path lookups; a failure is not a session (fail closed).
        from mlflow_oidc_auth.middleware.auth_middleware import _AUTH_DB_POOL, PROVISION_WAIT_SECONDS

        # The attribute is resolved in the worker: on a lazy store, reading it here would initialise the store on the loop.
        resolved = await _AUTH_DB_POOL.run(lambda sid: store.resolve_auth_session(sid), session_id, timeout=PROVISION_WAIT_SECONDS)
        # ``resolve`` reports the account's active flag rather than filtering on it, so the
        # middleware can tell "no session" from "deactivated user" and audit the latter. This
        # helper has no such need and must not treat a deactivated user as authenticated —
        # ``is_authenticated`` is a dependency of an endpoint on an unprotected prefix.
        if resolved and resolved.is_active:
            logger.debug(f"Username from session: {resolved.username}")
            return resolved.username
        else:
            logger.debug("No usable session found")
    except Exception as e:
        raise_503_if_not_judged(e)  # not judged: a retryable 503, never "no session"
        logger.debug(f"Error accessing session: {e}")

    logger.debug("No username found in request state or session")
    return None


async def get_authenticated_username(
    request: Request,
    _basic: Optional[HTTPBasicCredentials] = Depends(basic_security),  # OpenAPI marker only; never read
    _bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_security),  # OpenAPI marker only; never read
) -> str:
    """
    Get the authenticated username: the server-side session or the identity the middleware set.

    This never authenticates anything itself. A typed username or a credential header is not an
    identity, and an endpoint on a prefix the middleware does not protect is not a second
    authentication path: only the identity the middleware established (after verifying the
    credential and that the account is active) is returned.

    Parameters:
    -----------
    request : Request
        The FastAPI request object.

    Returns:
    --------
    str
        The authenticated username.

    Raises:
    -------
    HTTPException
        If no valid authentication is established.
    """
    username = await get_username_from_session(request)  # request.state first (the middleware's verified identity), then the server-side session

    # If all authentication methods failed
    if not username:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please provide valid credentials.",
            headers={"WWW-Authenticate": "Basic, Bearer"},
        )

    return username


async def get_username(request: Request) -> str:
    """
    Legacy function to extract username from session or authentication headers.

    This function maintains compatibility with existing code but uses
    the new dependency-based authentication system internally.

    Parameters:
    -----------
    request : Request
        The FastAPI request object.

    Returns:
    --------
    str
        The authenticated username.

    Raises:
    -------
    MlflowException
        If authentication is required but not provided.
    """
    try:
        return await get_authenticated_username(request=request)
    except HTTPException as e:
        if e.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            raise  # not judged: stays a retryable 503
        # Convert FastAPI exception to MLflow exception for backward compatibility
        if "Authentication" in e.detail or "credentials" in e.detail:
            raise MlflowException(e.detail, UNAUTHENTICATED)
        else:
            raise MlflowException(e.detail, INVALID_PARAMETER_VALUE)


async def get_is_admin(request: Request) -> bool:
    """Return whether the authenticated user is an admin.

    Prefer a lightweight store call to avoid loading full permission graphs.
    """

    username = await get_username(request=request)
    # The middleware's own, freshly read answer for this request (set only after it authenticated the caller; nothing a
    # client sends reaches it): no second lookup. Anything but a real bool, or a different user, is not it.
    state = getattr(request, "state", None)
    state_admin = getattr(state, "is_admin", None)
    if isinstance(state_admin, bool) and getattr(state, "username", None) == username:
        return state_admin
    from mlflow_oidc_auth.middleware.auth_middleware import _AUTH_DB_POOL, PROVISION_WAIT_SECONDS

    def lookup(name: str):
        # Resolved in the worker: on a lazy store, reading the attribute on the loop would initialise the store there.
        getter = getattr(store, "get_user_profile", None) or getattr(store, "get_user")
        return getter(name)

    try:
        user = await _AUTH_DB_POOL.run(lookup, username, timeout=PROVISION_WAIT_SECONDS)
    except Exception as e:
        raise_503_if_not_judged(e)  # not judged: a retryable 503, never a verdict on the account
        raise
    return bool(getattr(user, "is_admin", False))


async def is_authenticated(request: Request) -> bool:
    """
    Check if the user is authenticated.

    This function returns True if the user is authenticated via session,
    basic auth, or bearer token. Otherwise, it returns False.

    Parameters:
    -----------
    request : Request
        The FastAPI request object.

    Returns:
    --------
    bool
        True if the user is authenticated, False otherwise.
    """
    try:
        username = await get_authenticated_username(request=request)
        return bool(username)
    except HTTPException as e:
        if e.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            raise  # not judged: a retryable 503, not "unauthenticated"
        return False


def _as_path_prefix(value: str) -> str:
    """Return ``value`` without a trailing slash if it is a usable path prefix, else ``""``.

    A prefix must start with exactly one ``/``. Anything else (a bare word, or ``//`` which a
    browser resolves as a protocol-relative URL) is dropped; a dropped prefix gives a link
    that does not resolve under the mount, never one that leaves this origin. Mirrors the guard
    in ``routers.auth._login_path``.
    """
    if not value or not value.startswith("/") or value.startswith("//"):
        return ""
    return value.rstrip("/")


async def get_base_path(request: Request) -> str:
    """
    Helper function to get the base path from the request.

    The base path is the prefix a deployment is served under, used to build redirect targets
    such as ``/login`` and ``/oidc/ui``.

    Priority order:
    1. ``root_path`` from the ASGI scope — set by the ASGI server, or by
       ``ProxyHeadersMiddleware`` from ``X-Forwarded-Prefix`` only when the connecting client is
       a trusted proxy. The header itself is never read here, so the prefix in a redirect comes
       from the same trust decision as the routed path used for authorization.
    2. request.base_url.path (direct access)
    3. Empty string (default)

    Any candidate that is not a path starting with a single ``/`` is ignored.

    Args:
        request: FastAPI request object

    Returns:
        Base path string (without trailing slash)
    """
    scope = getattr(request, "scope", None) or {}
    root_path = scope.get("root_path", "") if isinstance(scope, dict) else ""
    if root_path:
        return _as_path_prefix(root_path)

    # Fallback to base URL path for direct access
    base_url = getattr(request, "base_url", None)
    base_url_path = getattr(base_url, "path", "") if base_url is not None else ""
    if base_url_path and base_url_path != "/":
        return _as_path_prefix(base_url_path)

    # Default to empty string (no prefix)
    return ""
