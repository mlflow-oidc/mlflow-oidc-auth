from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials, HTTPBearer
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE, UNAUTHENTICATED

from mlflow_oidc_auth.auth import AuthUnavailable, validate_token, validate_token_async
from mlflow_oidc_auth.basic_auth_pool import verify_basic_credential
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.responses.client_error import AUTH_UNAVAILABLE_MESSAGE, AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils.oidc_field_extraction import extract_username, BEARER_TOKEN_SOURCE

# Initialize security schemes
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


def _identity_from_middleware(request: Optional[Request]) -> Optional[str]:
    """The username ``AuthMiddleware`` already authenticated for this request, if it ran.

    Parameters:
        request: The request, or None when the caller has none.

    Returns:
        ``request.state.username`` (set only by the middleware, after it verified a credential and
        checked the account is active), or None.
    """
    state = getattr(request, "state", None)
    username = getattr(state, "username", None)
    return username if isinstance(username, str) and username else None


async def get_username_from_basic_auth(
    credentials: Optional[HTTPBasicCredentials] = Depends(basic_security),
    request: Request = None,  # type: ignore[assignment]
) -> Optional[str]:
    """
    Extract and verify the username from basic authentication.

    The typed username is never trusted by itself. The identity ``AuthMiddleware`` already
    verified is used when there is one; otherwise (an endpoint on a prefix the middleware does not
    protect) the credential is verified here, as an access token, and an unverified name yields None.

    Parameters:
    -----------
    credentials : Optional[HTTPBasicCredentials]
        The parsed basic auth credentials.
    request : Optional[Request]
        The request, to read the identity the middleware established.

    Returns:
    --------
    Optional[str]
        The authenticated username or None if basic auth is not provided or does not verify.
    """
    established = _identity_from_middleware(request)
    if established:
        return established
    if not credentials:
        return None

    try:
        username = credentials.username.lower()
        verified = await verify_basic_credential(lambda u, p: store.check_user_token(u, p), username, credentials.password)
        if not verified:
            logger.debug("Basic auth credentials did not verify")
            return None
        user = store.get_user_profile(username)
        if user and user.username and getattr(user, "active", True) is not False:
            logger.debug(f"Username from basic auth: {user.username}")
            return user.username
    except AuthUnavailable as e:
        logger.warning("Basic auth refused, verification queue full: %s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_UNAVAILABLE_MESSAGE,
            headers={"Retry-After": str(AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS)},
        ) from e
    except Exception as e:
        logger.debug(f"Error validating basic auth credentials: {e}")

    return None


async def get_username_from_bearer_token(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_security),
    request: Request = None,  # type: ignore[assignment]
) -> Optional[str]:
    """
    Extract and validate username from bearer token.

    Parameters:
    -----------
    credentials : Optional[HTTPAuthorizationCredentials]
        The parsed bearer token credentials.
    request : Optional[Request]
        The request; when ``AuthMiddleware`` already authenticated it, that identity is used and the
        token is not validated a second time.

    Returns:
    --------
    Optional[str]
        The authenticated username or None if token is not provided or invalid.

    Raises:
    -------
    HTTPException
        503 with ``Retry-After`` when the token could not be judged because the identity
        provider's keys are unavailable (not for an invalid token, which returns None).
    """
    established = _identity_from_middleware(request)
    if established:
        return established
    if not credentials:
        return None

    try:
        token_data = await validate_token_async(credentials.credentials, validate_token)
        username, error_msg = extract_username(token_data, source=BEARER_TOKEN_SOURCE)
        if username:
            logger.debug(f"Username from bearer token: {username}")
            return username
        if error_msg:
            logger.debug(f"Error extracting username from bearer token: {error_msg}")
    except AuthUnavailable as e:
        # Not judged (the IdP's keys could not be had), which is not the same as an invalid token:
        # retryable, and nothing is granted.
        logger.warning("Bearer validation refused, keys unavailable: %s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_UNAVAILABLE_MESSAGE,
            headers={"Retry-After": str(AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS)},
        ) from e
    except Exception as e:
        logger.debug(f"Error validating bearer token: {e}")

    return None


async def _no_identity() -> Optional[str]:
    """A dependency that yields None, so a parameter is injected by FastAPI rather than read from the query string."""
    return None


async def get_authenticated_username(
    request: Request,
    basic_username: Optional[str] = Depends(_no_identity),
    bearer_username: Optional[str] = Depends(_no_identity),
    basic_credentials: Optional[HTTPBasicCredentials] = Depends(basic_security),
    bearer_credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_security),
) -> str:
    """
    Get authenticated username using multiple authentication methods.

    This function tries to authenticate the user in the following order, and stops at the first
    that yields one, so a later (and costlier, or fallible) method is not even attempted:
    1. The identity ``AuthMiddleware`` established, or the server-side session
    2. Basic authentication (an access token, verified here when the middleware did not)
    3. Bearer token authentication (JWT/OIDC)

    Parameters:
    -----------
    request : Request
        The FastAPI request object.
    basic_username : Optional[str]
        A username already verified by the caller (not read from the request).
    bearer_username : Optional[str]
        A username already verified by the caller (not read from the request).
    basic_credentials : Optional[HTTPBasicCredentials]
        The parsed basic credentials, verified only if nothing earlier authenticated.
    bearer_credentials : Optional[HTTPAuthorizationCredentials]
        The parsed bearer token, validated only if nothing earlier authenticated.

    Returns:
    --------
    str
        The authenticated username.

    Raises:
    -------
    HTTPException
        401 if no valid authentication is provided; 503 with ``Retry-After`` if nothing else
        authenticated and a bearer token could not be judged because the IdP's keys are unavailable.
    """
    username = await get_username_from_session(request)

    if not username:
        username = basic_username
    if not username and isinstance(basic_credentials, HTTPBasicCredentials):
        username = await get_username_from_basic_auth(basic_credentials, request)

    if not username:
        username = bearer_username
    if not username and isinstance(bearer_credentials, HTTPAuthorizationCredentials):
        # Reached only without a session or a verified basic credential, so an IdP that cannot be
        # reached does not turn a request that is already authenticated into a 503.
        username = await get_username_from_bearer_token(bearer_credentials, request)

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
            request=request, basic_username=await get_username_from_basic_auth(None), bearer_username=await get_username_from_bearer_token(None)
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
            request=request, basic_username=await get_username_from_basic_auth(None), bearer_username=await get_username_from_bearer_token(None)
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
