"""
Authentication router for FastAPI application.

This router handles OIDC authentication flows including login, logout, and callback.
"""

import asyncio
import enum
import inspect
import time
from collections.abc import Awaitable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

from joserfc.errors import BadSignatureError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from mlflow_oidc_auth.auth import AuthUnavailable
from mlflow_oidc_auth.auth_pools import AUTH_DB_POOL, PROVISION_WAIT_SECONDS, is_store_unavailable, raise_503_if_not_judged
from mlflow_oidc_auth.audit import emit_audit_event, emit_audit_event_after_commit
from mlflow_oidc_auth.authorization_response import IssuerMismatchError, validate_response_issuer
from mlflow_oidc_auth.identity_resolution import IdentityDecision, Resolution, resolve_identity
from mlflow_oidc_auth.provisioning_policy import admin_from_claims, apply_provisioning_policy, groups_to_apply
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.provider_registry import DEFAULT_PROVIDER_ID
from mlflow_oidc_auth.oauth import (
    PKCEUnsupportedError,
    assert_pkce_supported,
    authorization_request_params,
    get_client,
    is_oidc_configured,
    oauth,
)
from mlflow_oidc_auth.repository.auth_session import REFRESH_GUARD_TIMEOUT_SECONDS
from mlflow_oidc_auth.session.refresh_lock import local_refresh_turn
from mlflow_oidc_auth.session.token_vault import SessionTokens, get_token_vault
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils import get_configured_or_dynamic_redirect_uri, extract_username, extract_display_name, call_group_detection_plugin
from mlflow_oidc_auth.group_patterns import BY_PATTERN, admitting_rule, normalize_group_values

from mlflow_oidc_auth.models.system import AuthProvidersResponse, AuthStatusResponse

from ._openapi import REDIRECT_RESPONSES
from ._prefix import UI_ROUTER_PREFIX

logger = get_logger()

# Lifetime for a server-side session when the cookie itself carries no expiry. A cookie with no
# max_age lasts until the browser closes, which is unbounded from the server's point of view — and
# a row that never expires is a row that can never be swept (#310).
DEFAULT_SESSION_LIFETIME_SECONDS = 14 * 24 * 60 * 60


auth_router = APIRouter(
    tags=["auth"],
    responses={404: {"description": "Not found"}},
)

CALLBACK = "/callback"
LOGIN = "/login"
PROVIDERS = "/providers"
LOGOUT = "/logout"
AUTH_STATUS = "/auth/status"


async def _maybe_await(result: Any) -> Any:
    """Await the result when it's awaitable; otherwise return it directly."""

    if isinstance(result, Awaitable) or hasattr(result, "__await__"):
        return await result
    return result


async def _refresh_oidc_jwks() -> None:
    """Force a JWKS refresh on the OAuth client to handle key rotation."""

    refresh_fn = getattr(oauth.oidc, "fetch_jwk_set", None)
    metadata_refresh_fn = getattr(oauth.oidc, "load_server_metadata", None)

    try:
        if refresh_fn:
            await _maybe_await(refresh_fn(force=True))  # type: ignore[call-arg]
            return
        if metadata_refresh_fn:
            await _maybe_await(metadata_refresh_fn(force=True))  # type: ignore[call-arg]
    except Exception as exc:  # pragma: no cover - defensive logging path
        logger.warning(f"Failed to refresh OIDC JWKS after bad signature: {exc}")


async def _call_authorize_access_token(request: Request, provider_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Invoke authorize_access_token while supporting sync or async implementations.

    The exchange goes to the token endpoint of the provider the attempt started at — never one
    derived from the response, which is the other half of the RFC 9207 defence.
    """

    client = _client_for_exchange(provider_id)
    token_call = client.authorize_access_token(request)  # type: ignore
    return await _maybe_await(token_call)


def _client_for_exchange(provider_id: Optional[str]):
    """The client whose token endpoint an authorization code may be exchanged at.

    A named provider resolves to its own client or to nothing. Falling back to ``oauth.oidc``
    would post a code minted by one issuer to another issuer's token endpoint, with that other
    issuer's client id — handing one IdP a credential belonging to a different one, which is the
    confusion the rest of this flow exists to prevent.
    """
    if provider_id and provider_id != DEFAULT_PROVIDER_ID:
        client = get_client(provider_id)
        if client is None:
            raise RuntimeError(f"No registered OAuth client for provider '{provider_id}'")
        return client
    # ``default`` keeps resolving to the legacy client, for a deployment that never adopted the
    # registry.
    return get_client(DEFAULT_PROVIDER_ID) or oauth.oidc


async def _authorize_access_token_with_key_refresh(
    request: Request,
    provider_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Exchange the code for tokens; on failure refresh the JWKS and raise what actually went wrong.

    This used to retry the exchange once. **The retry could never succeed**, and it destroyed the
    diagnosis of every failure it touched: authlib removes the per-attempt state from the session
    — the PKCE verifier, the nonce, the redirect URI — *before* it sends the token request
    (``starlette_client/apps.py``: ``clear_state_data`` then ``fetch_access_token``). A second
    call therefore finds nothing, raises ``MismatchingStateError``, and that error replaced the
    real one, so a provider rejecting the exchange with ``invalid_grant`` was reported to the
    operator as a CSRF state mismatch. The authorization code is single-use in any case, so even
    with the state intact the provider would refuse the second attempt.

    The JWKS refresh is kept and still does its job: a signing key rotated mid-session is picked
    up so the **next** login works, rather than every login failing until the cache expires. What
    is gone is the pretence that this attempt can be salvaged.

    Returns:
        The token response, or None if authlib returned nothing.

    Raises:
        Exception: Whatever the exchange raised, unchanged.
    """

    try:
        return await _call_authorize_access_token(request, provider_id)
    except BadSignatureError as exc:
        logger.warning("OIDC token exchange failed with bad signature: %s", exc)
        # Most likely a rotated signing key. Refresh so the next login is not affected too.
        await _refresh_oidc_jwks()
        raise
    except Exception as exc:
        logger.warning("OIDC token exchange failed: %s", exc)
        await _refresh_oidc_jwks()
        raise


def _client_for_refresh(provider_id: Optional[str]):
    """The client whose token endpoint may receive this session's refresh token.

    A refresh token belongs to the issuer that minted it. A session from a named provider is
    refreshed at that provider or not at all — never at the default one, which would hand one
    IdP another's credential. Sessions from the default provider, or recorded before the
    provider was stored, keep using the legacy client.
    """
    if provider_id and provider_id != DEFAULT_PROVIDER_ID:
        return get_client(provider_id)
    return oauth.oidc


def _session_is_fresh(tokens: Optional[SessionTokens]) -> bool:
    """Whether ``tokens`` carries an IdP expiry that has not passed (leeway included)."""
    return tokens is not None and tokens.expires_at is not None and not tokens.is_expired(config.OIDC_SESSION_EXPIRY_LEEWAY_SECONDS)


def _release_guard_when_entered(enter_task: "asyncio.Future", guard_cm) -> None:
    """Release a guard whose acquisition finishes after its waiter was cancelled.

    The acquisition runs in a worker thread that cancellation cannot stop; without this the lock
    it eventually takes would never be released, and every later refresh of the session would
    time out.
    """

    def _done(task):
        if not task.cancelled() and task.exception() is None:
            try:
                guard_cm.__exit__(None, None, None)
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug("Releasing an abandoned refresh guard failed: %s", type(exc).__name__)

    enter_task.add_done_callback(_done)


async def refresh_session_with_idp(session_id: Optional[str], resolved=None) -> bool:
    """Refresh an expired session against the IdP, at most once across concurrent requests.

    Single-flight (#367). Concurrent requests that all find the session expired queue — on an
    ``asyncio.Lock`` per session within this event loop (no thread held while waiting), then on
    ``store.auth_session_refresh_guard`` across loops and replicas. The first exchanges the
    refresh token and stores the result on the session row; each one after it re-reads the row,
    finds a fresh expiry, and adopts it without calling the IdP. With refresh-token rotation and reuse
    detection a second exchange of the same token would end the session at the IdP — which is
    exactly what the cookie-held token used to cause, since every concurrent response wrote its
    own copy back.

    Parameters:
        session_id: The server-side session to refresh.
        resolved: The ``ResolvedSession`` the middleware already loaded, if any. Used only to
            skip the guard when there is nothing to refresh with; the decision to exchange is
            always taken on a re-read inside the guard.

    Returns:
        True when the session is fresh — refreshed here or by a concurrent request. False when
        it cannot be refreshed: refresh disabled, no refresh token, or the IdP refused. The
        caller is expected to clear the session and force re-authentication on False.
    """

    if not config.OIDC_USE_REFRESH_TOKEN or not session_id:
        return False

    vault = get_token_vault()
    if resolved is not None:
        # Cheap pre-check on the row already in hand: no refresh token, nothing to serialise.
        known = vault.decrypt(getattr(resolved, "encrypted_tokens", None))
        if known is None or not known.has_refresh_token:
            return False

    try:
        # In-process queue: awaited on the event loop, so a burst of waiters holds no threads.
        async with local_refresh_turn(session_id, REFRESH_GUARD_TIMEOUT_SECONDS):
            # The request ahead in the queue may have refreshed already. One statement, no
            # thread, and no IdP call when it has.
            if _session_is_fresh(await _read_row_tokens(session_id, vault)):
                logger.debug("Session was refreshed by a concurrent request; not exchanging again")
                return True
            return await _refresh_holding_turn(session_id, vault, resolved)
    except TimeoutError:
        logger.warning("Timed out waiting for a concurrent refresh of a session")
        # The refresh ahead held the turn for longer than we wait. It may still have succeeded.
        return _session_is_fresh(await _read_row_tokens(session_id, vault))


# Indirection so tests can observe which requests use a worker thread (only the refresher may).
_run_blocking = asyncio.to_thread


async def resolve_session_row(session_id: str):
    """``store.resolve_auth_session`` off the event loop, on the authentication lookup pool.

    The store attribute is resolved in the worker (a lazy store initialises there, not on the loop). With an
    in-memory SQLite user database the pool runs the call inline, as only that thread sees the database.

    Parameters:
        session_id: The opaque server-side session id.

    Returns:
        The resolved session, or None (also, without touching the pool, for an empty ``session_id``).

    Raises:
        AuthUnavailable: The pool is saturated or shut down, or the lookup did not finish in time.
        Exception: Whatever the store raised.
    """
    if not session_id:
        return None  # no session to look up: never a hop to the pool
    return await AUTH_DB_POOL.run(lambda sid: store.resolve_auth_session(sid), session_id, timeout=PROVISION_WAIT_SECONDS)


async def _read_row_tokens(session_id: str, vault) -> Optional[SessionTokens]:
    """The session row's tokens as stored now, or None if it is gone or unreadable.

    Parameters:
        session_id: The session.
        vault: The token vault that decrypts the row's tokens.

    Returns:
        The tokens, or None.

    Raises:
        AuthUnavailable: The authentication pool is saturated or shut down: nothing is known about the session.
    """
    try:
        latest = await resolve_session_row(session_id)
    except AuthUnavailable:
        raise  # not judged: the caller answers 503 and keeps the session, rather than treating it as expired
    except Exception as exc:
        if is_store_unavailable(exc):
            raise AuthUnavailable("the session store is unavailable") from exc
        logger.warning("Could not re-read a session during refresh: %s", type(exc).__name__)
        return None
    return vault.decrypt(getattr(latest, "encrypted_tokens", None)) if latest is not None else None


async def _refresh_holding_turn(session_id: str, vault, resolved) -> bool:
    """Take the cross-process guard, then refresh. Only the holder of the local turn gets here."""
    guard_cm = store.auth_session_refresh_guard(session_id)
    # Acquiring may block on another replica's row lock, so it runs in a worker thread and never
    # stalls the event loop. Only one request per session per loop is ever here.
    enter_task = asyncio.ensure_future(_run_blocking(guard_cm.__enter__))
    try:
        guard = await asyncio.shield(enter_task)
    except asyncio.CancelledError:
        _release_guard_when_entered(enter_task, guard_cm)
        raise
    except Exception as exc:
        logger.warning("Could not acquire the refresh guard for a session: %s", type(exc).__name__)
        return _session_is_fresh(await _read_row_tokens(session_id, vault))

    wrote = False
    try:
        refreshed_ok, wrote = await _refresh_inside_guard(guard, vault, resolved)
    except Exception as exc:
        logger.warning("Session refresh failed: %s", type(exc).__name__)
        refreshed_ok = False
    finally:
        try:
            # Commits the new tokens where the guard holds a row lock.
            guard_cm.__exit__(None, None, None)
        except Exception as exc:
            logger.warning("Releasing the refresh guard failed: %s", type(exc).__name__)
            if wrote:
                # The rotated token did not reach the database; the one stored is already spent
                # at the IdP. Honouring this request would only defer the failure.
                refreshed_ok = False
    return refreshed_ok


async def _refresh_inside_guard(guard, vault, resolved) -> tuple[bool, bool]:
    """The part of a refresh that runs while holding the guard. Returns (fresh, wrote)."""
    if not guard.live:
        return False, False

    tokens = vault.decrypt(guard.encrypted_tokens)
    if tokens is None or not tokens.has_refresh_token:
        return False, False

    if _session_is_fresh(tokens):
        # Another request refreshed while this one waited. Adopt its result.
        logger.debug("Session was refreshed by a concurrent request; not exchanging again")
        return True, False

    provider_id = tokens.provider_id or getattr(resolved, "provider_id", None)
    client = _client_for_refresh(provider_id)
    fetch_fn = getattr(client, "fetch_access_token", None) if client is not None else None
    if fetch_fn is None:
        logger.warning("No OIDC client able to refresh a session for provider '%s'", provider_id or DEFAULT_PROVIDER_ID)
        return False, False

    try:
        new_token = await _maybe_await(fetch_fn(grant_type="refresh_token", refresh_token=tokens.refresh_token))
    except Exception as exc:
        logger.warning("OIDC refresh token exchange failed: %s", type(exc).__name__)
        new_token = None

    if not new_token:
        # A winner elsewhere (another replica on a database without row locks) may have
        # refreshed between our read and the IdP's refusal. Look once more before giving up.
        return _session_is_fresh(vault.decrypt(guard.reread())), False

    refreshed = _session_tokens_from_response(new_token, provider_id=tokens.provider_id, previous=tokens)
    if not guard.write(vault.encrypt(refreshed)):
        # The session was revoked while we refreshed. The new tokens die with it.
        return False, False
    return True, True


def _extract_session_expiry(token_response: dict[str, Any]) -> Optional[int]:
    """Extract the session expiry timestamp (Unix seconds) from an OIDC token response.

    Prefers ``expires_at`` (set by Authlib from ``expires_in``), then the ``exp``
    claim of the validated id_token, then falls back to computing
    ``now + expires_in``. Returns None when no expiry information is available
    (in which case the caller should leave the session unchanged so behaviour
    matches the legacy ~14-day cookie window).
    """

    expires_at = token_response.get("expires_at")
    if isinstance(expires_at, (int, float)) and expires_at > 0:
        return int(expires_at)

    userinfo = token_response.get("userinfo") or {}
    id_token_exp = userinfo.get("exp")
    if isinstance(id_token_exp, (int, float)) and id_token_exp > 0:
        return int(id_token_exp)

    expires_in = token_response.get("expires_in")
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        return int(time.time()) + int(expires_in)

    return None


# Keys that a cookie issued before #367 may still carry. They are no longer read — the session
# row is authoritative — and are dropped wherever they are seen.
_LEGACY_TOKEN_COOKIE_KEYS = ("expires_at", "refresh_token")


def _drop_legacy_token_keys(session) -> bool:
    """Remove token material an older release left in the cookie. True if any was present."""
    found = False
    for key in _LEGACY_TOKEN_COOKIE_KEYS:
        if key in session:
            session.pop(key, None)
            found = True
    return found


def _session_tokens_from_response(
    token_response: dict[str, Any],
    provider_id: Optional[str] = None,
    previous: Optional[SessionTokens] = None,
) -> SessionTokens:
    """Build the ``SessionTokens`` a token response leaves on the session row.

    ``OIDC_USE_REFRESH_TOKEN`` gates whether a refresh token is retained at all — many
    enterprises disallow ``offline_access`` outright. When it is on and the response carries no
    refresh token, the previous one is kept: many IdPs (Microsoft Entra, some Keycloak configs)
    emit one only on the first exchange and reuse it across refreshes.

    Parameters:
        token_response: The IdP's token response.
        provider_id: The provider that issued it.
        previous: The session's tokens before this response, on a refresh.

    Returns:
        The tokens to store.
    """
    refresh_token = None
    if config.OIDC_USE_REFRESH_TOKEN:
        refresh_token = token_response.get("refresh_token") or (previous.refresh_token if previous else None)
    id_token = token_response.get("id_token") or (previous.id_token if previous else None)
    return SessionTokens(
        provider_id=provider_id if provider_id is not None else (previous.provider_id if previous else None),
        expires_at=_extract_session_expiry(token_response),
        refresh_token=refresh_token or None,
        id_token=id_token if isinstance(id_token, str) and id_token else None,
    )


async def _iss_parameter_supported(provider) -> bool:
    """Whether the provider advertises ``authorization_response_iss_parameter_supported``.

    RFC 9207 is recent and plenty of deployed servers do not implement it, so a missing ``iss``
    is only fatal when the provider says it always sends one. Discovery being unreachable reads
    as "does not advertise": this decides how strict to be about a *missing* parameter, and a
    mismatch is refused either way.
    """
    client = get_client(provider.id)
    loader = getattr(client, "load_server_metadata", None)
    if loader is None:
        return False
    try:
        metadata = await loader() or {}
    except Exception as exc:
        logger.debug("Could not load metadata for the RFC 9207 check on '%s': %s", provider.id, exc)
        return False
    return bool(metadata.get("authorization_response_iss_parameter_supported"))


def _current_groups(username: str) -> Optional[list]:
    """The user's groups as stored, for an additive sync, or None when they cannot be read.

    None rather than an empty list: an additive sync that reads an unreadable membership as empty
    writes only the claimed groups, which *deletes* everything managed elsewhere — the exact
    thing the additive mode exists to prevent.
    """
    try:
        return list(store.get_groups_for_user(username))
    except Exception as exc:
        logger.warning("Could not read current groups for %s: %s", username, exc)
        return None


def _sanitize_next(value: Optional[str]) -> Optional[str]:
    """Validate a ``next`` redirect target. Only same-origin relative paths are
    accepted to prevent open-redirect attacks. Returns None on rejection.

    Accepts: ``/users``, ``/oidc/ui/groups``, ``/#/experiments/0``.
    Rejects: ``http://evil``, ``//evil``, ``javascript:...``, ``/\\evil.com``,
    ``/<tab>/evil.com``, and anything not starting with a single ``/``.
    """

    if not value:
        return None
    if not isinstance(value, str):
        return None
    if not value.startswith("/"):
        return None
    if value.startswith("//"):  # protocol-relative URL — would escape origin
        return None
    # Browsers do not read this the way a prefix check does. WHATWG parsing treats ``\`` as ``/``
    # for special schemes, so ``/\evil.com`` navigates to https://evil.com/, and leading C0
    # controls are stripped before parsing, so ``/%09/evil.com`` becomes ``//evil.com``. Both
    # start with a single ``/`` and would otherwise be accepted — and land the victim on an
    # attacker's page immediately after authenticating, which is the ideal phishing moment.
    if "\\" in value:
        return None
    if any(character in value for character in "\x00\t\n\r\x0b\x0c"):
        return None

    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        return None
    return value


def _build_ui_url(request: Request, path: str, query_params: Optional[dict] = None) -> str:
    """
    Build a UI URL with the correct prefix and optional query parameters.

    Args:
        request: FastAPI request object
        path: The UI route path (e.g., "/auth", "/home")
        query_params: Optional dictionary of query parameters

    Returns:
        Complete URL string for the UI route
    """
    base_url = str(request.base_url).rstrip("/")
    url = f"{base_url}{UI_ROUTER_PREFIX}{path}"

    if query_params:
        query_string = urlencode(query_params, doseq=True)
        url = f"{url}?{query_string}"

    return url


def _interactive_provider(provider_id: str):
    """The provider a browser login may use, or None.

    Only interactive providers are reachable here. A Kubernetes service-account issuer verifies
    tokens exactly as an OIDC provider does but has no authorization endpoint to redirect to, so
    naming it in a login URL must be a 404 rather than a broken redirect.
    """
    for provider in config.AUTH_PROVIDERS.interactive_providers():
        if provider.id == provider_id:
            return provider
    return None


@auth_router.get(PROVIDERS, response_model=AuthProvidersResponse)
async def providers(request: Request):
    """List the providers a browser may log in with (#317's login picker reads this).

    Deliberately unauthenticated and deliberately thin: an id, a label and a login URL. It is
    reachable before anyone has logged in — that is its purpose — so it carries nothing beyond
    what a login page has to render, and nothing about how a provider is configured.
    """
    return JSONResponse(
        content={
            "providers": [
                {
                    "id": provider.id,
                    "display_name": provider.display_name or provider.id,
                    "type": provider.type,
                    "login_url": _login_path(request, f"{LOGIN}/{provider.id}"),
                }
                for provider in config.AUTH_PROVIDERS.interactive_providers()
            ]
        },
        # Unauthenticated, and the browser turns each entry into a button it will navigate to.
        # A shared cache in front of the deployment must not be able to hand one visitor's
        # response to another.
        headers={"Cache-Control": "no-store"},
    )


def _login_path(request: Request, path: str) -> str:
    """Build the login URL for a provider as a path on this deployment.

    Deliberately origin-less. The alternative — an absolute URL — has to get its origin from
    somewhere, and the only candidate available per-request is the ``Host`` header, which any
    client can set and which a proxy can forward from any client. These strings become the
    ``href`` of the sign-in button on an unauthenticated page, so an origin taken from a request
    is an origin an attacker can choose. A path is same-origin by construction and needs no
    configuration to be correct.

    ``root_path`` is included so a deployment mounted under a prefix gets a URL that resolves.
    It is dropped when it does not look like a path, because it is not always the mount:
    ``ProxyHeadersMiddleware`` also sets it from ``X-Forwarded-Prefix`` when the connecting client
    is a proxy listed in ``TRUSTED_PROXIES``. A value beginning with ``//`` would otherwise
    make this return a protocol-relative URL — ``//evil.example/login/entra`` is off-origin the
    moment a browser resolves it, which is the one thing this function promises cannot happen.
    A prefix that has to be discarded means a broken link, not a login somewhere else.
    """
    root_path = request.scope.get("root_path", "") or ""
    if not root_path.startswith("/") or root_path.startswith("//"):
        root_path = ""
    return f"{root_path.rstrip('/')}{path}"


@auth_router.get(f"{LOGIN}/{{provider_id}}", response_class=RedirectResponse, status_code=302, responses=REDIRECT_RESPONSES)
async def login_with_provider(request: Request, provider_id: str):
    """Begin a login against a named provider (#316).

    The legacy ``/login`` is this with ``default``, so redirect URIs already registered at
    customers' IdPs keep working.
    """
    provider = _interactive_provider(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Unknown identity provider")
    if provider.type == "saml":
        # SP-initiated SAML SSO (#328). Imported here: routers.saml imports this module.
        from mlflow_oidc_auth.routers.saml import begin_saml_login

        return await begin_saml_login(request, provider)
    return await _begin_login(request, provider_id)


@auth_router.get(LOGIN, response_class=RedirectResponse, status_code=302, responses=REDIRECT_RESPONSES)
async def login(request: Request):
    """The legacy login, which is the ``default`` provider's.

    ``provider_id`` is deliberately not a parameter of this handler: FastAPI would expose it as a
    *query* parameter, and `?provider_id=` would then reach the flow without passing the
    interactive-provider check that the path-scoped route applies.
    """
    return await _begin_login(request, DEFAULT_PROVIDER_ID)


async def _begin_login(request: Request, provider_id: str):
    """
    Initiate OIDC login flow.

    This endpoint redirects the user to the OIDC provider for authentication.

    Args:
        request: FastAPI request object

    Returns:
        Redirect response to OIDC provider
    """
    logger.info("Starting OIDC login flow")

    try:
        # Check if OIDC is properly configured before proceeding
        if not is_oidc_configured(provider_id):
            logger.error("OIDC is not properly configured for provider '%s'", provider_id)
            raise HTTPException(
                status_code=500,
                detail="OIDC authentication not available - configuration error",
            )

        # Capture an optional ?next= return target so the callback can return the user to where
        # they were before the session expired. Validated to be a same-origin relative path;
        # anything else is dropped silently.
        next_target = _sanitize_next(request.query_params.get("next"))

        # The CSRF state, and everything this attempt needs to remember, is a row rather than a
        # cookie key (#316). One key held one attempt, so a second tab overwrote the first and
        # whichever came back second failed a check it should have passed — and nothing recorded
        # *which* provider had been asked, which is the question RFC 9207 exists to answer.
        oauth_state = store.create_auth_state(provider_id, redirect_after_login=next_target)

        # Get redirect URI (configured or dynamic). Use a safe fallback if dynamic calculation fails
        try:
            # The default provider keeps the legacy callback path: redirect URIs already
            # registered at customers' IdPs must not break. Every other provider gets its own,
            # which is what lets the callback know who is answering before it reads anything.
            callback_path = CALLBACK if provider_id == DEFAULT_PROVIDER_ID else f"{CALLBACK}/{provider_id}"
            redirect_url = get_configured_or_dynamic_redirect_uri(
                request=request,
                callback_path=callback_path,
                configured_uri=config.OIDC_REDIRECT_URI if provider_id == DEFAULT_PROVIDER_ID else None,
            )
        except Exception as e:
            logger.warning(f"Failed to get dynamic redirect URI: {e}")
            # Fallback to base_url + callback when request.url or other internals are not available in tests
            base = str(getattr(request, "base_url", "http://localhost:8000"))
            redirect_url = base.rstrip("/") + (CALLBACK if provider_id == DEFAULT_PROVIDER_ID else f"{CALLBACK}/{provider_id}")

        logger.debug(f"OIDC redirect URL: {redirect_url}")

        # ``default`` resolves to the legacy ``oauth.oidc`` client, so a deployment that never
        # adopted the registry keeps the client it already had.
        client = get_client(provider_id) or (oauth.oidc if provider_id == DEFAULT_PROVIDER_ID else None)
        if client is None:
            logger.error("No registered OAuth client for provider '%s'", provider_id)
            raise HTTPException(status_code=500, detail="OIDC authentication not available")

        # Redirect to OIDC provider
        try:
            if not hasattr(client, "authorize_redirect"):
                logger.error("OIDC client authorize_redirect method not available")
                raise HTTPException(status_code=500, detail="OIDC authentication not available")

            # PKCE is on by default (#312). Checked here so a provider that cannot do it says so
            # in one sentence, rather than as an unexplained ``invalid_grant`` at the exchange.
            await assert_pkce_supported(client, provider_id)

            # Per-provider extras (authorize_params, a scope the provider supports). None of them can
            # be ``state`` or ``redirect_uri``: the registry refuses those names at load.
            extra_params = await authorization_request_params(client, provider_id)
            return await client.authorize_redirect(  # type: ignore
                request,
                redirect_uri=redirect_url,
                state=oauth_state,
                **extra_params,
            )
        except HTTPException:
            raise
        except PKCEUnsupportedError as e:
            # The full sentence — provider id, the methods it advertises, the variable to change
            # — goes to the log, where the operator is. ``/login`` is unauthenticated, and every
            # other failure on this route answers with a fixed string; naming an internal
            # registry id to an anonymous caller would be the one exception.
            logger.error("%s", e)
            raise HTTPException(status_code=500, detail="OIDC login is misconfigured; see the server logs")
        except Exception as e:
            logger.error(f"Failed to initiate OAuth redirect: {e}")
            raise HTTPException(status_code=500, detail="Failed to initiate OIDC login")

    except HTTPException:
        # Preserve explicit HTTPExceptions raised above
        raise
    except Exception as e:
        logger.error(f"Error initiating OIDC login: {e}")
        raise HTTPException(status_code=500, detail="Failed to initiate OIDC login")


# Everything a completed login leaves in the cookie. All of it belongs to the user who logged
# in, so all of it has to go when a different login starts in the same browser.
_LOGIN_SESSION_KEYS = ("session_id", "username", "authenticated", "refresh_token", "expires_at")


def _retire_previous_login(session) -> None:
    """Drop — and revoke — whatever login this browser was already carrying.

    Called before the token exchange, not after. ``_session_tokens_from_response`` deliberately keeps an
    existing ``refresh_token`` when the new token response carries none (many IdPs only emit one
    on the first exchange), so anything still here when the exchange runs is inherited by the
    next user: their session would then be refreshed with the previous user's grant, and would
    die when *that* user was deprovisioned rather than when they were.

    The old session is revoked outright rather than merely forgotten. Its id is leaving the
    cookie either way, so nothing the user can still reach is being taken from them — and if
    this login fails, a session belonging to whoever was here before should not survive it.
    """
    previous_session_id = session.pop("session_id", None)
    for key in _LOGIN_SESSION_KEYS:
        session.pop(key, None)

    if previous_session_id:
        try:
            store.revoke_auth_session(previous_session_id)
        except Exception as exc:  # best effort: the cookie no longer names it regardless
            logger.warning("Could not revoke the previous session on re-login: %s", exc)


def _open_server_session(username: str, provider_id: Optional[str] = None, tokens: Optional[SessionTokens] = None) -> str:
    """Open a server-side session for ``username`` and return its opaque id.

    The row's lifetime mirrors the cookie's, so a session cannot outlive the credential that
    carries it, and an unbounded cookie still yields a bounded row — one that never expires
    could never be swept.

    The provider tokens are encrypted onto the row as it is created (#367), so the session id is
    only ever placed in a cookie after its tokens are stored server-side, and no token transits
    the cookie at any point.

    Parameters:
        username: The user logging in.
        provider_id: Registry id of the provider that authenticated them.
        tokens: The provider tokens to keep with the session.

    Returns:
        The session id.
    """
    max_age = config.SESSION_COOKIE_MAX_AGE_SECONDS or DEFAULT_SESSION_LIFETIME_SECONDS
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=max_age)
    if provider_id is None and tokens is not None:
        provider_id = tokens.provider_id
    encrypted = get_token_vault().encrypt(tokens) if tokens is not None else None
    return store.create_auth_session(username, expires_at=expires_at, provider_id=provider_id, encrypted_tokens=encrypted)


# How long logout waits on the IdP — for its discovery document, or for a token revocation —
# before giving up on it. Logout is interactive and the local session is already gone by then, so
# a slow or unreachable IdP may cost the user a few seconds, never the logout itself.
IDP_LOGOUT_TIMEOUT_SECONDS = 5.0


class _RevocationRefused(Exception):
    """The IdP answered the RFC 7009 revocation request with an error status."""


async def _logout_context(request: Request, session_id: Optional[str]) -> tuple[str, Optional[SessionTokens]]:
    """The provider that opened ``session_id`` and the tokens it issued, read before revocation.

    The provider is the one the session row records, else the one recorded with its tokens, else
    ``default`` — a session from before providers were recorded belongs to the legacy client.
    Tokens recorded for a provider other than the one the row names are dropped: a credential is
    only ever offered back to the issuer that minted it. Best effort — logout never fails over
    this; anything unreadable yields ``("default", None)``, which is the pre-#367 behaviour.
    The exception is a pool or store that is unavailable: that is no answer, so it raises a retryable 503
    and the session is kept.

    Parameters:
        request: The logout request (its ``state`` may already hold the resolved session).
        session_id: The session being logged out, if any.

    Returns:
        ``(provider_id, tokens)``.
    """
    if not session_id:
        return DEFAULT_PROVIDER_ID, None
    try:
        resolved = getattr(getattr(request, "state", None), "resolved_session", None)
        if resolved is None or getattr(resolved, "session_id", session_id) != session_id:
            resolved = await resolve_session_row(session_id)
        if resolved is None:
            return DEFAULT_PROVIDER_ID, None
        tokens = get_token_vault().decrypt(getattr(resolved, "encrypted_tokens", None))
    except Exception as exc:
        # Not judged: answer a retryable 503 and keep the session, so the user can retry and the IdP
        # revocation is not silently skipped (the session is revoked only after this read).
        raise_503_if_not_judged(exc)
        logger.warning("Could not read the session's provider and tokens for logout: %s", type(exc).__name__)
        return DEFAULT_PROVIDER_ID, None
    row_provider = getattr(resolved, "provider_id", None)
    token_provider = tokens.provider_id if tokens is not None else None
    provider_id = row_provider or token_provider or DEFAULT_PROVIDER_ID
    if tokens is not None and token_provider not in (None, provider_id):
        tokens = None
    return provider_id, tokens


async def _provider_metadata(client) -> dict:
    """The provider's discovery metadata, loading it if this process has not yet, or ``{}``.

    A worker that never served this provider's login may not have fetched its discovery
    document; loading it here (bounded by ``IDP_LOGOUT_TIMEOUT_SECONDS``) is what lets that
    worker still find the end-session and revocation endpoints.
    """
    loader = getattr(client, "load_server_metadata", None)
    if callable(loader):
        try:
            loaded = await asyncio.wait_for(_maybe_await(loader()), IDP_LOGOUT_TIMEOUT_SECONDS)
            if isinstance(loaded, dict):
                return loaded
        except Exception as exc:
            logger.debug("Could not load provider metadata: %s", type(exc).__name__)
    metadata = getattr(client, "server_metadata", None)
    return metadata if isinstance(metadata, dict) else {}


def _idp_session(client, metadata: dict):
    """The HTTP session authlib's own token exchange uses for ``client``.

    Up to Authlib 1.9 the factory takes the provider's metadata; from 1.10 it takes nothing and
    reads what ``load_server_metadata`` stored on the client.
    """
    factory = client._get_oauth_client
    takes_metadata = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in inspect.signature(factory).parameters.values())
    return factory(**metadata) if takes_metadata else factory()


async def _revoke_at_revocation_endpoint(client, refresh_token: str) -> bool:
    """Send ``refresh_token`` to the provider's RFC 7009 endpoint. False when it advertises none."""
    metadata = await _provider_metadata(client)
    endpoint = metadata.get("revocation_endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        return False
    # The same authlib session factory the client's own token exchange uses, so the request
    # carries this provider's client credentials, auth method and TLS settings — and only its.
    async with _idp_session(client, metadata) as session:
        response = await session.revoke_token(endpoint, token=refresh_token, token_type_hint="refresh_token")
    status_code = getattr(response, "status_code", 200)
    if not isinstance(status_code, int) or not 200 <= status_code < 300:
        raise _RevocationRefused(f"HTTP {status_code}")
    return True


async def _revoke_refresh_token_at_idp(provider_id: str, tokens: Optional[SessionTokens], username: Optional[str]) -> None:
    """Revoke the session's refresh token at the provider that issued it (RFC 7009). Best effort.

    Without this, the ``offline_access`` grant behind ``OIDC_USE_REFRESH_TOKEN`` outlives logout:
    RP-initiated logout ends the IdP's browser session, not an offline one, so the refresh token
    would stay valid at the IdP until its offline idle timeout. The token goes only to the
    provider recorded for the session, through that provider's own client. A provider that
    advertises no ``revocation_endpoint`` is skipped silently. Any failure is logged (exception
    type only — never the token) and audited as ``auth.token_revocation_failed``; it never blocks
    the logout, whose local half has already happened.
    """
    if tokens is None or not tokens.has_refresh_token:
        return
    client = _client_for_refresh(provider_id)
    if client is None or not hasattr(client, "_get_oauth_client"):
        # The provider is no longer configured (or is not OIDC): nothing here holds the client
        # credentials to revoke with, so the grant lives until the IdP expires it. Say so.
        logger.warning("No OIDC client for provider '%s'; the session's refresh token cannot be revoked", provider_id)
        emit_audit_event(
            "auth.token_revocation_failed",
            actor=username or "<unknown>",
            detail={"provider_id": provider_id, "reason": "no_client"},
            status="denied",
        )
        return
    try:
        revoked = await asyncio.wait_for(_revoke_at_revocation_endpoint(client, tokens.refresh_token), IDP_LOGOUT_TIMEOUT_SECONDS)
    except Exception as exc:
        reason = type(exc).__name__
        logger.warning("Could not revoke the session's refresh token at provider '%s': %s", provider_id, reason)
        emit_audit_event(
            "auth.token_revocation_failed",
            actor=username or "<unknown>",
            detail={"provider_id": provider_id, "reason": reason},
            status="denied",
        )
        return
    if revoked:
        logger.debug("Revoked the session's refresh token at provider '%s'", provider_id)


def _append_query(url: str, params: dict[str, str]) -> str:
    """Append ``params`` to the query of ``url``, keeping its existing query items and its fragment (last).

    Parameters:
        url: A URL that may already carry a query string and a fragment.
        params: Query parameters to add.

    Returns:
        The URL with the parameters added to its query; ``url`` unchanged when there are none.
    """
    if not params:
        return url
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True) + list(params.items())
    return urlunsplit(parts._replace(query=urlencode(query)))


def _post_logout_redirect_enabled(provider_id: str) -> bool:
    """Whether RP-initiated logout at ``provider_id`` sends ``post_logout_redirect_uri``.

    The provider's own registry setting when it is not None, else the live global ``OIDC_POST_LOGOUT_REDIRECT``,
    uniformly for every provider (the synthesised ``default`` one carries no setting of its own).
    """
    override = getattr(config.AUTH_PROVIDERS.by_id(provider_id), "post_logout_redirect", None)
    if isinstance(override, bool):
        return override
    return config.OIDC_POST_LOGOUT_REDIRECT is not False


def _end_session_url(request: Request, endpoint: str, client_id: Optional[str], id_token: Optional[str], post_logout_redirect: bool) -> str:
    """Build an OIDC RP-Initiated Logout URL.

    Parameters:
        request: The current request, for the absolute post-logout URI.
        endpoint: The provider's ``end_session_endpoint``.
        client_id: The relying party's client id, omitted when None or empty.
        id_token: The ID token to offer as ``id_token_hint``, omitted when empty.
        post_logout_redirect: Whether to send ``post_logout_redirect_uri`` (the login page).

    Returns:
        The URL to redirect the browser to.
    """
    params: dict[str, str] = {}
    if post_logout_redirect:
        params["post_logout_redirect_uri"] = _build_ui_url(request, "/auth")
    if client_id:
        params["client_id"] = client_id
    if id_token:
        params["id_token_hint"] = id_token
    return _append_query(endpoint, params)


async def _named_provider_end_session_url(request: Request, provider_id: str, tokens: Optional[SessionTokens]) -> Optional[str]:
    """RP-initiated logout at the named OIDC provider that opened the session, or None.

    Uses that provider's own ``end_session_endpoint`` and client id, and offers its own ID token
    as ``id_token_hint``. None — local logout only — when the provider has no registered client
    (not OIDC, or no longer configured) or advertises no end-session endpoint. Never falls back to
    the default provider, which did not authenticate this session.
    """
    client = get_client(provider_id)
    if client is None:
        logger.debug("No OIDC client for provider '%s'; ending the local session only", provider_id)
        return None
    metadata = await _provider_metadata(client)
    end_session_endpoint = metadata.get("end_session_endpoint")
    if not isinstance(end_session_endpoint, str) or not end_session_endpoint:
        return None
    client_id = getattr(client, "client_id", None)
    return _end_session_url(
        request,
        end_session_endpoint,
        client_id if isinstance(client_id, str) and client_id else None,
        tokens.id_token if tokens is not None else None,
        _post_logout_redirect_enabled(provider_id),
    )


@auth_router.get(LOGOUT, response_class=RedirectResponse, status_code=302, responses=REDIRECT_RESPONSES)
async def logout(request: Request):
    """
    Handle user logout.

    This endpoint clears the user session and optionally redirects to OIDC logout.

    Args:
        request: FastAPI request object

    Returns:
        Redirect response or logout confirmation
    """
    logger.info("Processing user logout")

    try:
        # Get and clear session (using Starlette's built-in session)
        session = request.session
        # request.state is set by AuthMiddleware for an authenticated request; read it
        # defensively so logout never fails on the way out.
        username = getattr(getattr(request, "state", None), "username", None)
        session_id = session.get("session_id")
        # Read before revocation: a revoked row no longer resolves. The provider that opened the
        # session decides where RP-initiated logout and token revocation go.
        provider_id, session_tokens = await _logout_context(request, session_id)
        # Likewise the SAML NameID and SessionIndex for single logout (#329).
        from mlflow_oidc_auth.routers.saml import saml_logout_context, saml_logout_redirect

        saml_context = await saml_logout_context(request, session_id)

        if session_id:
            # Revoke the row, not just the cookie: clearing the cookie alone left the session
            # usable by anyone who had already copied it (#310).
            #
            # A failure here is not cosmetic and must not be swallowed by the handler's outer
            # ``except``: the cookie is gone from *this* browser, but the session stays live for
            # its full lifetime, and telling the user they are logged out when a copied cookie
            # still works is the worst of both. Surface it.
            #
            # Revoked *before* the cookie is cleared. Clearing first would delete the only copy
            # of the session id the browser has, so the 503 below would ask the user to retry
            # something they can no longer do: the retry would find no id, take the success
            # path, and leave the session live for its full lifetime.
            try:
                store.revoke_auth_session(session_id)
            except Exception as exc:
                logger.error("Logout could not revoke session for %s: %s", username or "<unknown>", exc)
                emit_audit_event(
                    "auth.logout_failed",
                    actor=username or "<unknown>",
                    detail={"reason": "revocation_failed"},
                    status="denied",
                )
                raise HTTPException(status_code=503, detail="Logout failed: the session could not be revoked. Please try again.")

        session.clear()

        if username:
            logger.info(f"User {username} logged out successfully")
            emit_audit_event("auth.logout", actor=username)

        if saml_context is not None:
            # SP-initiated SAML single logout (#329). Only now, with the row revoked and the
            # cookie cleared: whatever happens at the IdP — it is down, it refuses, the user
            # closes the tab — nothing live is left here. A session from a SAML provider never
            # goes to the OIDC end-session endpoint below, which belongs to another IdP.
            slo_url = saml_logout_redirect(request, *saml_context)
            return RedirectResponse(url=slo_url or _build_ui_url(request, "/auth"), status_code=302)

        # End the IdP grant too, before the browser leaves: RP-initiated logout does not end the
        # offline session a refresh token belongs to. Never raises.
        await _revoke_refresh_token_at_idp(provider_id, session_tokens, username)

        if provider_id != DEFAULT_PROVIDER_ID:
            # A named OIDC provider opened this session: log out there, or nowhere.
            logout_url = await _named_provider_end_session_url(request, provider_id, session_tokens)
            return RedirectResponse(url=logout_url or _build_ui_url(request, "/auth"), status_code=302)

        # Check if OIDC provider supports logout
        if hasattr(oauth.oidc, "server_metadata"):
            metadata = getattr(oauth.oidc, "server_metadata", {})
            end_session_endpoint = metadata.get("end_session_endpoint")

            if end_session_endpoint:
                # Redirect to the OIDC provider's logout, returning to the auth page afterwards.
                # client_id is always offered because providers such as Keycloak (>= 18) reject
                # RP-initiated logout with "Missing parameters: id_token_hint" unless either
                # id_token_hint or client_id is present. The session is already cleared, so
                # client_id is the reliable choice here. The id token, held on the (now revoked)
                # session row since #367, is offered too. With OIDC_POST_LOGOUT_REDIRECT=false the
                # post-logout URI is omitted (optional in RP-Initiated Logout 1.0) for providers
                # that cannot register one.
                logout_url = _end_session_url(
                    request,
                    end_session_endpoint,
                    config.OIDC_CLIENT_ID,  # omitted from the URL when None or empty (misconfigured server only)
                    session_tokens.id_token if session_tokens is not None else None,
                    _post_logout_redirect_enabled(DEFAULT_PROVIDER_ID),
                )
                return RedirectResponse(url=logout_url, status_code=302)

        # Default redirect to auth page using the helper function
        auth_url = _build_ui_url(request, "/auth")
        return RedirectResponse(url=auth_url, status_code=302)

    except HTTPException:
        # Revocation failure. The user must be told, not redirected to a page that implies success.
        raise
    except Exception as e:
        logger.error(f"Error during logout: {e}")
        # Still clear session even if redirect fails - redirect to auth page
        auth_url = _build_ui_url(request, "/auth")
        return RedirectResponse(url=auth_url, status_code=302)


@auth_router.get(f"{CALLBACK}/{{provider_id}}", response_class=RedirectResponse, status_code=302, responses=REDIRECT_RESPONSES)
async def callback_for_provider(request: Request, provider_id: str):
    """Complete a login that began at ``/login/{provider_id}`` (#316).

    A separate path per provider so an authorization response cannot be delivered to a provider
    it did not come from — the first thing a mix-up attack tries.
    """
    if _interactive_provider(provider_id) is None:
        raise HTTPException(status_code=404, detail="Unknown identity provider")
    return await _complete_login(request, provider_id)


@auth_router.get(CALLBACK, response_class=RedirectResponse, status_code=302, responses=REDIRECT_RESPONSES)
async def callback(request: Request):
    """The legacy callback, for a login that began at ``/login``.

    As with ``login``, the provider is not a query parameter — it comes from the path or not at
    all, so the 404 gate on the scoped route cannot be stepped around.
    """
    return await _complete_login(request, None)


async def _complete_login(request: Request, provider_id: Optional[str]):
    """
    Handle OIDC callback after authentication.

    This endpoint processes the OIDC callback, validates the token,
    and establishes a user session.

    Args:
        request: FastAPI request object

    Returns:
        Redirect response to home page or error page
    """
    logger.info("Processing OIDC callback")

    try:
        # Ensure OIDC client is registered (critical for multi-replica deployments)
        # This handles the case where callback hits a replica that hasn't registered the client yet
        if not is_oidc_configured(provider_id or DEFAULT_PROVIDER_ID):
            logger.error("OIDC is not properly configured when processing the callback for '%s'", provider_id or DEFAULT_PROVIDER_ID)
            auth_error_url = _build_ui_url(
                request,
                "/auth",
                {"error": ["OIDC authentication not available - configuration error"]},
            )
            return RedirectResponse(url=auth_error_url, status_code=302)

        # Get session (using Starlette's built-in session)
        session = request.session

        # Process OIDC callback using FastAPI-native implementation. The state check inside is
        # what makes this callback attributable to a login this browser started; nothing
        # destructive may happen before it, or an unauthenticated cross-site GET to /callback
        # would log the victim out on demand.
        username, errors = await _process_oidc_callback_fastapi(request, session, provider_id=provider_id)

        if errors:
            # Handle authentication errors
            logger.error(f"OIDC callback errors: {errors}")

            # Redirect to auth page with error parameters for frontend display
            auth_error_url = _build_ui_url(request, "/auth", {"error": errors})

            logger.debug(f"Redirecting to auth error page: {auth_error_url}")
            return RedirectResponse(url=auth_error_url, status_code=302)

        if username:
            # Successful authentication. The cookie carries an opaque session id; the row it
            # names is what can be revoked (#310). ``username`` is no longer written to the
            # cookie — authenticating from it is precisely what could not be revoked.
            # Any previous login was already retired before the exchange, so nothing in this
            # cookie belongs to anyone else by the time the new session id is written.
            # Tokens first, cookie second (#367): the row is created with this login's tokens
            # already on it, and only then does the cookie name it.
            pending_tokens = getattr(getattr(request, "state", None), "pending_session_tokens", None)
            if not isinstance(pending_tokens, SessionTokens):
                pending_tokens = None
            try:
                if pending_tokens is not None:
                    session_id = _open_server_session(username, provider_id=pending_tokens.provider_id, tokens=pending_tokens)
                else:
                    session_id = _open_server_session(username)
                session["session_id"] = session_id
            except Exception as exc:
                # The user is provisioned earlier in this callback, so this should not happen —
                # but a login that cannot open a session must fail as a login, not as a stack
                # trace. The cookie is cleared so the failure cannot leave the browser holding a
                # half-authenticated state or another user's credentials.
                logger.error("Could not open a session for %s: %s", username, exc)
                session.clear()
                return RedirectResponse(url=_build_ui_url(request, "/auth", {"error": "session_error"}), status_code=302)
            session["authenticated"] = True

            logger.info(f"User {username} authenticated successfully via OIDC")
            emit_audit_event("auth.login", actor=username, detail={"method": "oidc"})

            # Redirect to UI home page or original destination
            default_redirect = session.pop("redirect_after_login", None)
            if not default_redirect:
                if config.DEFAULT_LANDING_PAGE_IS_PERMISSIONS:
                    default_redirect = _build_ui_url(request, "/user")
                else:
                    default_redirect = str(request.base_url).rstrip("/")

            return RedirectResponse(url=default_redirect, status_code=302)
        else:
            # Authentication failed without specific errors
            logger.error("OIDC authentication failed without specific errors")
            raise HTTPException(status_code=401, detail="Authentication failed")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error in OIDC callback: {e}")
        raise HTTPException(status_code=500, detail="Internal server error during authentication")


def _session_provider_display_name(resolved) -> str:
    """Display name of the provider that opened the session, else ``OIDC_PROVIDER_DISPLAY_NAME``.

    A SAML or named-OIDC session is reported under its own provider, not the default one. A
    session from before providers were recorded, or from a provider no longer configured, falls
    back to the deployment-wide name.
    """
    provider_id = getattr(resolved, "provider_id", None)
    if isinstance(provider_id, str) and provider_id:
        try:
            provider = config.AUTH_PROVIDERS.by_id(provider_id)
        except Exception as exc:
            logger.debug("Could not look up the session's provider: %s", type(exc).__name__)
            provider = None
        display_name = getattr(provider, "display_name", None) if provider is not None else None
        if isinstance(display_name, str) and display_name:
            return display_name
    return config.OIDC_PROVIDER_DISPLAY_NAME


@auth_router.get(AUTH_STATUS, response_model=AuthStatusResponse)
async def auth_status(request: Request):
    """
    Get current authentication status.

    This endpoint returns information about the current user's authentication state.

    Args:
        request: FastAPI request object

    Returns:
        JSON response with authentication status
    """
    try:
        session = request.session
        # Resolve the opaque session id rather than reading a username from the cookie (#310).
        # A query here is fine: this is a status endpoint, not the per-request auth path.
        resolved = await resolve_session_row(session.get("session_id", ""))
        # ``resolve`` reports the active flag rather than filtering on it, so the middleware can
        # audit "deactivated" separately. Here a deactivated account is simply not authenticated
        # — reporting otherwise would render a logged-in UI that 401s on its first API call.
        username = resolved.username if resolved and resolved.is_active else None
        is_authenticated = bool(username)

        return JSONResponse(
            content={
                "authenticated": is_authenticated,
                "username": username,
                "provider": _session_provider_display_name(resolved) if is_authenticated else None,
            }
        )

    except Exception as e:
        raise_503_if_not_judged(e)  # a saturated pool or an unreachable store is a retryable 503, not a 500
        logger.error(f"Error getting auth status: {e}")
        raise HTTPException(status_code=500, detail="Failed to get authentication status")


def _is_service_account(username: str) -> bool:
    """Whether ``username`` names an existing service account."""
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST, ErrorCode

    try:
        return store.get_user_profile(username).is_service_account is True
    except MlflowException as e:
        if e.error_code == ErrorCode.Name(RESOURCE_DOES_NOT_EXIST):
            return False
        raise


#: The most workspace names one login's claim or detection plugin may bring: each is a store lookup.
MAX_LOGIN_WORKSPACES = 200


class ClaimedWorkspace(enum.Enum):
    """What :func:`_ensure_claimed_workspace` found. Only ``EXISTS``, ``CREATED`` and ``CREATED_CONCURRENTLY`` may be granted on."""

    EXISTS = "exists"
    CREATED = "created"
    #: Missing when looked up, but another login or arrival created it first. Counts against the limit.
    CREATED_CONCURRENTLY = "created concurrently"
    #: Missing, and no creation was tried.
    MISSING = "missing"
    #: Missing after a creation was tried and failed: counts against the limit like a creation.
    MISSING_AFTER_ATTEMPT = "missing after attempt"


def _ensure_claimed_workspace(
    ws_store: Any, name: str, *, may_create: bool, actor: str, username: str, source: str = "workspace claim"
) -> tuple[ClaimedWorkspace, str]:
    """Make sure the workspace a login's workspace claim names exists, creating it if it does not (WSOIDC-04).

    A name with a control character or whitespace is never looked up: it is a look-alike
    (``default\\n``) or a driver error (a NUL). Any other name is looked up as it is, so a workspace
    a custom provider holds under a name MLflow's own stores refuse is still joined. Only creation
    is limited to plain names (:func:`~mlflow_oidc_auth.utils.mlflow_workspaces.is_creatable_workspace_name`)
    and runs MLflow's create-handler checks.

    Parameters:
        ws_store: MLflow's workspace store.
        name: The workspace name from the claim or the detection plugin.
        may_create: False once this login has tried ``OIDC_WORKSPACE_AUTO_CREATE_LIMIT`` creations.
        actor: Who brought it, ``<method>:<provider id>``, for the audit event.
        username: The user whose login named it, for the audit event.
        source: Where the name came from — ``workspace claim`` or ``workspace detection plugin``.

    Returns:
        What was found, and the workspace's name as the store gives it — the one to grant on, which a
        store matching names case-insensitively may spell differently from the claim. The status is
        ``EXISTS`` when it already exists, ``CREATED_CONCURRENTLY`` when another login created it first,
        ``CREATED`` when this call created it, ``MISSING_AFTER_ATTEMPT`` when creating it failed — MLflow refused it, the
        provider cannot create workspaces, or the store failed — and ``MISSING`` when it is missing and
        no creation was tried: the name is not looked up or not created, the limit is reached, or the
        lookup failed.
    """
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import RESOURCE_ALREADY_EXISTS, RESOURCE_DOES_NOT_EXIST, ErrorCode

    from mlflow_oidc_auth.utils.mlflow_workspaces import create_workspace, is_creatable_workspace_name

    if len(name) > 255 or not name.isprintable() or any(c.isspace() for c in name):
        logger.warning("Ignoring a workspace from the %s of %s: it holds whitespace or a control character, or is too long", source, username)
        return ClaimedWorkspace.MISSING, name
    try:
        found = ws_store.get_workspace(name)
        stored = getattr(found, "name", None)
        return ClaimedWorkspace.EXISTS, stored if isinstance(stored, str) and stored else name
    except MlflowException as exc:
        if exc.error_code != ErrorCode.Name(RESOURCE_DOES_NOT_EXIST):
            logger.warning("Could not look up workspace %r from the %s: %s", name, source, exc.error_code)
            return ClaimedWorkspace.MISSING, name
    except Exception as exc:
        logger.warning("Could not look up workspace %r from the %s: %s", name, source, type(exc).__name__)
        return ClaimedWorkspace.MISSING, name

    if not is_creatable_workspace_name(name):
        logger.warning("Not creating workspace %r from the %s of %s: only 1 to 63 lowercase letters, digits and hyphens are created", name, source, username)
        return ClaimedWorkspace.MISSING, name
    if not may_create:
        logger.warning("Not creating workspace %r from the %s of %s: OIDC_WORKSPACE_AUTO_CREATE_LIMIT reached for this login", name, source, username)
        return ClaimedWorkspace.MISSING, name
    try:
        create_workspace(name, "", store=ws_store)
    except MlflowException as exc:
        if exc.error_code == ErrorCode.Name(RESOURCE_ALREADY_EXISTS):
            return ClaimedWorkspace.CREATED_CONCURRENTLY, name
        # The code says which kind of refusal; the message may echo configuration and is not logged.
        logger.warning("Failed to auto-create workspace %r from the %s: %s", name, source, exc.error_code)
        return ClaimedWorkspace.MISSING_AFTER_ATTEMPT, name
    except Exception as exc:
        # NotImplementedError: a workspace provider that cannot create workspaces.
        logger.warning("Failed to auto-create workspace %r from the %s: %s", name, source, type(exc).__name__)
        return ClaimedWorkspace.MISSING_AFTER_ATTEMPT, name
    logger.info("Auto-created workspace %r from the %s of %s", name, source, username)
    emit_audit_event_after_commit("workspace.provisioned", actor, resource_type="workspace", resource_id=name, detail={"source": source, "user": username})
    return ClaimedWorkspace.CREATED, name


def _workspace_names(value: Any, source: str) -> list[str]:
    """A workspace claim's or detection plugin's value as a list of names: one string, or a list of them."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (set, frozenset)):
        value = sorted(value, key=str)  # a stable order, so the same names fall under the limit every login
    if isinstance(value, Iterable) and not isinstance(value, (Mapping, bytes)):
        # Each name once, in order: a repeated name is looked up and granted once.
        names = list(dict.fromkeys(str(v) for v in value if v is not None and str(v)))
        if len(names) > MAX_LOGIN_WORKSPACES:
            logger.warning("The %s names %d workspaces; only the first %d are considered", source, len(names), MAX_LOGIN_WORKSPACES)
            names = names[:MAX_LOGIN_WORKSPACES]
        return names
    logger.warning("Ignoring workspaces from the %s: expected a string or a list, got %s", source, type(value).__name__)
    return []


#: :func:`_detect_login_groups` got no answer in time (a slow plugin, or every slot taken): worth retrying.
GROUP_DETECTION_UNAVAILABLE = object()


async def _detect_login_groups(access_token: Optional[str], token_response: dict) -> Optional[Any]:
    """Ask ``OIDC_GROUP_DETECTION_PLUGIN`` for a login's groups, off the event loop.

    Run as the bearer path runs it
    (:func:`~mlflow_oidc_auth.middleware.auth_middleware.run_detection_plugin`): its own daemon thread,
    a deadline, shared slots. Groups decide who may sign in, so a plugin that fails or does not finish
    in time fails the login rather than letting it go on without them.

    Parameters:
        access_token: The OAuth access token (the plugin's input).
        token_response: The full token response, for a plugin that declares a ``token_response`` parameter (#250).

    Returns:
        The normalized group names (an empty list when the plugin found none, ``None`` included: the group
        gate then refuses as usual); :data:`GROUP_DETECTION_UNAVAILABLE` when it did not finish in time or no
        slot freed up (worth retrying); None when the plugin raised.
    """
    from mlflow_oidc_auth.middleware.auth_middleware import run_detection_plugin

    plugin = config.OIDC_GROUP_DETECTION_PLUGIN
    try:
        # Normalized on the plugin's thread: a result that is a lazy iterable does its work there, not on the loop.
        ok, value = await run_detection_plugin(lambda: normalize_group_values(call_group_detection_plugin(plugin, access_token, token_response)), kind="group")
    except AuthUnavailable as unavailable:
        # The runner's own text: it names the cause (deadline, every slot taken, no thread) and carries no token.
        logger.error("Group detection plugin unavailable, the login is refused: %s", unavailable)
        return GROUP_DETECTION_UNAVAILABLE
    if not ok:
        # The type only: a plugin's message may carry the access token or a response body.
        logger.error("Group detection plugin error: %s", value)
        return None
    return value


async def _detect_login_workspaces(access_token: Optional[str]) -> list[str]:
    """Ask ``OIDC_WORKSPACE_DETECTION_PLUGIN`` for a login's workspaces, off the event loop. Never raises.

    The plugin is the operator's code and may call out over the network or hang, so it runs on its own
    daemon thread under the same deadline as the group-detection plugin
    (:func:`~mlflow_oidc_auth.middleware.auth_middleware.run_detection_plugin`), with its own budget of 8
    live calls. A plugin that raises, does not finish in time, or finds its budget full gives no
    workspaces, and the login goes on.

    Parameters:
        access_token: The OAuth access token (the plugin's input), or None: then nothing is detected.

    Returns:
        The workspace names; empty when there is no token or the plugin failed.
    """
    import importlib

    from mlflow_oidc_auth.middleware.auth_middleware import WORKSPACE_PLUGIN_SLOTS, run_detection_plugin

    if access_token is None:
        return []
    plugin = config.OIDC_WORKSPACE_DETECTION_PLUGIN
    try:
        # Read on the plugin's thread too: a result that is a lazy iterable does its work there, and fails there.
        ok, value = await run_detection_plugin(
            lambda: _workspace_names(importlib.import_module(plugin).get_user_workspaces(access_token), "workspace detection plugin"),
            kind="workspace",
            slots=WORKSPACE_PLUGIN_SLOTS,
        )
    except AuthUnavailable as unavailable:
        # The runner's own text: it names the cause (deadline, every slot taken, no thread) and carries no token.
        logger.warning("Workspace detection plugin unavailable, the login goes on without its workspaces: %s", unavailable)
        return []
    if not ok:
        # The type only: a plugin's message may carry the access token or a response body.
        logger.warning("Workspace detection plugin error: %s", value)
        return []
    return value


def _assign_login_workspaces(userinfo: dict, detected_workspaces: Optional[list[str]], username: str, *, actor: str) -> None:
    """Join a user to the workspaces their login names, creating missing ones (WSOIDC-01..04). Never raises.

    The names come from ``OIDC_WORKSPACE_DETECTION_PLUGIN`` when one is configured — and only from it,
    through ``detected_workspaces`` (:func:`_detect_login_workspaces`, run before this): a login it was
    not run for (SAML, which has no access token) gets none — else from the workspace claim
    (``OIDC_WORKSPACE_CLAIM_NAME``, or the SAML attribute of that name). The user gets nothing on a
    workspace that neither exists nor is created by this login: a grant on a missing name would take
    effect for whoever creates that workspace later.

    On the others the user is granted ``OIDC_WORKSPACE_DEFAULT_PERMISSION``, unless they already have a
    permission there from any source (#543): the grant is a user-level one, which would override a
    group's. The workspace group rules run first for a workspace this login created, so a rule's grant
    counts; where a rule covers the user on a workspace this login created and its grant is not there yet,
    the default is not written. ``NO_PERMISSIONS`` is never written: holding nothing already denies, and
    the row would only override a group grant made later. A permission that cannot be read is not taken for none: nothing is written.

    Parameters:
        userinfo: The login's claims or attributes.
        detected_workspaces: What the detection plugin returned for this login, or None when it was not run.
        username: The user signing in.
        actor: ``<method>:<provider id>``, for the audit event.
    """
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import RESOURCE_ALREADY_EXISTS, ErrorCode

    from mlflow_oidc_auth.permissions import NO_PERMISSIONS
    from mlflow_oidc_auth.store import store as ws_store
    from mlflow_oidc_auth.utils.grant_context import resolve_workspace_permission
    from mlflow_oidc_auth.workspace_rules import apply_rules_for_workspace, rule_covers

    if config.OIDC_WORKSPACE_DETECTION_PLUGIN:
        source = "workspace detection plugin"
        user_workspaces = list(detected_workspaces or [])
    else:
        source = "workspace claim"
        user_workspaces = _workspace_names(userinfo.get(config.OIDC_WORKSPACE_CLAIM_NAME, []), source)
    if not user_workspaces:
        return

    try:
        from mlflow.server.handlers import _get_workspace_store

        ws_mlflow_store = _get_workspace_store()
    except Exception as ws_store_err:
        logger.warning(
            "Cannot access MLflow's workspace store, so none of %d workspace(s) from the %s could be checked; %s was assigned to none: %s",
            len(user_workspaces),
            source,
            username,
            type(ws_store_err).__name__,
        )
        return

    attempts = 0
    skipped = 0
    for ws_name in user_workspaces:
        found, granted_name = _ensure_claimed_workspace(
            ws_mlflow_store,
            ws_name,
            may_create=attempts < config.OIDC_WORKSPACE_AUTO_CREATE_LIMIT,
            actor=actor,
            username=username,
            source=source,
        )
        if found is ClaimedWorkspace.MISSING_AFTER_ATTEMPT:
            attempts += 1
        if found in (ClaimedWorkspace.MISSING, ClaimedWorkspace.MISSING_AFTER_ATTEMPT):
            skipped += 1
            continue
        is_new = found in (ClaimedWorkspace.CREATED, ClaimedWorkspace.CREATED_CONCURRENTLY)
        if is_new:
            attempts += 1

        try:
            if is_new:
                apply_rules_for_workspace(granted_name, source=actor)
            if str(config.OIDC_WORKSPACE_DEFAULT_PERMISSION).strip().upper() == NO_PERMISSIONS.name:
                # Having no grant already denies. Storing this one would only override a later group grant.
                logger.debug("The default permission is NO_PERMISSIONS; nothing to assign to %s on workspace %r", username, granted_name)
                continue
            held, unreadable = resolve_workspace_permission(username, granted_name, warn_when_missing=False)
            if unreadable:
                logger.warning("Could not read what %s holds on workspace %r; the default permission was not assigned", username, granted_name)
                continue
            if held is not None:
                logger.debug("%s already has a permission on workspace %r; the default was not assigned", username, granted_name)
                continue
            if is_new and rule_covers(granted_name, ws_store.get_groups_for_user(username)):
                # The rule failed, or another request is still applying it: a default written now would
                # override its grant once it is there. On an existing workspace the default is written,
                # as it may be the only access the user has.
                logger.warning(
                    "A workspace group rule covers %s on workspace %r but its grant is not there; the default permission was not assigned",
                    username,
                    granted_name,
                )
                continue
            ws_store.create_workspace_permission(granted_name, username, config.OIDC_WORKSPACE_DEFAULT_PERMISSION)
            logger.info("Auto-assigned user %s to workspace %r with the configured default permission", username, granted_name)
        except MlflowException as perm_err:
            if perm_err.error_code == ErrorCode.Name(RESOURCE_ALREADY_EXISTS):
                logger.debug("Workspace permission already exists for %s in %r", username, granted_name)
            else:
                logger.warning("Could not assign %s to workspace %r: %s", username, granted_name, perm_err.error_code)
        except Exception as perm_err:
            logger.warning("Could not assign %s to workspace %r: %s", username, granted_name, type(perm_err).__name__)
    if skipped:
        logger.warning("Assigned %s to none of %d workspace(s) from the %s: they do not exist and were not created", username, skipped, source)


def _account_is_inactive(username: str) -> bool:
    """Whether ``username`` names an existing account that is deactivated.

    An account that does not exist is not inactive — the provisioning policy decides whether it
    may be created. Any other failure to read the flag counts as inactive: a login that cannot
    prove the account is enabled does not proceed.
    """
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST, ErrorCode

    try:
        user = store.get_user(username)
    except MlflowException as exc:
        if exc.error_code == ErrorCode.Name(RESOURCE_DOES_NOT_EXIST):
            return False
        logger.warning("Could not read the active flag for %s: %s", username, type(exc).__name__)
        return True
    except Exception as exc:
        logger.warning("Could not read the active flag for %s: %s", username, type(exc).__name__)
        return True
    return getattr(user, "active", True) is False


def _provision_login(
    provider,
    *,
    username: str,
    display_name: str,
    userinfo: dict[str, Any],
    user_groups: list,
    method: str = "oidc",
) -> tuple[Optional[str], list[str]]:
    """Everything a login does once the provider has proven who the user is.

    Shared by the OIDC callback and the SAML ACS (#328) so both apply one policy: the group gate,
    identity resolution (#309), the provisioning policy (#318), the identity binding, group sync
    and workspace assignment. Nothing here knows which protocol delivered the identity.

    Parameters:
        provider: The registry entry that authenticated the user.
        username: The username derived from the provider's claims or attributes.
        display_name: The display name to record.
        userinfo: Claims (OIDC) or attributes (SAML). ``sub`` is the provider's subject.
        user_groups: Group names the provider asserted.
        method: ``oidc`` or ``saml``, recorded as who wrote the user row.

    Workspaces come from the claim and are assigned here. With ``OIDC_WORKSPACE_DETECTION_PLUGIN`` set
    they are not: the plugin needs an access token and may call out over the network, so the OIDC callback
    runs it, off the event loop, only once this has admitted the login, and assigns them itself
    (:func:`_detect_login_workspaces`). A SAML login, with no access token, then gets none.

    Returns:
        ``(username, [])`` on success, ``(None, errors)`` when the login is refused.

    Raises:
        Exception: Whatever user or group management raised; the caller reports it.
    """
    import mlflow_oidc_auth.user as user_module

    errors: list[str] = []

    # Whether this provider may confer administrator rights at all, and whether these
    # claims do (#318). ``admin_source: none`` is the answer for a partner tenant whose
    # group names you do not control; the admin group name itself stays server-side.
    user_groups = normalize_group_values(user_groups)
    is_admin = admin_from_claims(provider, user_groups, config.OIDC_ADMIN_GROUP_NAME)
    admission = None if is_admin else admitting_rule(user_groups, config.OIDC_GROUP_NAME, config.OIDC_GROUP_NAME_PATTERN)
    if not is_admin and admission is None:
        errors.append("User is not allowed to login")
        return None, errors

    # Which local user this identity reaches (#309), and whether this provider may bring
    # it into existence (#318). Together these are what make a second provider safe: an
    # unknown (provider, subject) is a *new* principal, never matched to an existing
    # account by anything the token says about them, and a name already taken by another
    # identity is refused rather than claimed.
    subject = userinfo.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        if provider.id == DEFAULT_PROVIDER_ID:
            # Today's behaviour, preserved. The single-provider login has never read
            # ``sub`` — it names accounts from the configured claim fields — and a
            # provider whose userinfo omits it (non-conformant, but deployed) would
            # otherwise stop working on upgrade. There is nothing to confuse it with:
            # one provider means one identity space.
            logger.debug("No subject in userinfo for the default provider; using the derived username")
            subject = None
        else:
            logger.warning("Provider '%s' asserted no subject; refusing", provider.id)
            errors.append("This account cannot be used to sign in here")
            return None, errors

    def _providers_bound_to(name: str) -> list:
        try:
            return list(store.user_identity_repo.list_providers_for_username(name))
        except Exception as lookup_error:
            # Fail closed: an unknown binding set must not read as "bound to nobody",
            # which is what would let a provider adopt someone else's account.
            logger.warning("Could not read bound providers for %s: %s", name, lookup_error)
            return ["<unknown>"]

    if subject is None:
        # The default provider whose userinfo carries no subject — non-conformant, but
        # deployed, and it worked before. The username is the identity, as it always was.
        decision = IdentityDecision(Resolution.CREATE, reason="no subject asserted")
    else:
        decision = resolve_identity(
            provider,
            subject,
            userinfo,
            store.user_identity_repo,
            user_lookup=store.has_user,
            username=username,
        )

    outcome = apply_provisioning_policy(
        provider,
        decision,
        derived_username=username,
        user_exists=store.has_user,
        providers_bound_to=_providers_bound_to,
        providers_in_domain=lambda domain: store.user_identity_repo.providers_in_email_domain(domain),
    )
    if not outcome.allowed:
        logger.warning("Refusing login via provider '%s': %s", provider.id, outcome.reason)
        emit_audit_event(
            "auth.identity_refused",
            actor=username,
            resource_type="user",
            resource_id=username,
            detail={"provider": provider.id, "reason": outcome.reason},
            status="denied",
        )
        errors.append("This account cannot be used to sign in here")
        return None, errors

    username = outcome.username or username

    # A service account never signs in interactively: an internal one signs in with the tokens
    # issued for it, an external one with its provider's tokens (utils/service_accounts.py). A
    # person whose claims name one must not land in it.
    if _is_service_account(username):
        logger.warning("Refusing login via provider '%s': the account is a service account", provider.id)
        emit_audit_event(
            "auth.identity_refused",
            actor=username,
            resource_type="user",
            resource_id=username,
            detail={"provider": provider.id, "reason": "service account"},
            status="denied",
        )
        errors.append("This account cannot be used to sign in here")
        return None, errors

    # A deactivated account completes nothing. Checked before any write: otherwise the login
    # would refresh the row's admin flag, groups and workspaces and open a session that the
    # middleware refuses today but that would start working again the moment the directory
    # reactivates the account — reviving a credential minted while it was disabled.
    if _account_is_inactive(username):
        from mlflow_oidc_auth.middleware.auth_middleware import DENIAL_AUDIT_EVENTS, DENIAL_INACTIVE

        logger.info("Refusing login via provider '%s' for a deactivated account", provider.id)
        emit_audit_event(
            DENIAL_AUDIT_EVENTS[DENIAL_INACTIVE],
            actor=username,
            resource_type="user",
            resource_id=username,
            detail={"method": method, "provider": provider.id},
            status="denied",
        )
        errors.append("This account cannot be used to sign in here")
        return None, errors

    if outcome.create or provider.admin_source == "claims":
        # ``create_user`` updates an existing row, so this is also how administrator
        # status is *revoked*: losing the admin group has always demoted the user at
        # their next login, and a provider allowed to grant admin must be allowed to take
        # it away. A provider with ``admin_source: none`` says nothing either way, so it
        # neither promotes nor demotes.
        user_module.create_user(username=username, display_name=display_name, is_admin=is_admin, written_by=f"{method}:{provider.id}")

    # Bind the identity so the next login matches on it rather than on a claim.
    #
    # A failure here fails the login. Continuing would leave a user row with no binding,
    # so every later login for this subject would take the create path, find the name
    # taken and be refused — a permanent lockout from one transient error. It also means
    # a login racing another provider's is refused rather than quietly issued a session
    # for an account it does not own.
    if subject:
        try:
            store.user_identity_repo.link(provider.id, subject.strip(), username)
        except Exception as link_error:
            logger.error("Could not bind identity for %s at provider '%s': %s", username, provider.id, link_error)
            emit_audit_event(
                "auth.identity_bind_failed",
                actor=username,
                resource_type="user",
                resource_id=username,
                detail={"provider": provider.id},
                status="denied",
            )
            errors.append("Could not complete sign-in for this account")
            return None, errors

    groups = groups_to_apply(
        provider,
        user_groups,
        _current_groups(username),
        is_new_user=outcome.create,
    )
    if groups is not None:
        arrived = user_module.populate_groups(group_names=groups, written_by=f"{method}:{provider.id}")
        # Attributed to the provider (#360): the memberships this creates are owned by it, and an
        # authoritative sync removes only what the guard lets it — its own rows and unowned
        # ``manual`` ones everywhere, another source's only outside ``enforce``.
        user_module.update_user(username=username, group_names=groups, written_by=f"{method}:{provider.id}")
        # Groups this login created get their workspace group rules (#418). Never raises: a rule
        # failure is logged and audited, and the login goes on.
        if arrived:
            from mlflow_oidc_auth.workspace_rules import apply_rules_for_groups

            apply_rules_for_groups(arrived, source=f"{method}:{provider.id}", create_workspaces=True)

    # Workspace detection (per D-07, D-08, WSOIDC-01/02/03)
    if config.MLFLOW_ENABLE_WORKSPACES and not config.OIDC_WORKSPACE_DETECTION_PLUGIN:
        _assign_login_workspaces(userinfo, None, username, actor=f"{method}:{provider.id}")

    if admission is not None and admission.kind == BY_PATTERN:
        # A pattern admits groups nobody listed by name (#78), so say which one let this user in.
        # Recorded only once the login has succeeded, naming the account it reached.
        logger.info("Login of %s admitted by OIDC_GROUP_NAME_PATTERN %r (group %r)", username, admission.rule, admission.group)
        emit_audit_event(
            "auth.admitted_by_group_pattern",
            actor=username,
            resource_type="user",
            resource_id=username,
            detail={"provider": provider.id, "method": method, "pattern": admission.rule, "group": admission.group},
        )

    logger.info(f"User {username} successfully processed with groups: {user_groups}")
    return username, []


# Claims that describe the authentication event rather than the user. They are only meaningful in
# the signed, nonce-bound ID token, so a UserInfo response never supplies them — even when the ID
# token happens to lack one. ``sub`` is here too: it is compared, never copied.
_ID_TOKEN_ONLY_CLAIMS = frozenset(
    {
        "iss",
        "sub",
        "aud",
        "exp",
        "iat",
        "nbf",
        "nonce",
        "azp",
        "at_hash",
        "c_hash",
        "s_hash",
        "sid",
        "auth_time",
        "acr",
        "amr",
        "jti",
        "cnf",
    }
)

# Claims that only mean something together. ``email_verified`` from UserInfo next to an ``email``
# from the ID token would vouch for an address the provider may not have verified, so a pair is
# taken from UserInfo whole or not at all.
_COUPLED_CLAIMS = (("email", "email_verified"), ("phone_number", "phone_number_verified"))


def _authorization_claims() -> set[str]:
    """The claims that decide access rather than identity: the groups and workspace claims."""
    return {config.OIDC_GROUPS_ATTRIBUTE, config.OIDC_WORKSPACE_CLAIM_NAME}


def _claims_the_login_lacks(id_claims: dict[str, Any], userinfo_groups: bool = False) -> list[str]:
    """The claims this login reads that the validated ID token does not carry and UserInfo may supply.

    A claim counts as present when the login can use it as delivered: the username and display
    name when their extraction succeeds, the groups and workspace claims when the key is there at
    all. The groups and workspace claims count only when the provider opts in with
    ``userinfo_groups`` (``OIDC_USERINFO_GROUPS``) — they decide access, so by default they come
    from the ID token alone. Even then, the groups claim is only needed when no group detection
    plugin is configured, and the workspace claim only when workspaces are enabled without a
    detection plugin — those are the only paths that read them.

    Parameters:
        id_claims: The validated ID token claims.
        userinfo_groups: Whether the provider lets UserInfo supply the groups and workspace claims.

    Returns:
        Short labels of the missing claims, for logging; empty when the ID token suffices.
    """
    missing: list[str] = []
    if extract_username(id_claims)[1]:
        missing.append("username")
    if extract_display_name(id_claims)[1]:
        missing.append("display_name")
    if not userinfo_groups:
        return missing
    if not config.OIDC_GROUP_DETECTION_PLUGIN and config.OIDC_GROUPS_ATTRIBUTE not in id_claims:
        missing.append("groups")
    if config.MLFLOW_ENABLE_WORKSPACES and not config.OIDC_WORKSPACE_DETECTION_PLUGIN and config.OIDC_WORKSPACE_CLAIM_NAME not in id_claims:
        missing.append("workspace")
    return missing


def _merge_userinfo_claims(id_claims: dict[str, Any], userinfo_claims: dict[str, Any], userinfo_groups: bool = False) -> dict[str, Any]:
    """Fill the claims the ID token lacks from a UserInfo response already bound to its ``sub``.

    The ID token is signed and bound to this login attempt by its nonce, so it always wins: a
    UserInfo value is used only for a claim the ID token does not carry, never one describing the
    authentication itself (``_ID_TOKEN_ONLY_CLAIMS``), and a coupled pair only when the ID token
    carries neither half. The groups and workspace claims are taken only when the provider opts in.

    Parameters:
        id_claims: The validated ID token claims.
        userinfo_claims: The UserInfo response, whose ``sub`` the caller has checked.
        userinfo_groups: Whether the provider lets UserInfo supply the groups and workspace claims.

    Returns:
        A new dict: the ID token claims plus what UserInfo was allowed to add.
    """
    merged = dict(id_claims)
    blocked = set(_ID_TOKEN_ONLY_CLAIMS)
    if not userinfo_groups:
        blocked.update(_authorization_claims())
    for pair in _COUPLED_CLAIMS:
        if any(claim in id_claims for claim in pair):
            blocked.update(pair)
    for claim, value in userinfo_claims.items():
        if not isinstance(claim, str) or claim in blocked or claim in merged:
            continue
        merged[claim] = value
    return merged


async def _fetch_userinfo_claims(client, provider_id: str, token_response: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Call the provider's UserInfo endpoint with this login's access token.

    The request goes through the provider's own authlib client, so it uses that client's HTTP
    stack, TLS settings and timeouts. Only a plain JSON object is accepted: authlib parses the
    body as JSON, so a signed or encrypted (``application/jwt``) response fails to parse and is
    treated like any other failure rather than decoded without verification.

    The client is handed the access token alone — no refresh token, no expiry. authlib refreshes a
    token it considers about to expire (within 60 seconds) before sending the request, and would
    discard the result: with a provider that rotates refresh tokens, that spends the refresh token
    this session is about to store, and the session's first real refresh is then refused as a
    reuse. A just-issued access token that the provider rejects is simply a failed call.

    Parameters:
        client: The authlib client the authorization code was exchanged with.
        provider_id: The provider's registry id, for logging.
        token_response: The token response carrying the access token.

    Returns:
        The response claims, or None when the endpoint is not advertised or the call failed.
    """
    metadata = await _provider_metadata(client)
    endpoint = metadata.get("userinfo_endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        logger.debug("Provider '%s' advertises no userinfo_endpoint; using the ID token claims alone", provider_id)
        return None
    access_token = token_response.get("access_token")
    if not isinstance(access_token, str) or not access_token or not callable(getattr(client, "userinfo", None)):
        logger.debug("Cannot call the UserInfo endpoint of provider '%s'; using the ID token claims alone", provider_id)
        return None
    token_type = token_response.get("token_type")
    bearer_only = {"access_token": access_token, "token_type": token_type if isinstance(token_type, str) and token_type else "Bearer"}
    try:
        response = await _maybe_await(client.userinfo(token=bearer_only))
    except Exception as exc:
        logger.warning("UserInfo request to provider '%s' failed (%s); using the ID token claims alone", provider_id, type(exc).__name__)
        return None
    if not isinstance(response, dict):
        logger.warning("UserInfo response from provider '%s' is not a JSON object; using the ID token claims alone", provider_id)
        return None
    return dict(response)


async def _claims_for_login(
    client,
    provider_id: str,
    token_response: dict[str, Any],
    id_claims: dict[str, Any],
    userinfo_groups: bool = False,
) -> tuple[Optional[dict[str, Any]], bool]:
    """The claims this login uses: the ID token's, completed from UserInfo when it lacks some.

    UserInfo is consulted only when a claim the login reads is missing from the ID token and the
    provider advertises a ``userinfo_endpoint``. OpenID Connect Core 5.3.2 requires the response's
    ``sub`` to equal the ID token's; a response without one, or with another, refuses the login —
    it describes some other user. Without an ID token ``sub`` there is nothing to bind a response
    to, so UserInfo is not used at all.

    Parameters:
        client: The authlib client the authorization code was exchanged with.
        provider_id: The provider's registry id.
        token_response: The token response carrying the access token.
        id_claims: The validated ID token claims.
        userinfo_groups: Whether the provider lets UserInfo supply the groups and workspace claims.

    Returns:
        ``(claims, True)`` to proceed with ``claims``; ``(None, False)`` when the login must be refused.
    """
    missing = _claims_the_login_lacks(id_claims, userinfo_groups)
    if not missing:
        return id_claims, True

    id_subject = id_claims.get("sub")
    if not isinstance(id_subject, str) or not id_subject:
        logger.info("ID token from provider '%s' has no subject to bind a UserInfo response to; using the ID token claims alone", provider_id)
        return id_claims, True

    userinfo_claims = await _fetch_userinfo_claims(client, provider_id, token_response)
    if userinfo_claims is None:
        return id_claims, True

    if userinfo_claims.get("sub") != id_subject:
        logger.warning("UserInfo response from provider '%s' does not carry the ID token's subject; refusing the login", provider_id)
        return None, False

    logger.debug("Completed claims %s from the UserInfo endpoint of provider '%s'", missing, provider_id)
    return _merge_userinfo_claims(id_claims, userinfo_claims, userinfo_groups), True


async def _process_oidc_callback_fastapi(request: Request, session, provider_id: Optional[str] = None) -> tuple[Optional[str], list[str]]:
    """
    Process the OIDC callback logic using FastAPI-native implementation.

    Args:
        request: FastAPI request object
        session: SessionManager instance
        provider_id: The provider whose callback path this is, when it is a scoped one. The
            attempt has to have been started at the same provider.

    Returns:
        Tuple of (username, error_list)
    """
    import html

    errors = []

    # Handle OIDC error response
    error_param = request.query_params.get("error")
    error_description = request.query_params.get("error_description")
    if error_param:
        safe_desc = html.escape(error_description) if error_description else ""
        errors.append("OIDC provider error")
        if safe_desc:
            errors.append(f"{safe_desc}")
        return None, errors

    # The attempt this callback belongs to. Consuming the row *is* the CSRF check: an unknown,
    # already-used or expired state finds nothing, so a replayed authorization response — from a
    # browser history entry, a proxy log, an attacker who captured the redirect — is refused
    # rather than exchanged a second time (#316).
    state = request.query_params.get("state")
    attempt = store.consume_auth_state(state or "")
    if attempt is None:
        errors.append("Invalid state parameter")
        return None, errors

    provider = config.AUTH_PROVIDERS.by_id(attempt.provider_id)
    if provider is None:
        # The provider was reconfigured or removed while this login was in flight. Refusing is
        # the only safe answer: there is no policy left to apply to the response.
        logger.error("Login attempt named provider '%s', which is no longer configured", attempt.provider_id)
        errors.append("Identity provider is no longer configured")
        return None, errors

    # The response has to arrive at the callback belonging to the provider the attempt started
    # at. ``provider_id`` is None on the legacy unscoped path, which belongs to ``default`` — not
    # to "whoever asks". Treating None as "no opinion" would let anyone who can deliver a
    # response to the unscoped URL opt out of the path check entirely.
    expected_callback_provider = provider_id if provider_id is not None else DEFAULT_PROVIDER_ID
    if provider.id != expected_callback_provider:
        logger.error("Login attempt for provider '%s' arrived at the callback for '%s'", provider.id, expected_callback_provider)
        errors.append("Invalid state parameter")
        return None, errors

    # RFC 9207: the response must say which issuer sent it, and it must be the one this
    # transaction began with. An authorization response is otherwise unattributable — code and
    # state look identical whichever authorization server produced them — which is the whole
    # mix-up attack.
    try:
        validate_response_issuer(
            request.query_params.getlist("iss") if hasattr(request.query_params, "getlist") else request.query_params.get("iss"),
            provider.issuer,
            iss_parameter_supported=await _iss_parameter_supported(provider),
        )
    except IssuerMismatchError as exc:
        logger.error("Refusing an authorization response for provider '%s': %s", provider.id, exc)
        errors.append("Authorization response came from an unexpected issuer")
        return None, errors

    session["redirect_after_login"] = attempt.redirect_after_login or session.get("redirect_after_login")

    # A new login supersedes whatever this browser was carrying, and must not inherit any of it:
    # _session_tokens_from_response keeps a previous refresh token when the new response has none,
    # so anything left here would be inherited by the next user (#351).
    #
    # Both halves of the placement matter. After the state check, because retiring a session for
    # a callback that turned out to be forged would be a drive-by logout any page could trigger.
    # Before the exchange, because the exchange writes this login's tokens into the same cookie.
    _retire_previous_login(session)

    # Get authorization code
    code = request.query_params.get("code")
    if not code:
        errors.append("No authorization code received")
        return None, errors

    try:
        # Exchange authorization code for tokens
        try:
            exchange_client = _client_for_exchange(provider.id)
        except RuntimeError as client_error:
            logger.error("%s", client_error)
            errors.append("OIDC configuration error: OAuth client not properly initialized.")
            return None, errors

        if not hasattr(exchange_client, "authorize_access_token"):
            errors.append("OIDC configuration error: OAuth client not properly initialized.")
            return None, errors

        token_response = await _authorize_access_token_with_key_refresh(request, provider.id)

        if not token_response:
            errors.append("Failed to exchange authorization code")
            return None, errors

        # authlib puts the validated ID token's claims under ``userinfo`` — it does not call the
        # UserInfo endpoint. Those claims are the base; the endpoint only fills what they lack.
        access_token = token_response.get("access_token")
        id_claims = token_response.get("userinfo")

        if not id_claims:
            errors.append("No user information received")
            return None, errors

        userinfo, proceed = await _claims_for_login(
            exchange_client,
            provider.id,
            token_response,
            dict(id_claims),
            userinfo_groups=getattr(provider, "userinfo_groups", False) is True,
        )
        if not proceed or userinfo is None:
            errors.append("User information from the identity provider does not match the signed-in user")
            return None, errors

        # Extract user details using utility functions. The username and display name come from
        # the ID token whenever it yields them, so completing other claims from UserInfo can never
        # change which configured field — and so which account — a login resolves to.
        username, username_error = extract_username(id_claims)
        if username_error:
            username, username_error = extract_username(userinfo)
        if username_error:
            errors.append(username_error)
            return None, errors

        # A missing display name doesn't block login — fall back to the username,
        # matching the bearer-token provisioning path (auth_middleware.py).
        display_name, display_name_error = extract_display_name(id_claims)
        if display_name_error:
            display_name, display_name_error = extract_display_name(userinfo)
        if display_name_error:
            logger.debug("Falling back to username as display name for %s: %s", username, display_name_error)
            display_name = username

        # Handle user and group management
        try:
            # Use module-level config (possibly patched in tests). User management goes through
            # the mlflow_oidc_auth.user module inside _provision_login so test monkeypatches apply.

            # Get user groups. A plugin that declares a ``token_response`` parameter also
            # receives the full authlib token response (id_token, access_token, userinfo, ...);
            # a plugin written against the original single-argument signature is unaffected (#250).
            # The plugins are the operator's code and may call out or hang: each runs on its own daemon
            # thread under a deadline (as on the bearer path), never on the event loop.
            if config.OIDC_GROUP_DETECTION_PLUGIN:
                user_groups = await _detect_login_groups(access_token, token_response)
                if user_groups is GROUP_DETECTION_UNAVAILABLE:
                    errors.append("Sign-in is busy right now; please try again in a moment")
                    return None, errors
                if user_groups is None:
                    errors.append("Failed to update user/groups")
                    return None, errors
            else:
                user_groups = userinfo.get(config.OIDC_GROUPS_ATTRIBUTE, [])
            # The workspace plugin runs only for an admitted login: after _provision_login, not before.
            detect_workspaces = bool(config.MLFLOW_ENABLE_WORKSPACES and config.OIDC_WORKSPACE_DETECTION_PLUGIN)

            # A lone group arrives as a string (JumpCloud); non-string and empty entries are
            # dropped, so an unusable claim admits nobody (#78).
            user_groups = normalize_group_values(user_groups)

            logger.debug(f"User groups: {user_groups}")

            username, provision_errors = _provision_login(
                provider,
                username=username,
                display_name=display_name,
                userinfo=userinfo,
                user_groups=user_groups,
            )
            if provision_errors:
                errors.extend(provision_errors)
                return None, errors
            if detect_workspaces:
                # After the user and groups are committed: a request cancelled during this wait leaves
                # them without the plugin's workspaces until the next login, which assigns them again.
                detected = await _detect_login_workspaces(access_token)
                _assign_login_workspaces(userinfo, detected, username, actor=f"oidc:{provider.id}")

        except Exception as e:
            logger.error(f"User/group management error: {str(e)}")
            errors.append("Failed to update user/groups")
            return None, errors

        # The tokens go onto the session row when ``_complete_login`` opens it — never into the
        # cookie (#367). Held on the request until then.
        _drop_legacy_token_keys(session)
        request_state = getattr(request, "state", None)
        if request_state is not None:
            request_state.pending_session_tokens = _session_tokens_from_response(token_response, provider_id=provider.id)

        return username, []

    except Exception as e:
        logger.error(
            "OIDC token exchange error (%s.%s): %s",
            type(e).__module__,
            type(e).__name__,
            str(e),
        )
        # PKCE is on by default (#312), and a provider that silently ignored the challenge at
        # the authorization endpoint rejects the exchange here with a bare ``invalid_grant``
        # that names nothing. The pre-redirect check catches providers that *advertise* their
        # methods; this covers the ones that advertise nothing, so the log still points at the
        # one setting worth trying.
        if config.OIDC_CODE_CHALLENGE and "invalid_grant" in str(e).lower():
            logger.error(
                "The token exchange was rejected with invalid_grant while PKCE is enabled (OIDC_CODE_CHALLENGE=%s). "
                "If this provider does not support PKCE, set OIDC_CODE_CHALLENGE=none. Otherwise the usual causes are "
                "a reused authorization code, an expired code, or a redirect_uri that differs from the one registered.",
                config.OIDC_CODE_CHALLENGE,
            )
        errors.append("Failed to process authentication response")
        return None, errors
