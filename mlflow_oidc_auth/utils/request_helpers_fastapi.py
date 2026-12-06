from typing import Optional, Tuple

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials, HTTPBearer
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE, UNAUTHENTICATED

from mlflow_oidc_auth.entities.auth_context import AUTH_METHOD_BASIC, AUTH_METHOD_BEARER, AUTH_METHOD_WORKLOAD
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.store import store

# OpenAPI markers only: they put the Basic and Bearer schemes in the generated spec (and the /docs
# Authorize button). ``auto_error=False`` and nothing reads the parsed values, so they
# validate and authenticate nothing.
basic_security = HTTPBasic(auto_error=False)
bearer_security = HTTPBearer(auto_error=False)

logger = get_logger()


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
        resolved = store.resolve_auth_session(session.get("session_id", ""))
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
        logger.debug(f"Error accessing session: {e}")

    logger.debug("No username found in request state or session")
    return None


def _identity_from_middleware(request: Optional[Request], methods: Tuple[str, ...]) -> Optional[str]:
    """The username ``AuthMiddleware`` already authenticated for this request, if it ran and used one of ``methods``.

    Parameters:
        request: The request, or None when the caller has none.
        methods: The credential kinds (``AUTH_METHOD_*``) the caller stands for. An identity the
            middleware established with another credential is not returned: a request that
            authenticated with a bearer token has no basic-auth username, and the reverse.

    Returns:
        ``request.state.username`` (set only by the middleware, after it verified a credential and
        checked the account is active) when ``request.state.auth_method`` is one of ``methods``,
        otherwise None.
    """
    state = getattr(request, "state", None)
    username = getattr(state, "username", None)
    method = getattr(state, "auth_method", None)
    if not (isinstance(username, str) and username):
        return None
    return username if isinstance(method, str) and method in methods else None


async def get_username_from_basic_auth(
    request: Request,
    _scheme: Optional[HTTPBasicCredentials] = Depends(basic_security),  # OpenAPI marker only; never read
) -> Optional[str]:
    """
    The username ``AuthMiddleware`` authenticated from basic auth for this request, if any.

    Only a request the middleware authenticated with basic auth yields a username here; one it
    authenticated with a bearer token or a session yields None.

    This helper never authenticates anything itself. A typed username is not an identity, and an
    endpoint on a prefix the middleware does not protect must not become a second authentication
    path: only the identity the middleware established (after verifying the credential and that the
    account is active) is returned.

    Parameters:
    -----------
    request : Request
        The request, to read the identity the middleware established.

    Returns:
    --------
    Optional[str]
        The middleware's verified username when it authenticated this request with basic auth, or None.
    """
    return _identity_from_middleware(request, (AUTH_METHOD_BASIC,))


async def get_username_from_bearer_token(
    request: Request,
    _scheme: Optional[HTTPAuthorizationCredentials] = Depends(bearer_security),  # OpenAPI marker only; never read
) -> Optional[str]:
    """
    The username ``AuthMiddleware`` authenticated from a bearer token for this request, if any.

    Only a request the middleware authenticated with a bearer token (an identity provider's or a
    workload issuer's) yields a username here; one it authenticated with basic auth or a session
    yields None.

    Like :func:`get_username_from_basic_auth`, this never validates a token itself: a bearer header
    on a prefix the middleware does not protect does not authenticate the request.

    Parameters:
    -----------
    request : Request
        The request, to read the identity the middleware established.

    Returns:
    --------
    Optional[str]
        The middleware's verified username when it authenticated this request with a bearer token, or None.
    """
    return _identity_from_middleware(request, (AUTH_METHOD_BEARER, AUTH_METHOD_WORKLOAD))


async def get_authenticated_username(
    request: Request,
    basic_username: Optional[str] = Depends(get_username_from_basic_auth),
    bearer_username: Optional[str] = Depends(get_username_from_bearer_token),
) -> str:
    """
    Get the authenticated username: the server-side session or the identity the middleware set.

    Parameters:
    -----------
    request : Request
        The FastAPI request object.
    basic_username : Optional[str]
        The middleware identity (injected by dependency).
    bearer_username : Optional[str]
        The middleware identity (injected by dependency).

    Returns:
    --------
    str
        The authenticated username.

    Raises:
    -------
    HTTPException
        If no valid authentication is established.
    """
    username = await get_username_from_session(request)
    if not username and basic_username:
        username = basic_username
    if not username and bearer_username:
        username = bearer_username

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
        return await get_authenticated_username(
            request=request,
            basic_username=await get_username_from_basic_auth(request),
            bearer_username=await get_username_from_bearer_token(request),
        )
    except HTTPException as e:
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
    getter = getattr(store, "get_user_profile", None) or getattr(store, "get_user")
    user = getter(username)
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
        username = await get_authenticated_username(
            request=request,
            basic_username=await get_username_from_basic_auth(request),
            bearer_username=await get_username_from_bearer_token(request),
        )
        return bool(username)
    except HTTPException:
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
