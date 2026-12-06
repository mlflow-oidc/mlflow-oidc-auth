"""
Authentication Middleware for FastAPI.

This middleware handles authentication (verifying who the user is) and sets
user context in request state for use by downstream middleware and handlers.
Authorization (what the user can do) is handled by RBACMiddleware.
"""

import asyncio
import atexit
import base64
import contextlib
import contextvars
import hashlib
import logging
import os
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar
from typing import NamedTuple, Optional, Tuple, Union

from cachetools import TTLCache
from fastapi import Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import PERMISSION_DENIED, RESOURCE_DOES_NOT_EXIST, UNAUTHENTICATED, ErrorCode
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from mlflow_oidc_auth import auth as auth_module
from mlflow_oidc_auth import basic_auth_pool
from mlflow_oidc_auth.bounded_pool import BoundedPool, call_deadline
from mlflow_oidc_auth.inmemory_db import users_db_is_in_memory
from mlflow_oidc_auth.audit import emit_audit_event
from mlflow_oidc_auth.auth import AuthUnavailable, JwksFetchPermanent, JwksRefreshSuppressed, validate_token, validate_token_async
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.entities.auth_context import (
    AUTH_CONTEXT_KEY,
    AUTH_METHOD_BASIC,
    AUTH_METHOD_BEARER,
    AUTH_METHOD_SESSION,
    AUTH_METHOD_WORKLOAD,
    AuthContext,
)
from mlflow_oidc_auth.group_patterns import BY_PATTERN, admitting_rule, normalize_group_values
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.middleware.proxy_headers_middleware import client_address
from mlflow_oidc_auth.middleware.route_path import is_unprotected_route, routed_path
from mlflow_oidc_auth.repository.user_token import TokenCheck
from mlflow_oidc_auth.responses.client_error import (
    AUTH_UNAVAILABLE_MESSAGE,
    AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS,
    auth_unavailable_body,
    mlflow_error_body,
)
from mlflow_oidc_auth.routers._prefix import API_PATH_PREFIXES
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils.group_detection import call_group_detection_plugin
from mlflow_oidc_auth.utils.oidc_field_extraction import BEARER_TOKEN_SOURCE, extract_display_name, extract_username
from mlflow_oidc_auth.utils.service_accounts import INTERNAL_SOURCE

logger = get_logger()

# The JSON 401 body: MLflow's error shape (``error_code`` and ``message``, which the MLflow client
# reads) plus the ``detail`` key FastAPI errors carry, which earlier clients may read. It is sent
# without ``WWW-Authenticate: Basic`` on purpose: the plugin's own UI calls /api and /ajax-api from
# the browser, which would answer that header on an expired session with its native login dialog.
_AUTHENTICATION_REQUIRED = {**mlflow_error_body(UNAUTHENTICATED, "Authentication required"), "detail": "Authentication required"}
_UNAVAILABLE_MESSAGE = AUTH_UNAVAILABLE_MESSAGE
_UNAVAILABLE_RETRY_AFTER_SECONDS = AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS
_ADMIN_REQUIRED = "Administrator privileges required for this operation"

# Basic-auth verification runs on the one thread in ``basic_auth_pool``, off the event loop: one at a time,
# with a retryable 503 when its (opt-in) bound is reached. The FastAPI dependencies verify nothing (identity-only).


# The blocking database lookups of the bearer path (identity binding, provisioning, the user's
# auth facts) run here, off the event loop, in a copy of the request's context. They never write the
# ContextVars the request needs (``_WORKLOAD_BEARER``, ``_BEARER_IDENTITY``): those are set on the
# loop from what the lookups return. They add no statement to the per-request budget.


def _database_is_sqlite() -> bool:
    """Whether the plugin's database is SQLite, whose engine ignores the pool settings.

    Returns:
        True when ``OIDC_USERS_DB_URI`` names a SQLite database.
    """
    return str(getattr(config, "OIDC_USERS_DB_URI", "") or "").startswith("sqlite")


_SQLITE_FILE_POOL_CAPACITY = 5 + 10  # SQLAlchemy's default QueuePool, which a SQLite file engine gets whatever the settings say
_SQLITE_MEMORY_WORKERS = 8  # an in-memory SQLite engine keeps one connection per thread (SingletonThreadPool): nothing to run out of


def _db_pool_capacity() -> int:
    """The SQLAlchemy pool's capacity, ``size + max_overflow``, with its own defaults of 5 and 10 where a setting is 0.

    A SQLite file engine ignores both settings and always gets those defaults (15).

    Returns:
        The number of connections the process can hold at once.
    """
    if _database_is_sqlite():
        return _SQLITE_FILE_POOL_CAPACITY
    size = int(getattr(config, "DB_POOL_SIZE", 0) or 0) or 5
    overflow = int(getattr(config, "DB_POOL_MAX_OVERFLOW", 0) or 0) or 10
    return size + overflow


_AUTH_POOL_RESERVED_FOR_OTHER_THREADS = 5  # the provisioning, basic-auth lookup and verification threads
_AUTH_POOL_RESERVED_FOR_THE_REST = 5  # connections left for everything else in the process
_AUTH_POOL_COMFORTABLE_CAPACITY = 13  # below this the lookup pool falls under 3 threads; the default 15 does not warn
_SQLITE_MIN_WORKERS_BEFORE_WARNING = 3


def _auth_db_workers() -> int:
    """Threads for the auth-facts pool: at most 8, and never more than the database pool can spare.

    Each worker holds a connection while it queries. The 2 provisioning threads, the 2 basic-auth lookup threads and
    the verification thread need theirs (5), and 5 more stay free for the rest of the process, so the workers get the
    pool's capacity (``size + max_overflow``) less those 10, and at least 1. A thread without a connection waits for
    ``pool_timeout`` and then fails as a 503. A SQLite file engine ignores the settings and has the default pool of 15
    (so 5 workers); an in-memory one keeps a connection per thread and gets 8.

    Returns:
        The worker count, between 1 and 8 (5 with the default pool of 15).
    """
    if users_db_is_in_memory():
        return _SQLITE_MEMORY_WORKERS
    return max(1, min(8, _db_pool_capacity() - _AUTH_POOL_RESERVED_FOR_OTHER_THREADS - _AUTH_POOL_RESERVED_FOR_THE_REST))


def warn_if_the_database_pool_is_small() -> None:
    """Log a startup WARNING when the database pool cannot serve the auth pools and the rest of the process comfortably.

    Returns:
        None. The warning recommends raising ``OIDC_DB_POOL_SIZE`` or ``OIDC_DB_POOL_MAX_OVERFLOW``.
    """
    capacity = _db_pool_capacity()
    if _database_is_sqlite():
        # The settings do not apply: only warn if the fixed pool leaves the lookup threads short.
        small = _auth_db_workers() < _SQLITE_MIN_WORKERS_BEFORE_WARNING
    else:
        small = capacity < _AUTH_POOL_COMFORTABLE_CAPACITY
    if small:
        logger.warning(
            "The database pool (size + max overflow = %d) is small for the authentication pools (%d auth-facts workers plus %d other threads): "
            "raise OIDC_DB_POOL_SIZE or OIDC_DB_POOL_MAX_OVERFLOW so that it is at least %d, or requests may wait for a connection and fail as 503.",
            capacity,
            _auth_db_workers(),
            _AUTH_POOL_RESERVED_FOR_OTHER_THREADS,
            _AUTH_POOL_COMFORTABLE_CAPACITY,
        )


_AUTH_DB_POOL = BoundedPool(workers=_auth_db_workers(), name="mlflow-oidc-auth-db", max_queued=lambda: config.AUTH_DB_MAX_QUEUED)
# First-request provisioning waits on per-username locks (and writes), so it gets its own small pool:
# a burst of first logins for one account must not occupy the threads that read every other
# user's auth facts. Only the accounts that do not exist yet come here: every request first looks the account up on
# ``_AUTH_DB_POOL``, without a lock, so steady-state traffic never queues behind provisioning.
# Longest a request waits for first-use provisioning (a stripe lock held by a slow or hung group-detection
# plugin included) before it is answered 503; the worker itself runs on and releases its lock when done.
PROVISION_WAIT_SECONDS = 30.0
_PROVISION_POOL = BoundedPool(workers=2, name="mlflow-oidc-auth-provision", max_queued=lambda: config.AUTH_PROVISION_MAX_QUEUED)
# Accounts a first-use provisioning refused (nothing created, or bound to another identity), by (provider id, username), for
# ``NOT_PROVISIONABLE_SECONDS``: repeats are refused without a pool hop or a plugin call. Fail closed: it only delays a newly
# authorised user by up to that long. Touched on the event loop only.
NOT_PROVISIONABLE_SECONDS = 30.0


class _Refused(NamedTuple):
    """A remembered refusal of a first-use provisioning: whether the identity *would create* the account when it was decided.

    Attributes:
        creating: The ``creating`` of the decision. A refusal made while another identity owned the name (or policy
            refused to create it) is not the answer once the account is bound, or once the identity no longer creates.
    """

    creating: bool


_NOT_PROVISIONABLE: TTLCache = TTLCache(maxsize=1024, ttl=NOT_PROVISIONABLE_SECONDS)


# usernames whose account is being provisioned right now, each with an event set when it is done.
# Per username, not per stripe: an unrelated user who hashes to the same stripe is never held up. At
# most one entry per stripe exists at a time (the stripe lock is held while one is registered).
_PROVISIONING: dict = {}
_provisioning_lock = threading.Lock()


@contextlib.contextmanager
def _provisioning(username: str):
    """Mark ``username`` as mid-provisioning for the duration of the block (the caller holds its stripe).

    Parameters:
        username: The account being provisioned.

    Yields:
        Nothing; the marker is removed (and its event set) when the block ends, however it ends.
    """
    done = threading.Event()
    with _provisioning_lock:
        _PROVISIONING[username] = done
    try:
        yield
    finally:
        with _provisioning_lock:
            if _PROVISIONING.get(username) is done:
                del _PROVISIONING[username]
        done.set()


def _is_provisioning(username: str) -> bool:
    """Whether ``username`` is being provisioned right now (a row that exists may not have its groups yet).

    Parameters:
        username: The account to ask about.

    Returns:
        True while a provisioning of exactly this username is in progress.
    """
    with _provisioning_lock:
        return username in _PROVISIONING


class _NeedsProvisioning(Exception):
    """Raised by the lock-free check of the bearer path when the account has to be created first (see ``_PROVISION_POOL``)."""

    def __init__(self, account=None, exists: bool = False) -> None:
        super().__init__("account needs provisioning")
        self.account = account
        self.exists = exists  # the row is there already (being provisioned by someone else): nothing to compute for it


# Striped, so memory is bounded however many usernames appear. ONE family serializes every writer of an
# account's creation or identity binding in this process: first-use provisioning (and its link), first-use
# adoption of an unbound account, and the first binding of an external service account. No two of them
# interleave for one username, so an identity cannot adopt or bind an account another is creating. Because
# a hung group-detection plugin holds a stripe, all of them run on ``_PROVISION_POOL`` (a deadline, then
# 503), never on ``_AUTH_DB_POOL``; the already-bound steady state is read lock-free on ``_AUTH_DB_POOL``.
# Residual: the lock is per process. Two replicas (or workers) can still race on one unbound account, and
# no database constraint can express "one binder wins" (several providers may legitimately bind one
# user), so the earliest real binding is re-read after a bind and a loser unlinks itself
# (:func:`_external_binding_denial`).
_PROVISION_LOCKS = [threading.Lock() for _ in range(64)]


_STRIPE_MARGIN_SECONDS = 0.25

# The group-detection plugin is the operator's code and may hang. It never runs on a pool worker and never under a
# stripe: each call gets its own daemon thread, the request waits for it at most PROVISION_WAIT_SECONDS, and past
# that the call is abandoned (the thread runs on, harmlessly, and is counted until it ends). At most this many
# may be alive at once; beyond it a request is refused at once instead of starting another.
_PLUGIN_MAX_ALIVE = 8
_plugin_alive = 0
_plugin_alive_lock = threading.Lock()
_PLUGIN_FAILED = object()  # the plugin raised: provisioning failed (not a ruling)
_UNSET = object()  # no groups computed ahead: the claims (or an inline call) decide
_SKIPPED = object()  # no decision would read them: not computed


async def _run_group_plugin(token: str, payload) -> object:
    """Run the group-detection plugin on its own daemon thread, under a hard deadline.

    Parameters:
        token: The raw bearer token (the plugin's input).
        payload: The validated claims.

    Returns:
        The normalized group names, or :data:`_PLUGIN_FAILED` when the plugin raised.

    Raises:
        AuthUnavailable: The plugin did not finish within :data:`PROVISION_WAIT_SECONDS` (abandoned), or
            :data:`_PLUGIN_MAX_ALIVE` calls are already alive: a 503, never remembered.
    """
    global _plugin_alive
    plugin = config.OIDC_GROUP_DETECTION_PLUGIN
    with _plugin_alive_lock:
        if _plugin_alive >= _PLUGIN_MAX_ALIVE:
            _log_refusal("group_plugin_cap", "Group detection refused: %d calls are still running (a hung plugin?)" % _plugin_alive, level=logging.ERROR)
            raise AuthUnavailable("too many group-detection calls are running")
        _plugin_alive += 1
    loop = asyncio.get_running_loop()
    outcome: asyncio.Future = loop.create_future()
    context = contextvars.copy_context()

    def deliver(result) -> None:
        if not outcome.done():
            outcome.set_result(result)

    def run() -> None:
        global _plugin_alive
        try:
            result = (True, normalize_group_values(context.run(call_group_detection_plugin, plugin, token, {"access_token": token, "claims": payload})))
        except BaseException as e:  # the plugin's own failure
            result = (False, type(e).__name__)
        finally:
            with _plugin_alive_lock:
                _plugin_alive -= 1
        try:
            loop.call_soon_threadsafe(deliver, result)
        except RuntimeError:  # the loop is gone (shutdown)
            pass

    try:
        threading.Thread(target=run, name="mlflow-oidc-group-plugin", daemon=True).start()
    except BaseException as e:
        with _plugin_alive_lock:  # the thread never ran, so nothing else will give its slot back
            _plugin_alive -= 1
        if isinstance(e, Exception):
            raise AuthUnavailable("a group-detection thread could not be started") from e
        raise
    try:
        ok, value = await asyncio.wait_for(outcome, PROVISION_WAIT_SECONDS)
    except asyncio.TimeoutError:
        _log_refusal(
            "group_plugin_hung", "Group detection abandoned after %.0f seconds; the plugin call is still running" % PROVISION_WAIT_SECONDS, level=logging.ERROR
        )
        raise AuthUnavailable("group detection did not finish in time") from None
    if not ok:
        logger.warning("Failed to read groups for bearer provisioning: %s", value)
        return _PLUGIN_FAILED
    return value


_plugin_inflight: dict = {}  # (provider id, username, subject) -> the shared outcome of the call in flight; touched on the event loop only


async def _detect_groups(provider, token: str, payload, username: str, exists: bool, subject: str = "") -> object:
    """Groups for a first-use provisioning: computed once, and only when the plugin's answer can matter.

    The plugin is not called when no decision could use its answer: the account already exists (it is being
    provisioned by another request), the provider's token is not scoped by both audience and issuer, the
    provider is a Kubernetes one, or its provisioning is not ``jit``; those decisions do not read groups.
    Concurrent first requests carrying the same token for one ``(provider, username)`` share one call (and its outcome).

    Parameters:
        provider: The provider that validated the token.
        token: The raw bearer token (the plugin's input).
        payload: The validated claims.
        username: The account being provisioned.
        exists: The lock-free pass already found the row.
        subject: The token's stripped ``sub``. Calls are shared per ``(provider, username, subject, token digest)``: two
            identities that derive one username, or two different tokens, never share an outcome.

    Returns:
        The normalized group names; :data:`_UNSET` when no plugin is configured (the claims decide);
        :data:`_SKIPPED` when no decision would read them; :data:`_PLUGIN_FAILED` when the plugin raised.

    Raises:
        AuthUnavailable: The call did not finish within :data:`PROVISION_WAIT_SECONDS` (abandoned), or too many
            calls are alive: a 503, never remembered.
    """
    if not (config.OIDC_PROVISION_ON_BEARER_AUTH and config.OIDC_GROUP_DETECTION_PLUGIN):
        return _UNSET
    if (
        exists
        or provider is None
        or not (getattr(provider, "audience", None) and getattr(provider, "issuer", None))
        or getattr(provider, "type", None) == "k8s"
        or getattr(provider, "provisioning", None) != "jit"
    ):
        return _SKIPPED
    # The digest keeps two different tokens of one identity from sharing groups (a plugin may read the token); it is
    # held in memory for the life of the call, and neither it nor the token is logged.
    key = (provider.id, username, subject, hashlib.sha256(token.encode("utf-8", "replace")).hexdigest())
    shared = _plugin_inflight.get(key)
    if shared is not None:
        try:
            return await asyncio.wait_for(asyncio.shield(shared), PROVISION_WAIT_SECONDS)
        except asyncio.TimeoutError:
            if shared.done() and not shared.cancelled():
                # Python 3.11+: a TimeoutError raised by the shared call is the same class as the wait's own.
                if shared.exception() is not None:
                    raise shared.exception()
                return shared.result()
            raise AuthUnavailable("group detection did not finish in time") from None
    outcome: asyncio.Future = asyncio.get_running_loop().create_future()
    outcome.add_done_callback(lambda f: f.cancelled() or f.exception())  # never reported as unretrieved
    _plugin_inflight[key] = outcome
    try:
        result = await _run_group_plugin(token, payload)
    except BaseException as e:
        if not outcome.done():
            # A leader that was cancelled must not cancel the requests sharing its call.
            outcome.set_exception(AuthUnavailable("group detection was interrupted") if isinstance(e, asyncio.CancelledError) else e)
        raise
    else:
        outcome.set_result(result)
        return result
    finally:
        if _plugin_inflight.get(key) is outcome:
            del _plugin_inflight[key]


@contextlib.contextmanager
def _stripe(username: str):
    """Hold ``username``'s stripe of :data:`_PROVISION_LOCKS`, waiting for it only while the caller still waits.

    The wait is at most :data:`PROVISION_WAIT_SECONDS` and at most what is left of the calling request's own
    deadline (``call_deadline``, set by ``BoundedPool.run``) less a small margin; a caller that has already
    given up does not wait at all. A pool worker is therefore never parked behind a stripe for a request that is gone.

    Parameters:
        username: The account whose stripe to hold.

    Yields:
        Nothing; the stripe is released when the block ends.

    Raises:
        AuthUnavailable: The stripe was not free in time (nothing was done; the caller's request is a 503).
    """
    lock = _PROVISION_LOCKS[hash(username) % len(_PROVISION_LOCKS)]
    wait = PROVISION_WAIT_SECONDS
    deadline = call_deadline.get()
    if deadline is not None:
        # Only as long as the caller is still waiting (less a margin); once it has given up there is nothing to wait for.
        wait = max(0.0, min(wait, deadline - time.monotonic() - _STRIPE_MARGIN_SECONDS))
    if not (lock.acquire(timeout=wait) if wait > 0 else lock.acquire(blocking=False)):
        raise AuthUnavailable("another provisioning of this account did not finish in time")
    try:
        yield
    finally:
        lock.release()


_PROVISIONED, _DECLINED, _FAILED = "provisioned", "declined", "failed"  # outcomes of _maybe_provision_bearer_user


class _ProvisioningDeclined(Exception):
    """Policy declined to provision an account that ``creating=False`` does not require: a ruling worth remembering."""


class _ProvisioningUndecided(Exception):
    """Provisioning could not reach a decision (a plugin error, a failed write): refused for this request, remembered by nothing."""


class _NeedsSlowPath(Exception):
    """Raised by the lock-free pass when the decision must write an identity binding (see ``_PROVISION_POOL``)."""


# Misconfiguration or a missing schema: waiting does not fix it, so it is a 401 logged at ERROR.
# Operational errors that are routine under load: answered 503 without the ERROR line unclassified ones get.
_KNOWN_TRANSIENT_STORE_MARKERS = ("database is locked", "database table is locked", "busy")
_PERMANENT_STORE_MARKERS = (
    "password authentication failed",
    "authentication failed",
    "access denied",
    "permission denied",
    "no pg_hba.conf entry",
    "does not exist",
    "unknown database",
    "no such table",
    "unable to open database file",
    # A schema that does not match the code is a setup fault, not an outage.
    "readonly database",
    "attempt to write a readonly",
    "disk i/o error",
    "database disk image is malformed",
    "no such column",
    "has no column",
    "undefined column",
    "undefined table",
)
_TRANSIENT_MYSQL_CODES = frozenset({1040, 1053, 2002, 2003, 2006, 2013, 2055})
_PERMANENT_MYSQL_CODES = frozenset({1044, 1045, 1049, 1130, 1142, 1146})


_CHAIN_LIMIT = 6


def _error_chain(error: Optional[BaseException]):
    """``error`` and the exceptions it was raised ``from``, outermost first, at most ``_CHAIN_LIMIT`` deep.

    MLflow's managed session re-raises a database error as ``MlflowException(...) from e``; the
    classification has to look through that wrapper.

    Parameters:
        error: The exception to start from (None gives nothing).

    Returns:
        A generator of the exceptions in the chain.
    """
    seen = set()
    while error is not None and id(error) not in seen and len(seen) < _CHAIN_LIMIT:
        seen.add(id(error))
        yield error
        error = error.__cause__


def _is_store_unavailable(error: BaseException) -> bool:
    """Whether ``error``, or anything it was raised from, is the database being unreachable or too slow (see :func:`_is_unavailable_one`).

    Parameters:
        error: What the lookup raised, possibly wrapped by MLflow's managed session.

    Returns:
        True when any exception in the chain is a connection-level or timeout failure.
    """
    return any(_is_unavailable_one(e) for e in _error_chain(error))


def _is_unavailable_one(error: BaseException) -> bool:
    """Whether ``error`` is the database being unreachable or too slow, as opposed to a fault of the credential or the setup.

    Connection-level failures count: an invalidated connection, a pool or built-in timeout, an
    ``InterfaceError``, and an ``OperationalError`` the driver identifies as a connection or timeout
    problem. The driver's error class and code are preferred (PostgreSQL SQLSTATE ``08``, ``57P``,
    ``53300``; MySQL 2002, 2003, 2006, 2013, ...); text is consulted only when it gives none. A wrong
    password, a role or database that does not exist, a missing table or an unopenable SQLite file
    are not "try again shortly": they stay a 401, logged at ERROR. An operational error that is none of those
    (no code, no explicit credential or setup fault) is the database being unwell, and is transient.

    Parameters:
        error: What the verification raised.

    Returns:
        True for a connection-level or timeout failure; False for anything else.
    """
    from sqlalchemy import exc as sa_exc

    if isinstance(error, (sa_exc.InterfaceError, sa_exc.TimeoutError, TimeoutError)):
        return True
    if not isinstance(error, sa_exc.DBAPIError):
        return False
    if error.connection_invalidated:
        return True
    if not isinstance(error, sa_exc.OperationalError):
        return False
    original = getattr(error, "orig", None)
    sqlstate = getattr(original, "pgcode", None) or getattr(original, "sqlstate", None)
    if isinstance(sqlstate, str) and sqlstate:
        if sqlstate.startswith(("08", "57P")) or sqlstate in ("53300", "53400"):
            return True
        if sqlstate.startswith(("28", "3D", "42")) or sqlstate in ("42703", "42P01"):
            return False
    code = original.args[0] if original is not None and original.args and isinstance(original.args[0], int) else None
    if code in _TRANSIENT_MYSQL_CODES:
        return True
    if code in _PERMANENT_MYSQL_CODES:
        return False
    text = str(original if original is not None else error).lower()
    if any(marker in text for marker in _PERMANENT_STORE_MARKERS):
        return False
    if any(marker in text for marker in _KNOWN_TRANSIENT_STORE_MARKERS):
        return True  # known and routine (a busy SQLite file, a lock wait): a 503 with no ERROR line
    # An operational error with no code and no explicit credential or setup fault is the database
    # being unwell, not the caller being wrong: transient. Only the markers above are permanent. It is
    # logged (parameter-free) so an operator can add a marker for it, once per window.
    _log_refusal("store_unclassified", "Unrecognised database operational error treated as unavailable: %s" % _describe_error(error), level=logging.ERROR)
    return True


def _describe_error(error: BaseException) -> str:
    """A log-safe description of an auth-path failure: never the text of a database error.

    A database error's message carries the statement and its bound parameters, and on the basic-auth
    path those include what the caller typed in the username field (people paste secrets there). So a
    SQLAlchemy error is described by its type and the driver's error class and code only.

    Parameters:
        error: What the lookup raised.

    Returns:
        ``Type`` plus, for a DBAPI error, ``(DriverClass, code N)``; otherwise ``Type: message``.
    """
    from sqlalchemy import exc as sa_exc

    chain = list(_error_chain(error))
    inner = next((e for e in chain if isinstance(e, sa_exc.SQLAlchemyError)), None)
    if inner is None and len(chain) == 1:
        return f"{type(error).__name__}: {error}"
    if inner is None:
        # A wrapper (MlflowException) around something else: its text is the wrapped error's text, so not logged.
        return " <- ".join(type(e).__name__ for e in chain)
    original = getattr(inner, "orig", None)
    prefix = "".join(f"{type(e).__name__} <- " for e in chain[: chain.index(inner)])
    if original is None:
        return prefix + type(inner).__name__
    code = getattr(original, "pgcode", None) or (original.args[0] if original.args and isinstance(original.args[0], int) else None)
    return f"{prefix}{type(inner).__name__} ({type(original).__name__}{f', code {code}' if code else ''})"


def _log_traceback(message: str, error: BaseException) -> None:
    """DEBUG traceback, except for a database error whose text would carry the statement parameters.

    Parameters:
        message: The log message.
        error: The exception being handled (its traceback is attached unless it is a SQLAlchemy error).
    """
    from sqlalchemy import exc as sa_exc

    chain = list(_error_chain(error))
    if len(chain) == 1 and not isinstance(error, sa_exc.SQLAlchemyError):
        logger.debug(message, exc_info=True)  # only a lone, non-database exception: a wrapper or a database error carries the statement parameters in its text


def _is_store_fault(error: BaseException) -> bool:
    """Whether ``error`` (or what it wraps) is a database fault (a missing table, an unopenable file), not a fault of the credential.

    Parameters:
        error: What the lookup raised, possibly wrapped by MLflow's managed session.

    Returns:
        True for a SQLAlchemy ``DatabaseError`` that is not a ``DataError`` anywhere in the chain.
    """
    from sqlalchemy import exc as sa_exc

    return any(isinstance(e, sa_exc.DatabaseError) and not isinstance(e, sa_exc.DataError) for e in _error_chain(error))


def _authenticate_basic_auth_sync(username: str, password: str) -> Union[TokenCheck, bool]:
    """Resolve the lazy store and verify one basic-auth credential in a worker thread.

    Parameters:
        username: The normalised username.
        password: The presented access token (never logged).

    Returns:
        A ``TokenCheck`` (truthy only when valid) naming why a credential failed. A store without
        ``check_user_token`` answers with a plain bool through ``authenticate_user``; a failure is
        then reported with the reason ``"invalid"``.
    """
    check = getattr(store, "check_user_token", None)
    if callable(check):
        return check(username, password)
    return bool(store.authenticate_user(username, password))


def _real_store():
    """The real :class:`SqlAlchemyStore` behind the lazy proxy, or None for any other store (a test double, an older store).

    Called on a worker thread: resolving the lazy store can initialise it.

    Returns:
        The store that has the two-stage access-token check, or None.
    """
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    instance = store._get_instance() if hasattr(type(store), "_get_instance") else store
    return instance if isinstance(instance, SqlAlchemyStore) else None


def _basic_lookup_sync(username: str, password: str):
    """Stage one of a basic-auth check: the query.

    Parameters:
        username: The claimed username (lower-cased).
        password: The presented secret; used only to parse its prefix, never logged.

    Returns:
        A ``TokenCheck`` for junk, a candidate to verify, or ``RUN_UNSPLIT`` when the store cannot split the check.
    """
    real = _real_store()
    return basic_auth_pool.RUN_UNSPLIT if real is None else real.lookup_user_token(username, password)


def _basic_verify_sync(candidate, password: str):
    """Stage two of a basic-auth check: the hash verification of what stage one found.

    Parameters:
        candidate: What stage one returned.
        password: The presented secret.

    Returns:
        The ``TokenCheck`` verdict.
    """
    return _real_store().verify_user_token(candidate, password)


#: Set while authenticating when a bearer token came from a non-interactive provider (a Kubernetes
#: service account, a CI workload-identity issuer). Such a token is a workload's credential, not a
#: person signing in, so it is labelled apart from an IdP user token and may not issue access
#: tokens (issue #189).
_WORKLOAD_BEARER: ContextVar[bool] = ContextVar("mlflow_oidc_auth_workload_bearer", default=False)

#: Set while authenticating an IdP bearer token: ``(provider, subject)`` of the token, or
#: ``(_KUBERNETES_BEARER, provider)`` for a Kubernetes service-account token, which its own path
#: authorized.
#: Read by :func:`_service_account_denial` once the account is known.
_BEARER_IDENTITY: ContextVar[Optional[object]] = ContextVar("mlflow_oidc_auth_bearer_identity", default=None)
_KUBERNETES_BEARER = "kubernetes"


def _auth_method(request: Request, workload_bearer: bool = False) -> str:
    """The credential :meth:`AuthMiddleware._authenticate_user` tried, in the order it tries them."""
    auth_header = request.headers.get("authorization") or ""
    # Must stay in step with the scheme checks in ``_authenticate_user``.
    if auth_header.startswith("Basic "):
        return AUTH_METHOD_BASIC
    if auth_header.startswith("Bearer "):
        return AUTH_METHOD_WORKLOAD if workload_bearer else AUTH_METHOD_BEARER
    return AUTH_METHOD_SESSION


# Why an authenticated-looking request was turned away. Reported separately because a deleted
# account and a deactivated one are different operational events, and an operator reading the
# audit log should not have to guess which happened (issue #306).
DENIAL_UNKNOWN_USER = "unknown_user"
DENIAL_INACTIVE = "inactive"
DENIAL_LOOKUP_ERROR = "lookup_error"
DENIAL_SERVICE_ACCOUNT_SOURCE = "service_account_source"
DENIAL_BAD_CREDENTIALS = "bad_credentials"

DENIAL_AUDIT_EVENTS = {
    DENIAL_SERVICE_ACCOUNT_SOURCE: "auth.denied_service_account_source",
    DENIAL_UNKNOWN_USER: "auth.denied_unknown_user",
    DENIAL_INACTIVE: "auth.denied_inactive",
    DENIAL_LOOKUP_ERROR: "auth.denied_lookup_error",
    DENIAL_BAD_CREDENTIALS: "auth.denied_bad_credentials",
}


_refusal_log: dict = {}
_refusal_log_lock = threading.Lock()


def _log_refusal(kind: str, message: str, level: int = logging.WARNING, error_type: str = "") -> None:
    """Log a request refused as unavailable (not judged): WARNING once per window per kind, DEBUG after.

    A flood that fills a queue would otherwise write a warning per request. The first refusal of a
    window is loud; the rest are at DEBUG, and the first one of the next window says how many were
    held back.

    Parameters:
        kind: What refused (``"basic"`` or ``"bearer"``); each has its own window.
        message: The log text (no credential, no token).
        level: The level of the one loud line per window (WARNING by default).
        error_type: The class name of what refused. The window is per ``(kind, error_type)``, so a different
            cause (an identity provider outage after a queue saturation) is logged in its own right.
    """
    now = time.monotonic()
    with _refusal_log_lock:
        state = _refusal_log.setdefault((kind, error_type), {"start": None, "suppressed": 0})
        if state["start"] is None or now - state["start"] >= DENIAL_AUDIT_WINDOW_SECONDS:
            held_back = state["suppressed"]
            state.update(start=now, suppressed=0)
            loud = True
        else:
            state["suppressed"] += 1
            loud = False
            held_back = 0
    if loud:
        logger.log(level, "%s%s", message, f" ({held_back} similar refusals in the previous window logged at DEBUG)" if held_back else "")
    else:
        logger.debug("%s", message)


def _claimed_for_record(username: str, known_account: bool) -> str:
    """The claimed username as it may be logged or audited.

    It is whatever the caller typed in the username field, and people paste secrets there: a
    legacy 24-character token, a password, a secret that happens to contain ``@``. No text
    heuristic separates those from a username, so the rule is by fact, not by shape: the name is
    recorded as typed only when the store says it is a real account. Anything else is reduced to
    a length bucket. No hash and no exact length: a digest of a short or guessable string is a
    verifier anyone with the log could test candidates against.

    Parameters:
        username: The claimed, lower-cased username.
        known_account: ``TokenCheck.account_exists`` of the outcome, taken from the lookup that
            already ran (no extra query).

    Returns:
        ``username`` for a real account, otherwise ``redacted(len<16)``, ``redacted(len=16-63)`` or ``redacted(len=64+)``.
    """
    if known_account and len(username) <= 254:
        return username
    length = len(username)
    bucket = "<16" if length < 16 else "16-63" if length < 64 else "64+"
    return f"redacted(len={bucket})"


# A revoked-but-unexpired cookie keeps arriving: a browser tab left open on the SPA issues
# subresource fetches, polls and telemetry until the cookie expires, and each one is denied. One
# audit event per request would let a single stale session write thousands of identical entries,
# burying real events — and would let anyone holding such a cookie dilute the forensic record
# deliberately. So the *first* denial for a (username, reason) is recorded and repeats within the
# window are suppressed; the denial itself still happens every time and is still visible in the
# request log.
#
# Bounded as well as time-limited: a client rotating usernames must not be able to grow this
# without limit. Eviction only costs a duplicate audit entry, never a missed denial.
DENIAL_AUDIT_WINDOW_SECONDS = 60
_denial_audit_seen: TTLCache = TTLCache(maxsize=1024, ttl=DENIAL_AUDIT_WINDOW_SECONDS)
_denial_audit_lock = threading.Lock()


# Failed basic-auth credentials (#244) get their own bounded cache and a global budget. The claimed
# username is chosen by the caller, so sharing ``_denial_audit_seen`` would let someone rotating names
# evict the entries that suppress repeats of real denials (revoked sessions, deactivated users),
# and an unbounded stream of distinct names would otherwise flood the audit log.
BAD_CREDENTIALS_AUDIT_BUDGET = 30  # events per window across made-up (redacted) names
# Real accounts get a much larger budget of their own: each is one event per (account, reason) per
# window, so failing once on 30 accounts leaves room to see an attempt on the next one. Reaching
# it takes hundreds of distinct real accounts failing within a minute, and says so (a marker).
BAD_CREDENTIALS_KNOWN_AUDIT_BUDGET = 300
BAD_CREDENTIALS_SUPPRESSED_EVENT = "auth.denied_bad_credentials_suppressed"
_BAD_CREDENTIALS_SEEN_MAX = 1024
_bad_credentials_lock = threading.Lock()


def _new_bad_credentials_state() -> dict:
    """Empty rate-limit state for one class of claimed account.

    ``seen`` maps (claimed username, reason) to ``[monotonic time of the last emitted event,
    repeats suppressed since]``; it is bounded, oldest evicted first, and an entry older than the
    window is replaced by the next event, which reports its repeats. ``suppressed`` counts events
    dropped for want of budget, and ``marked`` is set once the window's "budget exceeded" marker
    has been emitted, so the loss is visible without being another flood.

    Returns:
        The empty state dict.
    """
    return {"start": None, "count": 0, "suppressed": 0, "marked": False, "seen": OrderedDict()}


# Two independent budgets. Failures for names that are real accounts are the ones an operator
# most needs to see (repeated failures against one account); failures for made-up names cost a caller
# nothing to produce, and must not be able to use up the budget that hides the former.
_bad_credentials_state = {"known": _new_bad_credentials_state(), "unknown": _new_bad_credentials_state()}


_DEDUPE_SALT = os.urandom(16)


def _dedupe_key(username: str, claimed: str, known_account: bool) -> str:
    """The key repeats are counted under: the account itself, or a per-process salted digest of a made-up name.

    The digest is only ever held in memory (never logged or audited, and unusable as a verifier
    without the process's salt); it keeps distinct made-up names apart for rate limiting even though
    what is recorded about them is only a length bucket.

    Parameters:
        username: The name as typed.
        claimed: The name as it would be recorded.
        known_account: Whether the name is a real account.

    Returns:
        ``claimed`` for a real account, otherwise ``claimed`` plus a salted digest of ``username``.
    """
    if known_account:
        return claimed
    return claimed + ":" + hashlib.blake2b(username.encode("utf-8", "replace"), key=_DEDUPE_SALT, digest_size=8).hexdigest()


def _should_audit_bad_credentials(claimed: str, reason: str, known_account: bool = False, dedupe: Optional[str] = None) -> Tuple[bool, list, int]:
    """Decide whether to write an audit event for a failed credential.

    Parameters:
        claimed: The username to record (redacted unless ``known_account``).
        reason: The ``TokenCheck`` value, or ``"invalid"``.
        known_account: The claimed name is a real account. Real accounts and everything else are
            rate-limited separately, each with its own budget and its own bounded memory.

    Returns:
        ``(emit, notices, repeats)``. ``emit`` is True for the first failure per (claimed username,
        reason) per window, within that class's budget. ``repeats`` is how many failures for that
        key were suppressed since its previous event, so a long brute force against one account
        shows its volume on the next event. ``notices`` lists ``detail`` dicts for suppression
        markers to emit: one when the budget is first exceeded in a window, and one summarising the
        count, emitted by the first failure after a window that dropped events (there is no timer).
        Without them a flood could exhaust the budget and hide a real brute force.
    """
    key = (dedupe or claimed, reason)
    now = time.monotonic()
    accounts = "known" if known_account else "unknown"
    notices: list = []
    with _bad_credentials_lock:
        window = _bad_credentials_state[accounts]
        seen = window["seen"]
        # ``start`` is None until the first failure: a fixed 0.0 would make a monotonic clock that
        # reads under 60 (a recently booted host) look as if the first window had not yet closed.
        if window["start"] is None or now - window["start"] >= DENIAL_AUDIT_WINDOW_SECONDS:
            if window["suppressed"]:
                notices.append(
                    {
                        "state": "window_closed",
                        "accounts": accounts,
                        "suppressed": window["suppressed"],
                        "budget": BAD_CREDENTIALS_KNOWN_AUDIT_BUDGET if known_account else BAD_CREDENTIALS_AUDIT_BUDGET,
                    }
                )
            window.update(start=now, count=0, suppressed=0, marked=False)
        entry = seen.get(key)
        if entry is not None and now - entry[0] < DENIAL_AUDIT_WINDOW_SECONDS:
            entry[1] += 1
            return False, notices, 0
        budget = BAD_CREDENTIALS_KNOWN_AUDIT_BUDGET if known_account else BAD_CREDENTIALS_AUDIT_BUDGET
        if window["count"] >= budget:
            window["suppressed"] += 1
            if entry is not None:
                entry[1] += 1
            if not window["marked"]:
                window["marked"] = True
                notices.append({"state": "budget_exceeded", "accounts": accounts, "budget": budget})
            return False, notices, 0
        window["count"] += 1
        repeats = entry[1] if entry is not None else 0
        seen[key] = [now, 0]
        seen.move_to_end(key)
        while len(seen) > _BAD_CREDENTIALS_SEEN_MAX:
            seen.popitem(last=False)
        return True, notices, repeats


def _should_audit_denial(username: str, reason: str) -> bool:
    """Whether this denial is the first of its kind within the window.

    Thread-safe: several ASGI worker threads can be denying the same stale session at once, and
    ``TTLCache`` is not itself synchronised.
    """
    key = (username, reason)
    with _denial_audit_lock:
        if key in _denial_audit_seen:
            return False
        _denial_audit_seen[key] = True
        return True


def normalize_workspace_header(raw_workspace: Optional[str]) -> Optional[str]:
    """Normalize the X-MLFLOW-WORKSPACE header the way MLflow itself does.

    MLflow's ``_normalize_workspace`` strips the value and treats an empty result as absent,
    then resolves an absent workspace to the default one. The auth layer must agree exactly:
    if it derived a different name than the tracking layer stores into, permissions would be
    checked against one workspace while the resource landed in another.

    Returns the trimmed name, or None when the header is missing, empty, or whitespace-only.
    """
    if not raw_workspace:
        return None
    return raw_workspace.strip() or None


def _bearer_identity_is_trivial() -> bool:
    """Whether bearer identity needs no lookup: a single provider is one identity space, so the claims name the user.

    Returns:
        True when at most one provider is configured. The one place this is decided.
    """
    return len(config.AUTH_PROVIDERS.providers) <= 1


def _bearer_identity(provider, payload, username: str, slow: bool = True) -> Tuple[Optional[str], bool]:
    """The local user a bearer token may act as, or None to refuse it.

    With a single provider in the registry there is one identity space, and the username the claims
    produce is the user — as it always was, at no cost. With more than one — of any type, since a
    SAML login binds identities too — a token is held to what interactive login decides for the
    same provider (``routers/auth.py``, issue #309): the identity ``(provider, sub)`` decides, a
    bound identity reaches only its own user, and a name another provider's identity owns is
    refused — so a provider cannot reach an account by asserting its email or username. Read-only:
    unlike login it binds nothing (provisioning on first bearer authentication binds the account it
    creates). Fails closed.

    Parameters:
        provider: The provider that validated the token, or None if it could not be identified.
        payload: The validated claims.
        username: The username the configured claim fields produce.
        slow: False on the lock-free pass (``_AUTH_DB_POOL``), which raises :class:`_NeedsSlowPath`
            instead of writing a binding; True where writing is allowed (``_PROVISION_POOL``).

    Raises:
        _NeedsSlowPath: ``slow`` is False and the decision is to adopt an unbound account.
        AuthUnavailable: The user store could not be read.

    Returns:
        ``(username, creating)``: the username to authenticate as, or None when the token must be
        refused; and whether that is a user the identity would *create* — the caller accepts such
        a token only once the account exists and is bound to this identity
        (:func:`_bound_to_identity`).
    """
    from mlflow_oidc_auth.utils.bearer_identity_cache import bearer_identity_cache

    if _bearer_identity_is_trivial():
        return username, False
    if provider is None:
        logger.warning("Refusing a bearer token: the provider that validated it could not be identified")
        return None, False

    subject = payload.get("sub")
    subject = subject.strip() if isinstance(subject, str) else ""
    key = "\x1f".join((provider.id, subject, username, str(payload.get("email")), str(payload.get("email_verified") is True)))
    cache = bearer_identity_cache()
    cached = cache.get(key)
    if cached is not None:
        return cached or None, False
    resolved, creating = _resolve_bearer_identity(provider, subject, payload, username, slow)
    if not creating:
        if resolved is None and _is_provisioning(username):
            # Never remember a refusal decided while the account is being created: the row may be half made.
            if not slow:
                raise _NeedsSlowPath()
        else:
            cache.set(key, resolved or "")
    return resolved, creating


def _raise_if_store_unavailable(error: BaseException) -> None:
    """Turn a store outage into :class:`AuthUnavailable` (a 503, nothing remembered); any other error is left to the caller's fail-closed handling.

    Parameters:
        error: The exception being handled.

    Raises:
        AuthUnavailable: ``error`` (unwrapped) is a store outage.
    """
    if _is_store_unavailable(error):
        raise AuthUnavailable("the user store is unavailable") from error


def _unbound_person(username: str) -> bool:
    """Whether ``username`` is an existing, active, non-admin person's account no identity is bound to.

    The identity migration's placeholder (``default`` with the username as its subject) is not a
    binding. A service account never counts: how it signs in is its own setting
    (:func:`_service_account_denial`).
    """
    try:
        profile = store.get_user_profile(username)
        if getattr(profile, "is_service_account", False) or getattr(profile, "is_admin", False) or not getattr(profile, "active", True):
            return False
        return not store.user_identity_repo.has_real_binding(username)
    except Exception as e:
        _raise_if_store_unavailable(e)
        return False


def _adoptable_by(provider, username: str) -> bool:
    """Whether a provider with ``bearer_adopts_unbound_accounts`` may adopt ``username``.

    Only an account no identity has ever been recorded for — not even the identity migration's
    placeholder, so a person from before identities were recorded is not adoptable; an administrator
    who means it removes the placeholder first (``DELETE /users/{username}/identities``) — and only
    where the email-domain rule lets this provider create the account: never in a domain other
    providers' accounts own, unless listed in its ``allowed_email_domains``. Never while the account
    is being provisioned (:func:`_is_provisioning`): it has no binding yet, but is about to.

    Raises:
        AuthUnavailable: The user store could not be read (not a decision).
    """
    from mlflow_oidc_auth.provisioning_policy import _squats_a_domain

    if _is_provisioning(username):
        return False
    if not _unbound_person(username):
        return False
    try:
        if store.user_identity_repo.list_identities_for_username(username):
            return False
        owners = lambda domain: store.user_identity_repo.providers_in_email_domain(domain, exclude_username=username)  # noqa: E731
        return _squats_a_domain(provider, username, owners) is None
    except Exception as e:
        _raise_if_store_unavailable(e)
        return False


def _is_service_account(username: str) -> bool:
    """Whether ``username`` is a service account.

    Raises:
        AuthUnavailable: The user store could not be read.
    """
    try:
        return bool(getattr(store.get_user_profile(username), "is_service_account", False))
    except Exception as e:
        _raise_if_store_unavailable(e)
        return False


def _service_account_denial(
    username: str, is_service_account: bool, source: Optional[str], method: str, bearer_identity, is_admin: bool = False, slow: bool = True
) -> str:
    """Why a service account may not use this credential, or ``""`` when it may.

    A service account signs in one way only (``users.service_account_source``):

    * ``internal`` — with access tokens this plugin issues (basic auth); no IdP token reaches it,
      whatever username it claims;
    * a provider id — with that provider's tokens only, and only for the subject bound to it; the
      first token from that provider binds its subject when none is bound yet. Its lifecycle lives
      in the IdP, so access tokens this plugin issued do not work for it.

    A Kubernetes service account's token was authorized on its own path (namespace allowlist) and
    is not judged again here. A person's account is never judged here.

    Parameters:
        username: The authenticated account.
        is_service_account: Whether it is a service account.
        source: Its ``service_account_source``.
        method: The credential (``AUTH_METHOD_*``).
        bearer_identity: :data:`_BEARER_IDENTITY` for this request.
        is_admin: Whether the account is an administrator: one is never bound by a first token.
        slow: False on the lock-free pass, which raises :class:`_NeedsSlowPath` rather than bind a first subject.

    Returns:
        The reason the account is refused, or ``""`` when it may use the credential.

    Raises:
        _NeedsSlowPath: ``slow`` is False and an external account has no subject bound yet.
        AuthUnavailable: The user store could not be read.
    """
    if not is_service_account:
        return ""
    recorded = source
    source = source or INTERNAL_SOURCE
    if method == AUTH_METHOD_BASIC:
        return "" if source == INTERNAL_SOURCE else "an external service account signs in with its identity provider's tokens only"
    if method not in (AUTH_METHOD_BEARER, AUTH_METHOD_WORKLOAD):
        return "a service account does not sign in interactively"
    if isinstance(bearer_identity, tuple) and bearer_identity[0] == _KUBERNETES_BEARER:
        # Authorized on its own path (namespace allowlist), and only for the accounts its own
        # cluster provider created: a second cluster allowing the same namespace, or an account an
        # administrator has re-pointed, is refused.
        from mlflow_oidc_auth.utils.service_accounts import KUBERNETES_SOURCE

        cluster = bearer_identity[1]
        # No source recorded: a Kubernetes account a replica on an older release created during a
        # rolling upgrade — reached on this path only for a Kubernetes-derived username.
        if recorded is None:
            return ""
        return (
            ""
            if source in (KUBERNETES_SOURCE, getattr(cluster, "id", None))
            else f"this service account does not sign in through '{getattr(cluster, 'id', '?')}'"
        )
    if not isinstance(bearer_identity, tuple) or source == INTERNAL_SOURCE:
        return "an internal service account signs in with access tokens issued for it only"
    provider, subject = bearer_identity
    if provider is None:
        return "the provider that validated the token could not be identified"
    if source != provider.id:
        return f"this service account signs in through provider '{source}' only"
    if not subject:
        return "the token asserts no subject"
    try:
        return _external_binding_denial(username, provider, subject, is_admin, slow)
    except (_NeedsSlowPath, AuthUnavailable):
        raise
    except Exception as e:
        _raise_if_store_unavailable(e)
        # Fail closed: a binding that cannot be read or written is no binding.
        logger.warning("Could not check the binding of service account %s: %s", username, type(e).__name__)
        return "the service account's binding could not be checked"


def _external_binding_denial(username: str, provider, subject: str, is_admin: bool, slow: bool = True) -> str:
    """The subject check of :func:`_service_account_denial` for an external service account.

    Parameters:
        username: The service account.
        provider: The provider that validated the token.
        subject: The token's subject.
        is_admin: Whether the account is an administrator.
        slow: False on the lock-free pass: binding a first subject raises :class:`_NeedsSlowPath`.

    Returns:
        The reason the token's subject may not use the account, or ``""`` when it may.

    Raises:
        _NeedsSlowPath: ``slow`` is False and no subject is bound yet.
    """
    from mlflow_oidc_auth.utils.bearer_identity_cache import bearer_identity_cache

    cache = bearer_identity_cache()
    key = "\x1fsa\x1f".join((provider.id, subject, username))
    if cache.get(key):
        return ""
    refusal = "this service account is bound to another subject of its provider"

    def decide(identities):
        """``""`` (bound to this subject) or a refusal when the identities already decide; None when the first token binds."""
        # The identity migration's placeholder (default, username) is not a subject binding.
        subjects = [s for p, s in identities if p == provider.id and not (p == "default" and s == username)]
        if subjects:
            return "" if subject in subjects else refusal
        if is_admin:
            # An administrator account is bound when created; whoever could mint a token naming
            # it first must not get to choose its subject.
            return "an external administrator service account has no subject bound"
        if provider.id == "default" and ("default", username) in identities:
            # Only the migration's placeholder stands for the ``default`` provider: it binds the account to the
            # subject equal to its own name and to nothing else (``link`` would have written nothing new).
            return "" if subject == username else "this service account has only a migrated identity; an administrator must bind its subject"
        return None

    decided = decide(list(store.user_identity_repo.list_identities_for_username(username)))
    if decided is None:
        # The slow path, once per account: serialized per username on the stripe provisioning uses, so
        # two first tokens with different subjects cannot both bind. The bound steady state above
        # never gets here and takes no lock.
        if not slow:
            raise _NeedsSlowPath()
        with _stripe(username):
            before = list(store.user_identity_repo.list_identities_for_username(username))
            decided = decide(before)
            if decided is None:
                # The first token from its provider binds the account to that subject.
                store.user_identity_repo.link(provider.id, subject, username, allow_additional_provider=True)
                # Still checked afterwards: another replica is not behind this lock, and the earliest binding wins.
                after = list(store.user_identity_repo.list_identities_for_username(username))
                bound = [s for p, s in after if p == provider.id]
                if not bound:
                    return "the service account's binding could not be checked"
                if bound[0] != subject:
                    store.user_identity_repo.unlink(provider.id, subject, username)
                    return refusal
                if (provider.id, subject) in after and (provider.id, subject) not in before:  # audited only when a row was written
                    emit_audit_event(
                        "auth.identity_adopted",
                        actor=username,
                        resource_type="user",
                        resource_id=username,
                        detail={"provider": provider.id, "method": "bearer"},
                    )
            elif decided:
                return decided
    elif decided:
        return decided
    cache.set(key, "1")
    return ""


class _BindingUnreadable(Exception):
    """The identity binding could not be read for a reason that is not an outage; the caller logs it once and refuses the token."""


def _bound_to_identity(provider, payload, username: str) -> bool:
    """Whether the token's identity is now bound to ``username``.

    Checked after provisioning for a token whose identity would create its user: only an account
    this identity owns is accepted. Without provisioning nothing creates it, so the token is refused
    (the user would not exist anyway); with it, a failed bind — or another identity claiming the
    name in between — is refused rather than served.
    """
    from mlflow_oidc_auth.provider_registry import DEFAULT_PROVIDER_ID

    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        # Only the deployment's own provider gets here without a subject; it names accounts by
        # the configured claim fields, as it always did.
        return provider.id == DEFAULT_PROVIDER_ID
    try:
        return store.user_identity_repo.get_username_by_identity(provider.id, subject.strip()) == username
    except Exception as e:
        # A binding that cannot be read is not a decision about this identity: it must neither read as a
        # refusal that gets remembered nor be answered as one. An outage is a retryable 503; anything else
        # propagates and is refused by the caller's generic handler (nothing is granted, nothing remembered).
        if _is_store_unavailable(e):
            raise AuthUnavailable("the identity binding could not be read") from e
        raise _BindingUnreadable(f"provider '{provider.id}'") from e  # logged once, by the caller that refuses the token


def _resolve_bearer_identity(provider, subject: str, payload, username: str, slow: bool = True) -> Tuple[Optional[str], bool]:
    """The uncached decision behind :func:`_bearer_identity`.

    Adopting an unbound account is the one write here. It runs under the per-username stripe every
    binder shares (:data:`_PROVISION_LOCKS`), re-checks inside it that no identity is bound and
    nobody is provisioning the account, then links, so of two identities racing for one account
    exactly one binds it and the other is refused. Across processes the same race is not
    serialized (see :data:`_PROVISION_LOCKS`).

    Parameters:
        provider: The provider that validated the token.
        subject: The token's stripped ``sub`` (possibly empty).
        payload: The validated claims.
        username: The username the claims produce.
        slow: False on the lock-free pass: adopting then raises :class:`_NeedsSlowPath`.

    Raises:
        _NeedsSlowPath: ``slow`` is False and the decision is to adopt an account.
        AuthUnavailable: The user store could not be read.

    Returns:
        ``(username or None, creating)``. A decision to reach an existing user, and a refusal, are
        cached by the caller. One that would *create* a user is not: until the account exists the
        name is free, and once another identity claims it the answer must change at once.
    """
    from mlflow_oidc_auth.identity_resolution import IdentityDecision, Resolution, resolve_identity
    from mlflow_oidc_auth.provider_registry import DEFAULT_PROVIDER_ID
    from mlflow_oidc_auth.provisioning_policy import apply_provisioning_policy

    try:
        if _is_provisioning(username):
            # A row seen now may be half created (no binding yet): decide only once its provisioning is over,
            # under the stripe it holds, never from this moment's state.
            if not slow:
                raise _NeedsSlowPath()
            with _stripe(username):
                pass
        if not subject:
            if provider.id != DEFAULT_PROVIDER_ID:
                logger.warning("Refusing a bearer token from provider '%s': it asserts no subject", provider.id)
                return None, False
            # As on login: the deployment's own provider without a subject names accounts by the
            # configured claim fields, as it always did.
            decision = IdentityDecision(Resolution.CREATE, reason="no subject asserted")
        else:
            decision = resolve_identity(provider, subject, payload, store.user_identity_repo, user_lookup=store.has_user, username=username)

        def providers_bound_to(name: str) -> list:
            try:
                return list(store.user_identity_repo.list_providers_for_username(name))
            except Exception as e:
                _raise_if_store_unavailable(e)
                # An unknown binding set must not read as "bound to nobody".
                return ["<unknown>"]

        if decision.resolution is not Resolution.MATCHED and provider.id != DEFAULT_PROVIDER_ID and store.has_user(username):
            # An existing account this identity is not bound to... unless it was bound since the decision above
            # (the same identity racing itself): then the binding is its own and the decision is stale.
            if subject and store.user_identity_repo.get_username_by_identity(provider.id, subject) == username:
                return username, False
            if _is_service_account(username):
                # A service account's own setting decides, once the request is authenticated
                # (_service_account_denial): which provider and subject it accepts.
                return username, False
            # (Not over a refusal: an email-bound provider's domain policy still decides.)
            adoptable = decision.resolution is Resolution.CREATE and getattr(provider, "bearer_adopts_unbound_accounts", False)
            # An account being provisioned right now is about to be bound by whoever creates it: wait for that
            # (under the lock below) rather than judge it unadoptable from a moment's state.
            if adoptable and (_is_provisioning(username) or _adoptable_by(provider, username)):
                if not slow:
                    raise _NeedsSlowPath()  # a write (or a wait for one): not on the lock-free pool, and not cached
                # The provider opted in: bind the account to this identity on first use (for one
                # its bearer provisioning created before identities were bound), so afterwards
                # only this identity reaches it. Serialized per username, and checked again inside the
                # lock: of two identities racing for one unbound account exactly one binds it. An
                # account already bound never gets here, so the bound steady state takes no lock.
                with _stripe(username):
                    if store.user_identity_repo.get_username_by_identity(provider.id, subject) == username:
                        return username, False  # our own binding, made by this identity's other request
                    if not _adoptable_by(provider, username):
                        logger.warning("Refusing a bearer token from provider '%s': the account was bound to another identity first", provider.id)
                        return None, False  # a genuine decision: cached by the caller
                    store.user_identity_repo.link(provider.id, subject, username, allow_additional_provider=True)
                logger.info("Bound an unbound account to provider '%s' on its first bearer use", provider.id)
                emit_audit_event(
                    "auth.identity_adopted", actor=username, resource_type="user", resource_id=username, detail={"provider": provider.id, "method": "bearer"}
                )
                return username, False
        outcome = apply_provisioning_policy(
            provider,
            decision,
            derived_username=username,
            user_exists=store.has_user,
            providers_bound_to=providers_bound_to,
            providers_in_domain=lambda domain: store.user_identity_repo.providers_in_email_domain(domain),
        )
    except (_NeedsSlowPath, AuthUnavailable):
        raise
    except Exception as e:
        _raise_if_store_unavailable(e)
        logger.warning("Refusing a bearer token from provider '%s': identity could not be resolved (%s)", provider.id, type(e).__name__)
        # Not cached: a transient failure must not refuse the identity for a whole TTL.
        return None, True
    if not outcome.allowed:
        logger.warning("Refusing a bearer token from provider '%s': %s", provider.id, outcome.reason)
        emit_audit_event(
            "auth.identity_refused",
            actor=username,
            resource_type="user",
            resource_id=username,
            detail={"provider": provider.id, "reason": outcome.reason, "method": "bearer"},
            status="denied",
        )
        return None, False
    return outcome.username or username, bool(outcome.create)


class AuthMiddleware(BaseHTTPMiddleware):
    """
    FastAPI middleware for user authentication.

    This middleware:
    1. Checks if a route requires authentication
    2. Attempts to authenticate the user via various methods
    3. Sets user context in request.state for downstream use
    4. Redirects unauthenticated users to login for protected routes
    """

    def __init__(self, app: ASGIApp):
        super().__init__(app)

    def _is_unprotected_route(self, path: str) -> bool:
        """
        Check if the route is unprotected and doesn't require authentication.

        Args:
            path: Routed path (``routed_path(request.scope)``), not the raw request path

        Returns:
            True if the route is unprotected, False otherwise
        """
        return is_unprotected_route(path)

    async def _authenticate_basic_auth(self, auth_header: str, client: Optional[str] = None) -> Tuple[bool, Optional[str], str]:
        """
        Authenticate using basic auth.

        Args:
            auth_header: Authorization header value
            client: Address of the caller, recorded in the audit event of a failed credential

        Returns:
            Tuple of (success, username, error_message)
        """
        try:
            encoded_credentials = auth_header.split(" ", 1)[1]
            decoded_credentials = base64.b64decode(encoded_credentials).decode("utf-8")
            username, password = decoded_credentials.split(":", 1)
        except Exception as e:  # a malformed header is a plain 401
            logger.warning("Basic auth error: %s", type(e).__name__)  # type only: the header holds the credential
            return False, None, "Invalid basic auth format"

        try:
            # Store initialization, SQLAlchemy, and password verification are synchronous. Keep
            # them off the ASGI event loop; the dedicated executor preserves the previous
            # one-verification-per-process bound.
            outcome = await basic_auth_pool.verify_basic_credential_staged(
                _basic_lookup_sync, _basic_verify_sync, _authenticate_basic_auth_sync, username.lower(), password
            )
        except AuthUnavailable as e:
            # The verification queue is full: the credential was not judged. Retryable, not a 401.
            _log_refusal("basic", "Basic auth could not be judged: %s: %s" % (type(e).__name__, e), error_type=type(e).__name__)
            return False, None, _UNAVAILABLE_MESSAGE
        except Exception as e:
            if not _is_store_unavailable(e):
                # Anything else (a NUL byte in the secret, a malformed stored hash, a missing table)
                # is what it always was: the credential does not authenticate. A store fault that is
                # not a connection problem is an operator's to fix, so it is logged at ERROR.
                level = logging.ERROR if _is_store_fault(e) else logging.WARNING
                _log_refusal("basic_error", "Basic auth error: %s" % _describe_error(e), level=level, error_type=type(e).__name__)
                _log_traceback("Basic auth error traceback", e)
                return False, None, "Invalid basic auth format"
            # The store could not answer (database down, lock timeout...): the credential was not
            # judged, so this is not a credential failure. Retryable 503, audited as unavailable.
            _log_refusal("basic", "Basic auth could not be verified, store error: %s" % type(e).__name__, error_type=type(e).__name__)
            try:
                if _should_audit_denial("-", "basic_store_unavailable"):
                    emit_audit_event(
                        "auth.unavailable_basic_store",
                        actor="anonymous",
                        resource_type="user",
                        detail={"method": AUTH_METHOD_BASIC, "error_type": type(e).__name__, **({"client": client} if client else {})},
                        status="denied",
                    )
            except Exception as audit_error:
                logger.debug("Recording the store error failed: %s", type(audit_error).__name__)
            return False, None, _UNAVAILABLE_MESSAGE

        if outcome:
            logger.debug(f"User {username} authenticated via basic auth")
            return True, username.lower(), ""
        try:
            self._record_bad_credentials(username.lower(), outcome, client)
        except Exception as audit_error:  # an audit failure must never change the answer
            logger.debug("Recording failed basic-auth credentials failed: %s", type(audit_error).__name__)
        # The same generic answer whatever the reason: telling "no such token" from
        # "wrong secret" from "expired" would tell a caller which accounts exist.
        return False, None, "Invalid basic auth credentials"

    @staticmethod
    def _record_bad_credentials(username: str, outcome: object, client: Optional[str] = None) -> None:
        """Log and (rate-limited) audit a rejected basic-auth credential, with the reason.

        Operator-only: the reason is never part of the response. The presented secret is never
        logged. ``username`` is whatever the caller typed and may not exist or may belong to
        someone else, so it is recorded as data in ``detail`` and never as the audit actor or
        resource — otherwise anyone could write audit events attributed to any user.

        Parameters:
            username: The claimed, lower-cased username.
            outcome: The ``TokenCheck`` the store returned. A value without one (a store that
                returns a plain bool) is reported with the reason ``"invalid"``.
            client: The caller's address (see :func:`client_address`), or None.

        Returns:
            None.
        """
        reason = getattr(outcome, "value", None) or "invalid"
        known = bool(getattr(outcome, "account_exists", False))
        claimed = _claimed_for_record(username, known)
        emit, notices, repeats = _should_audit_bad_credentials(claimed, reason, known, _dedupe_key(username, claimed, known))
        for notice in notices:
            if notice["state"] == "window_closed":
                logger.warning(
                    "Failed basic-auth credentials: dropped %s events in the previous window (budget %s per %ss)",
                    notice.get("suppressed"),
                    notice["budget"],
                    DENIAL_AUDIT_WINDOW_SECONDS,
                )
            else:
                logger.warning(
                    "Failed basic-auth credentials exceeded the audit budget (%s per %ss); further events are suppressed (%s)",
                    notice["budget"],
                    DENIAL_AUDIT_WINDOW_SECONDS,
                    notice["state"],
                )
            emit_audit_event(BAD_CREDENTIALS_SUPPRESSED_EVENT, actor="anonymous", resource_type="user", detail=notice, status="denied")
        if emit:
            logger.info("Basic auth credentials rejected for %r (%s)", claimed, reason)
            detail = {"reason": reason, "method": AUTH_METHOD_BASIC, "claimed_username": claimed}
            if repeats:
                detail["repeats"] = repeats
            if client:
                detail["client"] = client
            emit_audit_event(
                DENIAL_AUDIT_EVENTS[DENIAL_BAD_CREDENTIALS],
                actor="anonymous",
                resource_type="user",
                detail=detail,
                status="denied",
            )
        else:
            logger.debug("Basic auth credentials rejected for %r (%s)", claimed, reason)

    def _provision_and_bind(self, provider, payload, username: str, token: str, creating: bool, provision: bool = True, user_groups: object = _UNSET) -> bool:
        """Provision the account on first bearer use and check the identity is bound to it, as one unit.

        Serialized per username (striped locks, so memory is bounded): of several first requests for
        one account, the first provisions and links, and the others wait for that and then find the
        account bound to the identity, rather than racing it (a loser failing to create, or checking
        the binding before the leader wrote it). A different identity claiming the same name still
        finds the binding owned by someone else and is refused.

        Parameters:
            provider: The provider that validated the token.
            payload: The validated claims.
            username: The username the token acts as.
            token: The raw bearer token (for group detection).
            creating: Whether the identity would create the account (:func:`_bearer_identity`).
            provision: False for the lock-free first look every request makes (the checks the
                request always made: ``has_user`` and the binding); it raises
                :class:`_NeedsProvisioning` instead of provisioning, and the caller repeats the call
                with True on the provisioning pool, where the check is made again under the lock.

        Returns:
            False when the token must be refused as "cannot be used here".

        Raises:
            _NeedsProvisioning: ``provision`` is False and the account does not exist yet.
        """
        if not creating and not config.OIDC_PROVISION_ON_BEARER_AUTH:
            return True
        if not provision:
            if config.OIDC_PROVISION_ON_BEARER_AUTH:
                try:
                    exists = store.has_user(username)
                except Exception as e:  # as in _maybe_provision_bearer_user: skip provisioning, still check the binding
                    _raise_if_store_unavailable(e)
                    logger.warning("Provisioning skipped; has_user check failed for %s: %s", username, type(e).__name__)
                    exists = True
                # A row that exists for an account being provisioned right now may not have its groups
                # yet (user created, groups not attached): wait for it rather than proceed. Judged per
                # username, so an unrelated user on the same stripe is never sent to the slow path.
                if not exists or _is_provisioning(username):
                    raise _NeedsProvisioning(exists=exists)
            return not creating or _bound_to_identity(provider, payload, username)
        with _stripe(username):
            with _provisioning(username):
                decided = self._maybe_provision_bearer_user(username, token, payload, user_groups)
            bound = not creating or _bound_to_identity(provider, payload, username)
            if decided == _DECLINED and not creating:
                raise _ProvisioningDeclined()  # policy said no to creating it: remembered by the caller (nothing was written)
            if not bound and decided == _FAILED:
                # Provisioning did not finish (a plugin raised, a write failed): that is not a ruling that
                # this identity may not have the account, so nothing is remembered about it.
                raise _ProvisioningUndecided()
            return bound

    def _maybe_provision_bearer_user(self, username: str, token: str, payload, user_groups: object = _UNSET) -> str:
        """Issue #262 (Layer 2): create a permission-DB record on first bearer authentication.

        ``user_groups`` is what :func:`_detect_groups` computed ahead of the stripe (the request path always
        does when a group-detection plugin is configured); a direct caller may leave it unset, and the plugin is
        then called inline.

        API-first users who never logged in through the browser have no user record, so the
        after-request MANAGE grant on their first create fails and leaves an ownerless
        resource. When OIDC_PROVISION_ON_BEARER_AUTH is enabled, provision them here — before
        the request reaches the Flask hooks — mirroring the login flow.

        Hardened and conservative:
          * only when the token is scoped by BOTH audience and issuer (else refuse);
          * only when the user's group claim passes the same authorization gate as interactive
            login, so bearer is never more permissive than login;
          * NON-admin unless OIDC_TRUST_BEARER_GROUP_CLAIMS is explicitly enabled;
          * a one-time insert guarded by has_user (no per-request re-sync / demotion);
          * failures never grant access — an unprovisioned user is still denied creates by the
            before_request existence gate.

        Parameters:
            username: The account to provision.
            token: The bearer token (passed to a group-detection plugin; never logged).
            payload: The token's validated claims.
            user_groups: The groups :func:`_detect_groups` computed, or ``_UNSET`` to call the plugin inline.

        Returns:
            ``_PROVISIONED``: the account exists or was created. ``_DECLINED``: policy declined to create it
            (an under-scoped token, no authorized group, a provider that does not provision just in time):
            a ruling, remembered by the caller. ``_FAILED``: it could not be decided (a group-detection
            plugin raised, a write failed): never remembered.

        Raises:
            AuthUnavailable: The user store could not be read or written (a 503, nothing remembered).
        """
        if not config.OIDC_PROVISION_ON_BEARER_AUTH:
            return _PROVISIONED
        try:
            if store.has_user(username):
                return _PROVISIONED
        except Exception as e:
            if _is_store_unavailable(e):
                raise AuthUnavailable("the user store is unavailable") from e  # not a decision: 503, nothing remembered
            logger.warning("Provisioning skipped; has_user check failed for %s: %s", username, type(e).__name__)
            return _FAILED

        # Hardening: never provision from a token that is not scoped by both aud and iss.
        #
        # Asked of the provider that actually validated the token, not of the flat variables
        # (#313). Those two no longer describe what was enforced: a registry-configured provider
        # carries its own audience and issuer, so reading the flat pair would both credit
        # scoping that was never applied — leftover variables from before the registry — and
        # deny provisioning to a registry-only deployment that pins both properly.
        try:
            from mlflow_oidc_auth.auth import resolve_token_provider

            provider = resolve_token_provider(token)
        except Exception as e:
            logger.warning("Provisioning skipped; could not identify the provider for %s: %s", username, type(e).__name__)
            return _FAILED

        if not (provider.audience and provider.issuer):
            logger.warning(
                "OIDC_PROVISION_ON_BEARER_AUTH is set but provider '%s' pins %s; refusing to provision %s from an under-scoped token",
                provider.id,
                "no audience" if not provider.audience else "no issuer",
                username,
            )
            return _DECLINED

        # A Kubernetes service account never reaches here: _authenticate_bearer_token sends it
        # to _authenticate_service_account instead, which applies its own policy (#314). Guarded
        # rather than assumed, because the two resolve the provider independently.
        if provider.type == "k8s":
            logger.debug("Not provisioning %s here; a service account is handled on its own path", username)
            return _PROVISIONED

        # Decided before any group is read (and before the plugin is called): a decline that needs no groups.
        # Login creates an unknown user only for a provider whose provisioning is ``jit``; with
        # ``scim`` the directory decides who exists, and a token must not either.
        if provider.provisioning != "jit":
            logger.info(
                "Not provisioning %s: provider '%s' has provisioning '%s' (parity with interactive login)", username, provider.id, provider.provisioning
            )
            return _DECLINED

        # Derive groups from the token, mirroring the login flow's group resolution. A plugin
        # that declares a ``token_response`` parameter also receives the validated claims under
        # ``claims``; a plugin written against the original single-argument signature is
        # unaffected (#250).
        try:
            if user_groups is _PLUGIN_FAILED or user_groups is _SKIPPED:
                return _FAILED  # the plugin raised (logged), or it was skipped and the account vanished since: retry, nothing remembered
            if user_groups is _UNSET:
                if config.OIDC_GROUP_DETECTION_PLUGIN:
                    # Not computed ahead (a direct caller). The request path always does, off the pool and outside the stripe.
                    user_groups = call_group_detection_plugin(config.OIDC_GROUP_DETECTION_PLUGIN, token, {"access_token": token, "claims": payload})
                else:
                    user_groups = payload.get(config.OIDC_GROUPS_ATTRIBUTE, [])
                user_groups = normalize_group_values(user_groups)
        except Exception as e:
            logger.warning("Failed to read groups for bearer provisioning of %s: %s", username, type(e).__name__)
            return _FAILED

        from mlflow_oidc_auth.provisioning_policy import admin_from_claims, groups_to_apply

        # Same authorization gate as interactive login (routers/auth.py): the user must be an
        # admin-group member *by this provider's say-so* or an allowed-group member. Otherwise do
        # NOT provision — a bearer token must never create an account interactive login would
        # reject. An admin group name only admits when the provider may confer admin (#318): a
        # provider configured ``admin_source: none`` — a tenant whose group names you do not
        # control — gets no say through it here either.
        may_be_admin = admin_from_claims(provider, user_groups, config.OIDC_ADMIN_GROUP_NAME)
        admission = None if may_be_admin else admitting_rule(user_groups, config.OIDC_GROUP_NAME, config.OIDC_GROUP_NAME_PATTERN)
        if not may_be_admin and admission is None:
            logger.info("Bearer user %s is in no authorized group; not provisioning (parity with interactive login)", username)
            return _DECLINED

        # Admin is conferred from a token only when the operator has explicitly opted in as well.
        is_admin = may_be_admin and config.OIDC_TRUST_BEARER_GROUP_CLAIMS
        # The membership login would write: namespaced as ``<provider-id>:<group>`` for any provider
        # but the deployment's own, so another provider's group never joins a local group of the
        # same name, and nothing at all for a provider configured ``group_sync: none``.
        groups = groups_to_apply(provider, user_groups, [], is_new_user=True)
        display_name, display_name_error = extract_display_name(payload, source=BEARER_TOKEN_SOURCE)
        if display_name_error:
            logger.debug("Bearer provisioning of %s falling back to username as display name: %s", username, display_name_error)
            display_name = username
        try:
            import mlflow_oidc_auth.user as user_module

            # Attributed like an interactive login from the same provider (#360), so the guard sees
            # who is writing and the memberships are owned by that provider rather than ``manual``.
            written_by = f"oidc:{provider.id}"
            user_module.create_user(username=username, display_name=display_name, is_admin=is_admin, written_by=written_by)
            if groups is not None:
                arrived = user_module.populate_groups(group_names=groups, written_by=written_by)
                user_module.update_user(username=username, group_names=groups, written_by=written_by)
                # Groups this created get their workspace group rules (#418), as on login.
                if arrived:
                    from mlflow_oidc_auth.workspace_rules import apply_rules_for_groups

                    apply_rules_for_groups(arrived, source=written_by)
            # Bound like a login binds it, so this account answers to this provider's subject
            # alone and another provider cannot later adopt it by asserting the same name. A bind
            # that fails (the subject already names another account) leaves the account unbound:
            # with several providers its token is then refused (_bound_to_identity).
            subject = payload.get("sub")
            decided = True
            if isinstance(subject, str) and subject.strip():
                try:
                    store.user_identity_repo.link(provider.id, subject.strip(), username)
                except Exception as e:
                    _raise_if_store_unavailable(e)
                    decided = False  # a failed write is not a ruling on this identity
                    logger.warning("Bearer provisioning of %s could not bind its identity: %s", username, type(e).__name__)
            logger.info("Provisioned bearer user %s (admin=%s, groups=%d) on first authentication", username, is_admin, len(groups or []))
            if admission is not None and admission.kind == BY_PATTERN:
                emit_audit_event(
                    "auth.admitted_by_group_pattern",
                    actor=username,
                    resource_type="user",
                    resource_id=username,
                    detail={"provider": provider.id, "method": "bearer", "pattern": admission.rule, "group": admission.group},
                )
        except Exception as e:
            if _is_store_unavailable(e):
                raise AuthUnavailable("the user store is unavailable") from e  # not a decision: 503, nothing remembered
            # A concurrent first request may have inserted the row (unique constraint) — benign.
            logger.warning("Bearer provisioning of %s did not complete (may already exist): %s", username, type(e).__name__)
            return _FAILED
        return _PROVISIONED if decided else _FAILED

    @staticmethod
    def _provider_for(token: str):
        """The provider that validated ``token``, or None if it cannot be identified."""
        try:
            from mlflow_oidc_auth.auth import resolve_token_provider

            return resolve_token_provider(token)
        except Exception as e:
            logger.debug("Could not identify the provider for a bearer token: %s", type(e).__name__)
            return None

    def _authenticate_service_account(self, token: str, payload, provider, provision: bool = True) -> Tuple[bool, Optional[str], str]:
        """Authenticate a Kubernetes service account (#314).

        The namespace allowlist is checked **here, on every request**, not only when the user
        record is created. Checking it at provisioning alone would mean removing a namespace from
        the list revoked nothing: every service account that had authenticated once would keep
        its user row, its group and its permissions, while kubelet went on renewing its token. It
        is a tuple membership test against configuration already in memory, so enforcing it per
        request costs no query and no round trip.

        With ``provision`` False the account is only looked up (``has_user``, as on every request
        before); if it is missing, :class:`_NeedsProvisioning` carries it to the caller, which
        provisions it under the stripe lock on the provisioning pool.

        Parameters:
            token: The service account token (never logged).
            payload: The token's validated claims.
            provider: The Kubernetes provider that validated it.
            provision: False on the lock-free pass: a missing account raises instead of being created.

        Returns:
            ``(ok, username, message)``: whether the token authenticates, the account name, and the client-facing message.

        Raises:
            _NeedsProvisioning: ``provision`` is False and the account does not exist yet.
        """
        from mlflow_oidc_auth.kubernetes import ServiceAccountError, namespace_is_allowed, parse_service_account

        try:
            account = parse_service_account(payload.get("sub"))
        except ServiceAccountError as e:
            logger.warning("Rejecting a token from provider '%s': %s", provider.id, e)
            return False, None, "Invalid service account token"

        if not namespace_is_allowed(account.namespace, provider.namespace_allowlist):
            logger.info(
                "Service account %s/%s presented a valid token, but its namespace is not in provider '%s' namespace_allowlist",
                account.namespace,
                account.name,
                provider.id,
            )
            if _should_audit_denial(account.username, "namespace_not_allowed"):
                emit_audit_event(
                    "auth.denied_namespace",
                    actor=account.username,
                    resource_type="user",
                    resource_id=account.username,
                    detail={"provider": provider.id, "namespace": account.namespace},
                    status="denied",
                )
            return False, None, "Service account namespace is not allowed"

        if provision:
            self._provision_service_account_once(account, provider)
        else:
            try:
                exists = store.has_user(account.username)
            except Exception as e:  # as in _provision_service_account: skip provisioning
                _raise_if_store_unavailable(e)
                logger.warning("Provisioning skipped; has_user check failed for %s: %s", account.username, type(e).__name__)
                exists = True
            if not exists or _is_provisioning(account.username):  # see _provision_and_bind
                raise _NeedsProvisioning(account)
        logger.debug("Service account %s authenticated via bearer token", account.username)
        return True, account.username, ""

    def _provision_service_account_once(self, account, provider) -> None:
        """Provision a service account's record under the per-username lock, so a waiter proceeds only after groups are attached.

        The first request creates the user, the group and the membership while holding the stripe
        :func:`_provision_and_bind` also uses; concurrent first requests wait for it rather than
        seeing a user row that exists but has no groups yet. Later requests take the stripe too and
        find the account present (``has_user``).

        Parameters:
            account: The parsed service account.
            provider: The Kubernetes provider.
        """
        with _stripe(account.username):
            with _provisioning(account.username):
                self._provision_service_account(account, provider)

    def _provision_service_account(self, account, provider) -> None:
        """Create the user record for a Kubernetes service account (#314).

        Called only after :meth:`_authenticate_service_account` has allowed the namespace, so
        this is the record-keeping half: the authorization decision lives on the request path,
        where it is re-made every time rather than frozen into a row.

        The account is always non-admin. There is no claim a cluster could assert that should
        confer administrator rights on an MLflow deployment, and ``OIDC_TRUST_BEARER_GROUP_CLAIMS``
        deliberately does not reach this path: it opts into trusting a *directory's* group names,
        which is a different statement from trusting a namespace.
        """
        # ``OIDC_PROVISION_ON_BEARER_AUTH`` is deliberately *not* consulted. That flag is the
        # opt-in for provisioning from an OIDC token, where the alternative is trusting whatever
        # groups an arbitrary token from the corporate IdP carries. Here the opt-in already
        # exists and is narrower: a provider the operator configured, and a namespace they named
        # in its allowlist. Requiring a second, OIDC-named flag as well would mean the documented
        # setup returns 401 for a valid token with nothing pointing at why.
        username = account.username
        try:
            if store.has_user(username):
                return
        except Exception as e:
            logger.warning("Provisioning skipped; has_user check failed for %s: %s", username, type(e).__name__)
            return

        group = account.group
        display_name = f"{account.namespace}/{account.name} (service account)"
        try:
            import mlflow_oidc_auth.user as user_module

            # Attributed to the Kubernetes provider (#360): the namespace group membership is its,
            # not ``manual``, so no other source's sync can quietly remove it under ``enforce``.
            written_by = f"oidc:{provider.id}"
            user_module.create_user(
                username=username,
                display_name=display_name,
                is_admin=False,
                is_service_account=True,
                written_by=written_by,
                # Its cluster provider's alone: reached by that provider's tokens on their own path.
                service_account_source=provider.id,
            )
            user_module.populate_groups(group_names=[group], written_by=written_by)
            user_module.update_user(username=username, group_names=[group], written_by=written_by)
            logger.info("Provisioned service account %s from namespace %s", username, account.namespace)
            emit_audit_event(
                "user.provisioned",
                actor=username,
                resource_type="user",
                resource_id=username,
                detail={"provider": provider.id, "namespace": account.namespace, "service_account": account.name, "is_service_account": True},
            )
        except Exception as e:
            if _is_store_unavailable(e):
                raise AuthUnavailable("the user store is unavailable") from e
            # A concurrent first request may have inserted the row — benign.
            logger.warning("Provisioning of service account %s did not complete (may already exist): %s", username, type(e).__name__)

    async def _authenticate_bearer_token(self, auth_header: str) -> Tuple[bool, Optional[str], str]:
        """
        Authenticate using bearer token.

        Args:
            auth_header: Authorization header value

        Returns:
            Tuple of (success, username, error_message)
        """
        try:
            token = auth_header.split(" ", 1)[1]
            # Validate token and extract user info
            # A token whose keys are cached is validated right here: that is CPU only, so it neither
            # waits for nor occupies a pool thread. Only one that needs the IdP (a cache miss, a
            # fetch already in flight, or a key rotation) goes to the bounded pool, where the
            # synchronous HTTP cannot block the event loop (#244). The DB lookups below run in
            # ``_AUTH_DB_POOL`` too; the ContextVar writes stay in this task so the markers reach
            # ``dispatch``.
            payload = await validate_token_async(token, validate_token)

            provider = self._provider_for(token)
            if provider is not None and not getattr(provider, "interactive", True):
                # A token-only issuer (Kubernetes, a CI workload-identity issuer) vouches for a
                # workload, not a person signing in; such a token may not issue access tokens.
                _WORKLOAD_BEARER.set(True)

            if provider is not None and provider.type == "k8s":
                # A service-account token names itself in ``sub`` and carries no email or
                # preferred_username, so the OIDC username fields do not apply to it (#314). The
                # identity is derived here rather than from OIDC_USERNAME_FIELD: a global field
                # list that had to include ``sub`` to make this work would also change how every
                # other provider's tokens are named.
                _WORKLOAD_BEARER.set(True)
                _BEARER_IDENTITY.set((_KUBERNETES_BEARER, provider))
                try:
                    return await _AUTH_DB_POOL.run(self._authenticate_service_account, token, payload, provider, False, timeout=PROVISION_WAIT_SECONDS)
                except _NeedsProvisioning as needed:
                    await _PROVISION_POOL.run(self._provision_service_account_once, needed.account, provider, timeout=PROVISION_WAIT_SECONDS)
                    logger.debug("Service account %s authenticated via bearer token", needed.account.username)
                    return True, needed.account.username, ""

            # Extract username from configured fields. extract_username guarantees a
            # non-empty, normalized username whenever it returns no error.
            username, error_msg = extract_username(payload, source=BEARER_TOKEN_SOURCE)
            if error_msg:
                return False, None, error_msg

            if _bearer_identity_is_trivial():
                creating = False  # one identity space: no lookup, as _bearer_identity itself concludes, so no hop
            else:
                try:
                    username, creating = await _AUTH_DB_POOL.run(_bearer_identity, provider, payload, username, False, timeout=PROVISION_WAIT_SECONDS)
                except _NeedsSlowPath:
                    # Adopting an unbound account writes a binding under the stripe every binder shares.
                    username, creating = await _PROVISION_POOL.run(_bearer_identity, provider, payload, username, True, timeout=PROVISION_WAIT_SECONDS)
            if username is None:
                return False, None, "This account cannot be used here"

            # The lock-free look first, on the pool every request uses; only an account that does not
            # exist yet goes on to the provisioning pool and the stripe lock (where it is checked again).
            if not creating and not config.OIDC_PROVISION_ON_BEARER_AUTH:
                bound = True  # nothing is created and nothing is checked: no database call, no hop
            else:
                try:
                    bound = await _AUTH_DB_POOL.run(
                        self._provision_and_bind, provider, payload, username, token, creating, False, timeout=PROVISION_WAIT_SECONDS
                    )
                except _NeedsProvisioning as needs:
                    subject = payload.get("sub")
                    refused = (provider.id if provider is not None else "", username, subject.strip() if isinstance(subject, str) else "")
                    remembered = _NOT_PROVISIONABLE.get(refused, _UNSET)  # one lookup: the entry can expire between two
                    # A remembered decision stands only for the same ``creating`` it was made under: a decline (True) was
                    # made while nothing was being created, and a refusal (``_Refused``) records its own. After an
                    # administrator binds the account, the identity creates nothing and the old refusal must not stand.
                    if remembered is True:
                        reusable = not creating
                    else:
                        reusable = remembered is not _UNSET and remembered.creating == creating
                    if reusable:
                        bound = remembered is True  # decided a moment ago: no hop, no plugin call, the same answer
                    else:
                        try:
                            # The plugin first: on its own daemon thread, outside any stripe, never on a pool worker.
                            groups = await _detect_groups(provider, token, payload, username, needs.exists, refused[2])
                            bound = await _PROVISION_POOL.run(
                                self._provision_and_bind, provider, payload, username, token, creating, True, groups, timeout=PROVISION_WAIT_SECONDS
                            )
                            if not bound:
                                _NOT_PROVISIONABLE[refused] = _Refused(creating)  # a ruling: policy refused, or another identity owns the name
                        except _ProvisioningDeclined:
                            bound = True  # as ever when nothing is created: the account is looked up next, and is not there
                            _NOT_PROVISIONABLE[refused] = True  # policy declined to create it: remembered
                        except _ProvisioningUndecided:
                            bound = False  # provisioning did not finish: refused now, remembered by nothing
                            logger.warning("Bearer provisioning of %s did not finish; refused for this request only", username)
            if not bound:
                return False, None, "This account cannot be used here"
            subject = payload.get("sub")
            _BEARER_IDENTITY.set((provider, subject.strip() if isinstance(subject, str) else ""))
            logger.debug(f"User {username} authenticated via bearer token")
            return True, username, ""
        except JwksRefreshSuppressed:
            _log_refusal("bearer_refresh", "Bearer token signature not verifiable against current keys; refresh suppressed")
            return False, None, _UNAVAILABLE_MESSAGE
        except AuthUnavailable as e:
            # Not judged, as opposed to invalid: the identity provider's keys could not be had (or
            # the pool that fetches them is full). Retryable, unlike a bad token; still a refusal.
            _log_refusal("bearer", "Bearer validation refused, keys unavailable or pool saturated: %s" % type(e).__name__, error_type=type(e).__name__)
            return False, None, _UNAVAILABLE_MESSAGE
        except JwksFetchPermanent:
            # A misconfigured key source: logged by the fetch once per window. Not a line per request.
            _log_refusal("bearer_source", "Bearer validation refused: the identity provider's key source is misconfigured (see the fetch error)")
            return False, None, "Invalid token"
        except Exception as e:
            if _is_store_unavailable(e):
                # A database outage while looking the account up is not an invalid token.
                _log_refusal("bearer_store", "Bearer lookup refused, the user store is unavailable: %s" % type(e).__name__, error_type=type(e).__name__)
                return False, None, _UNAVAILABLE_MESSAGE
            if isinstance(e, _BindingUnreadable):
                cause = e.__cause__ or e
                logger.warning("Refusing a bearer token from %s: the identity binding could not be read (%s)", e, _describe_error(cause))
                return False, None, "This account cannot be used here"
            logger.warning("Bearer auth error: %s", _describe_error(e))
            _log_traceback("Bearer auth error traceback", e)
            return False, None, "Invalid token"

    async def _authenticate_session(self, request: Request) -> Tuple[bool, Optional[str], str]:
        """
        Authenticate using session.

        Enforces the IdP-issued ``expires_at`` so a session cannot outlive the
        underlying token. When ``OIDC_USE_REFRESH_TOKEN`` is enabled and a refresh
        token is stored, an expired session is silently refreshed against the IdP
        before being rejected.

        Both live on the session row, encrypted, since #367 — not in the cookie.
        They arrive with the same joined lookup that resolves the session, so
        reading them costs no statement.

        Args:
            request: FastAPI request object

        Returns:
            Tuple of (success, username, error_message)
        """
        try:
            # Check if SessionMiddleware is installed and accessible
            if hasattr(request, "session"):
                try:
                    session = request.session
                    session_id = session.get("session_id")
                    if not session_id:
                        # No server-side session id. A cookie predating #310 lands here and is
                        # treated as unauthenticated, which is the deliberate upgrade path: the
                        # old format carried the username itself, so honouring it would keep
                        # exactly the sessions that cannot be revoked.
                        return False, None, "No session authentication"

                    try:
                        # Off the event loop, on the pool that holds the other auth-path lookups (same statements).
                        resolved = await _AUTH_DB_POOL.run(lambda sid: store.resolve_auth_session(sid), session_id, timeout=PROVISION_WAIT_SECONDS)
                    except AuthUnavailable as e:
                        _log_refusal(
                            "session_store", "Session lookup refused, the auth pool is unavailable: %s" % type(e).__name__, error_type=type(e).__name__
                        )
                        return False, None, _UNAVAILABLE_MESSAGE  # not judged: the session is kept
                    except Exception as e:
                        if _is_store_unavailable(e):
                            _log_refusal(
                                "session_store", "Session lookup refused, the user store is unavailable: %s" % type(e).__name__, error_type=type(e).__name__
                            )
                            return False, None, _UNAVAILABLE_MESSAGE  # the session is kept: nothing says it is invalid
                        raise
                    if resolved is None:
                        # Unknown, revoked or expired — indistinguishable on purpose.
                        session.clear()
                        return False, None, "Session not recognised"

                    username = resolved.username
                    # Stash the resolved row so dispatch does not look the user up again. The
                    # join already returned admin and active, so the session path costs one
                    # statement rather than two (#305 budget).
                    request.state.resolved_session = resolved

                    # A cookie from before #367 may still carry token material. Its refresh token
                    # is never used — only the session row's is — and is dropped at once.
                    if "refresh_token" in session:
                        session.pop("refresh_token", None)

                    from mlflow_oidc_auth.session.token_vault import SessionTokens, get_token_vault

                    encrypted_tokens = getattr(resolved, "encrypted_tokens", None)
                    tokens = get_token_vault().decrypt(encrypted_tokens)

                    # Its ``expires_at`` is different. A row opened by a release before #367 has
                    # no tokens, so the (signed) cookie holds the only IdP expiry this session
                    # has. Dropping it would let the session run to the row's lifetime with no
                    # IdP bound at all, so it is honoured as an upper bound — and kept until it
                    # passes or a new login replaces the session. Where the row has tokens, the
                    # row is authoritative and the cookie value is discarded.
                    legacy_expiry = session.get("expires_at")
                    legacy_bound = not encrypted_tokens and isinstance(legacy_expiry, (int, float)) and not isinstance(legacy_expiry, bool)
                    if not legacy_bound and "expires_at" in session:
                        session.pop("expires_at", None)
                    if legacy_bound and self._is_session_expired(SessionTokens(expires_at=int(legacy_expiry))):
                        # Nothing on the row to refresh with: the legacy session ends here.
                        logger.info("Legacy session expired for user %s; clearing session to force re-authentication", username)
                        session.clear()
                        return False, None, "Session expired"
                    # Tokens that exist but cannot be decrypted (key rotated, row tampered with)
                    # carry an expiry we can no longer read. Fail closed: treat the session as
                    # expired, which — with nothing to refresh with — sends the user to log in.
                    unreadable = bool(encrypted_tokens) and tokens is None
                    if unreadable or self._is_session_expired(tokens):
                        # Try a silent refresh first; only force re-login if it fails.
                        from mlflow_oidc_auth.routers.auth import refresh_session_with_idp

                        refreshed = await refresh_session_with_idp(session_id, resolved)
                        if not refreshed:
                            logger.info(
                                "Session expired for user %s; clearing session to force re-authentication",
                                username,
                            )
                            session.clear()
                            return False, None, "Session expired"
                        logger.debug(f"Session for {username} refreshed against IdP")

                    logger.debug(f"User {username} authenticated via session")
                    return True, username, ""
                except AuthUnavailable as e:
                    # A refresh that could not even re-read the row (a saturated pool): not judged, and the session is kept.
                    _log_refusal("session_store", "Session refresh refused, the auth pool is unavailable: %s" % type(e).__name__, error_type=type(e).__name__)
                    return False, None, _UNAVAILABLE_MESSAGE
                except Exception as session_error:
                    logger.debug("Session access error: %s", type(session_error).__name__)
                    return False, None, "Session access failed"
            else:
                logger.debug("Session middleware not available - no session attribute")
                return False, None, "Session middleware not available"
        except Exception as e:
            logger.debug("Session check error: %s", type(e).__name__)
            return False, None, "Session error"

    @staticmethod
    def _is_session_expired(tokens) -> bool:
        """Return True when the IdP-issued ``expires_at`` (minus leeway) is in the past.

        ``tokens`` is the session's decrypted ``SessionTokens`` (or None). Returns False
        when no expiry is recorded — the IdP gave none, or the tokens are absent or
        unreadable — so the session's own lifetime bounds it, as before.
        """

        expires_at = getattr(tokens, "expires_at", None) if tokens is not None else None
        if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
            return False
        leeway = max(0, config.OIDC_SESSION_EXPIRY_LEEWAY_SECONDS)
        return time.time() >= float(expires_at) - leeway

    async def _authenticate_user(self, request: Request) -> Tuple[bool, Optional[str], str]:
        """
        Attempt to authenticate the user via multiple methods.

        Args:
            request: FastAPI request object

        Returns:
            Tuple of (success, username, error_message)
        """
        # Try basic authentication first
        auth_header = request.headers.get("authorization")
        if auth_header and auth_header.startswith("Basic "):
            # Trusted-proxy aware: the forwarded address when TRUSTED_PROXIES vouches for one,
            # otherwise the direct peer.
            try:
                host = client_address(request.scope)
            except Exception:
                host = None
            return await self._authenticate_basic_auth(auth_header, host if isinstance(host, str) else None)

        # Try bearer token authentication
        if auth_header and auth_header.startswith("Bearer "):
            return await self._authenticate_bearer_token(auth_header)

        # Try session-based authentication
        return await self._authenticate_session(request)

    def _get_user_admin_status(self, username: str) -> bool:
        """
        Check if a user is an admin.

        Args:
            username: Username to check

        Returns:
            True only if the user is an administrator **and** may authenticate. A deactivated or
            deleted admin returns False: the raw flag is preserved inside
            :meth:`_get_user_auth_state` so the denial path can report accurately, but a method
            named "is this an admin" must never answer True for an account that is being turned
            away (issue #306 review).
        """
        is_admin, is_active, _ = self._get_user_auth_state(username)
        return is_admin and is_active

    def _get_user_auth_state(self, username: str) -> Tuple[bool, bool, str]:
        """``(is_admin, is_active, denial_reason)``; see :meth:`_get_user_auth_facts`.

        Never raises (fail closed): where the facts lookup reports the store unavailable, this returns
        the deny tuple ``(False, False, DENIAL_LOOKUP_ERROR)``.
        """
        try:
            is_admin, is_active, denial_reason, _ = self._get_user_auth_facts(username)
        except AuthUnavailable:
            # Never raises: a store that cannot be read is an account that may not authenticate here.
            return False, False, DENIAL_LOOKUP_ERROR
        return is_admin, is_active, denial_reason

    def _get_user_auth_facts(self, username: str) -> Tuple[bool, bool, str, Tuple[bool, Optional[str]]]:
        """Read the facts the auth path needs about a user, in one lookup.

        All come off the profile row that is already fetched on every authenticated request, so
        ``active`` and the service-account facts cost nothing: they are in its ``load_only`` list,
        and the per-request statement count stays at the #305 budget of 2.

        Args:
            username: Username to check

        Returns:
            ``(is_admin, is_active, denial_reason, (is_service_account, service_account_source))``.
            ``denial_reason`` is ``""`` when the user may authenticate, and otherwise names why not, so the caller can report a deleted
            account differently from a deactivated one (issue #306).

            Any failure yields ``(False, False, ...)``: an account that cannot be read is not an
            account that may authenticate. Erring the other way would let a lookup error grant
            access, which is the fallback this repository forbids.

        Raises:
            AuthUnavailable: The database is unreachable or its pool timed out. That is no verdict on
                the account, so it is not a ``lookup_error`` denial; the request path answers a
                retryable 503. :meth:`_get_user_auth_state` and :meth:`_get_user_admin_status` catch it.
        """
        try:
            user = store.get_user_profile(username)
        except MlflowException as e:
            if e.error_code == ErrorCode.Name(RESOURCE_DOES_NOT_EXIST):
                # Routine, not exceptional: the account was deleted while its signed cookie was
                # still valid. The browser will keep presenting it until the cookie expires, so
                # logging this at ERROR would fill the log with something nobody can act on.
                # Not logged here at all — ``dispatch`` logs the denial once, with the path and
                # the reason, and two lines per request is twice the volume for one event.
                return False, False, DENIAL_UNKNOWN_USER, (False, None)
            if _is_store_unavailable(e):
                raise AuthUnavailable("the user store is unavailable") from e
            logger.error("Error reading auth state for %s: %s", username, _describe_error(e))
            return False, False, DENIAL_LOOKUP_ERROR, (False, None)
        except Exception as e:
            if _is_store_unavailable(e):
                # The database is unreachable or its pool timed out: not a denial of this account,
                # so not a ``lookup_error`` either. The caller answers a retryable 503.
                raise AuthUnavailable("the user store is unavailable") from e
            logger.error("Error reading auth state for %s: %s", username, _describe_error(e))
            return False, False, DENIAL_LOOKUP_ERROR, (False, None)

        if not user:
            return False, False, DENIAL_UNKNOWN_USER, (False, None)
        source = getattr(user, "service_account_source", None)
        account = (getattr(user, "is_service_account", False) is True, source if isinstance(source, str) else None)
        if not user.active:
            return bool(user.is_admin), False, DENIAL_INACTIVE, account
        return bool(user.is_admin), True, "", account

    async def _handle_auth_redirect(self, request: Request) -> Response:
        """
        Handle authentication redirect for unauthenticated users.

        Forwards the original request path (and query string) as ``?next=`` so
        the post-login callback can return the user to where they were instead
        of dumping them at the root.

        Args:
            request: FastAPI request object

        Returns:
            Appropriate response (redirect or auth page)
        """
        # Import here to avoid circular imports
        from urllib.parse import quote

        from mlflow_oidc_auth.utils import get_base_path

        base_path = await get_base_path(request)

        # Reconstruct the original target so the user is returned to it after
        # IdP login. We can only see path + query server-side; the SPA layer
        # also forwards the URL fragment for hash-routed apps like MLflow.
        target = request.url.path
        # Behind a prefix-stripping proxy the routed path lacks the forwarded prefix, and the
        # callback redirects to ``next`` verbatim, so add it unless the path already carries it.
        if base_path and target != base_path and not target.startswith(f"{base_path}/"):
            target = f"{base_path}{target}"
        query = request.url.query
        if query and isinstance(query, str):
            target = f"{target}?{query}"
        next_param = f"?next={quote(target, safe='')}"

        if config.AUTOMATIC_LOGIN_REDIRECT:
            login_url = f"{base_path}/login{next_param}"
            return RedirectResponse(url=login_url, status_code=302)

        ui_url = f"{base_path}/oidc/ui"
        return RedirectResponse(url=ui_url, status_code=302)

    async def dispatch(self, request: Request, call_next) -> Response:
        """
        Main middleware dispatch method.

        Args:
            request: FastAPI request object
            call_next: Next middleware/handler in the chain

        Returns:
            Response from the application or an authentication redirect
        """
        # Decide on the path the router will dispatch, which excludes any root_path prefix
        # recorded for the deployment. ProxyHeadersMiddleware runs outside this middleware, so a
        # forwarded prefix from a trusted proxy is already reflected in the scope here.
        path = routed_path(request.scope)

        # Skip authentication for unprotected routes
        if self._is_unprotected_route(path):
            return await call_next(request)

        # Attempt authentication
        workload_marker = _WORKLOAD_BEARER.set(False)
        identity_marker = _BEARER_IDENTITY.set(None)
        try:
            is_authenticated, username, error_msg = await self._authenticate_user(request)
            workload_bearer = _WORKLOAD_BEARER.get()
            bearer_identity = _BEARER_IDENTITY.get()
        finally:
            _WORKLOAD_BEARER.reset(workload_marker)
            _BEARER_IDENTITY.reset(identity_marker)

        if is_authenticated and username:
            resolved = getattr(request.state, "resolved_session", None)
            if resolved is not None:
                # Already read, in the same statement that validated the session.
                is_admin, is_active = resolved.is_admin, resolved.is_active
                denial_reason = "" if is_active else DENIAL_INACTIVE
                if is_active and getattr(resolved, "is_service_account", False) is True:
                    # A service account never signs in through the browser; a session it holds
                    # (from before the account became one) is not honoured.
                    logger.info("Authentication denied for service account %s on %s: a browser session", username, path)
                    if _should_audit_denial(username, DENIAL_SERVICE_ACCOUNT_SOURCE):
                        emit_audit_event(
                            DENIAL_AUDIT_EVENTS[DENIAL_SERVICE_ACCOUNT_SOURCE],
                            actor=username,
                            resource_type="user",
                            resource_id=username,
                            detail={"reason": "a service account does not sign in interactively"},
                            status="denied",
                        )
                    return await self._deny(request, path)
            else:
                try:
                    is_admin, is_active, denial_reason, account = await _AUTH_DB_POOL.run(self._get_user_auth_facts, username, timeout=PROVISION_WAIT_SECONDS)
                    refusal = None
                    if is_active:
                        method = _auth_method(request, workload_bearer=workload_bearer)
                        # May list, link, unlink and audit (external bindings): blocking database work.
                        if account[0]:
                            try:
                                refusal = await _AUTH_DB_POOL.run(
                                    _service_account_denial,
                                    username,
                                    account[0],
                                    account[1],
                                    method,
                                    bearer_identity,
                                    is_admin,
                                    False,
                                    timeout=PROVISION_WAIT_SECONDS,
                                )
                            except _NeedsSlowPath:  # a first subject to bind: under the shared stripe, off the lock-free pool
                                refusal = await _PROVISION_POOL.run(
                                    _service_account_denial,
                                    username,
                                    account[0],
                                    account[1],
                                    method,
                                    bearer_identity,
                                    is_admin,
                                    True,
                                    timeout=PROVISION_WAIT_SECONDS,
                                )
                        else:
                            refusal = _service_account_denial(username, account[0], account[1], method, bearer_identity, is_admin)  # no lookup for a person
                except AuthUnavailable as e:
                    _log_refusal("auth_db", "Authentication lookup refused: %s: %s" % (type(e).__name__, e), error_type=type(e).__name__)
                    return self._unavailable(request, path)
                if is_active:
                    if refusal:
                        logger.info("Authentication denied for service account %s on %s: %s", username, path, refusal)
                        if _should_audit_denial(username, DENIAL_SERVICE_ACCOUNT_SOURCE):
                            emit_audit_event(
                                DENIAL_AUDIT_EVENTS[DENIAL_SERVICE_ACCOUNT_SOURCE],
                                actor=username,
                                resource_type="user",
                                resource_id=username,
                                detail={"reason": refusal},
                                status="denied",
                            )
                        return await self._deny(request, path)

            # A deprovisioned user holds a signed cookie or a valid token that has not expired
            # yet, so credentials alone still check out. Directories deactivate rather than
            # delete (Entra sends PATCH active:false), which makes this the state a
            # deprovisioned account actually lands in — it has to be denied here, on every
            # path, rather than left to downstream permission checks (issue #311).
            if not is_active:
                logger.info("Authentication denied for %s on %s (%s)", username, path, denial_reason)
                if _should_audit_denial(username, denial_reason):
                    emit_audit_event(
                        DENIAL_AUDIT_EVENTS.get(denial_reason, DENIAL_AUDIT_EVENTS[DENIAL_LOOKUP_ERROR]),
                        actor=username,
                        resource_type="user",
                        resource_id=username,
                        status="denied",
                    )
                return await self._deny(request, path)

            # Set user context in request state for downstream middleware/handlers
            request.state.username = username
            request.state.is_admin = is_admin
            # Which credential authenticated this request. Token issuance refuses a request that
            # authenticated with an access token (issue #189); see ``require_interactive_login``.
            request.state.auth_method = _auth_method(request, workload_bearer=workload_bearer)

            # ROBUST: Store user info in ASGI scope for WSGI compatibility
            # This ensures Flask RBAC middleware can access user information reliably
            # Extract workspace header only when workspaces are enabled (per WSFND-02)
            workspace = None
            if config.MLFLOW_ENABLE_WORKSPACES:
                workspace = normalize_workspace_header(request.headers.get("x-mlflow-workspace"))

            request.scope[AUTH_CONTEXT_KEY] = AuthContext(
                username=username,
                is_admin=request.state.is_admin,
                workspace=workspace,
            )
            logger.debug(f"User {username} (admin: {request.state.is_admin}) accessing {path}")

            # Proceed to the next middleware/handler
            return await call_next(request)
        else:
            # Authentication failed - for API routes return 401 JSON, else redirect to login
            if error_msg == _UNAVAILABLE_MESSAGE:
                logger.debug("Authentication unavailable for %s", path)  # _log_refusal already reports it, throttled
                # A distinct, retryable answer: the token was not judged, so it must not read as
                # "invalid credentials" and make a client drop a good one.
                return self._unavailable(request, path)
            logger.info(f"Authentication failed for {path}: {error_msg}")
            return await self._deny(request, path)

    def _unavailable(self, request: Request, path: str) -> Response:
        """The retryable 503 for a request that was not judged, shaped like the surface it came from.

        The REST surfaces (``/api``, ``/ajax-api``) and subresource fetches get the JSON body; a
        top-level page navigation gets an HTML page, so a browser shows a message rather than raw JSON.
        Both carry ``Retry-After``, and neither says why (no reason is revealed to the caller).

        Parameters:
            request: The request being refused.
            path: Its path.

        Returns:
            An HTML or JSON 503 with ``Retry-After``.
        """
        headers = {"Retry-After": str(_UNAVAILABLE_RETRY_AFTER_SECONDS)}
        if not path.startswith(API_PATH_PREFIXES) and self._is_document_request(request):
            return HTMLResponse(
                status_code=503,
                headers=headers,
                content=f"<!doctype html><title>Service unavailable</title><h1>Service unavailable</h1><p>{_UNAVAILABLE_MESSAGE}</p>",
            )
        return JSONResponse(status_code=503, content=auth_unavailable_body(), headers=headers)

    async def _deny(self, request: Request, path: str) -> Response:
        """Turn an unauthenticated request away.

        Shared by "no valid credentials" and "credentials belong to an inactive user" so the
        two are indistinguishable to the caller: an inactive account must not be detectable by
        the shape of its rejection.

        Args:
            request: FastAPI request object
            path: Request path, already extracted by the caller

        Returns:
            A 401, a 403 or a redirect, depending on the surface.
        """
        # Treat certain non-/api routes as API-style endpoints (no redirects)
        # so callers get an HTTP error instead of a redirected 200.
        # "/ajax-api" is the same REST surface under the prefix the web UI
        # calls; it must 401 rather than redirect, just like "/api".
        if path.startswith(API_PATH_PREFIXES):
            return JSONResponse(status_code=401, content=_AUTHENTICATION_REQUIRED)
        if path.startswith("/oidc/trash"):
            return JSONResponse(
                status_code=403,
                content={**mlflow_error_body(PERMISSION_DENIED, _ADMIN_REQUIRED), "detail": _ADMIN_REQUIRED},
            )
        # Only redirect top-level navigation requests. Subresource fetches
        # (chunks, fetch/XHR, telemetry) must get 401 — otherwise the
        # browser silently follows the 302 and hands HTML to the JS chunk
        # loader / JSON.parse, breaking the SPA mid-session.
        if not self._is_document_request(request):
            return JSONResponse(status_code=401, content=_AUTHENTICATION_REQUIRED)
        return await self._handle_auth_redirect(request)

    @staticmethod
    def _is_document_request(request: Request) -> bool:
        """Return True when the request is a top-level navigation (HTML document fetch).

        Uses the ``Sec-Fetch-Dest`` header (sent by all modern browsers) and falls
        back to the ``Accept`` header for clients that don't set it. Only document
        requests should receive a 302 redirect to the login flow; everything else
        (script/style/image/fetch/XHR) needs a 401 so the SPA can react instead
        of receiving HTML in place of expected JSON or JS.
        """

        sec_fetch_dest = request.headers.get("sec-fetch-dest", "").lower()
        if sec_fetch_dest:
            return sec_fetch_dest == "document"
        # Older clients without Sec-Fetch-Dest: trust Accept. fetch()/XHR usually
        # send `application/json` or `*/*`; navigations send `text/html,...`.
        accept = request.headers.get("accept", "").lower()
        return "text/html" in accept


def shutdown_auth_pools() -> None:
    """Stop every authentication thread pool without waiting for a call in progress; queued work is cancelled.

    Registered with ``atexit`` and called when the application's lifespan ends. Never blocks, however long a
    worker's database or identity-provider call takes (the workers are daemon threads). The pools take work
    again afterwards, so an application restarted in the same process keeps working.
    """
    for stop in (_AUTH_DB_POOL.shutdown, _PROVISION_POOL.shutdown, basic_auth_pool.shutdown, auth_module.shutdown_bearer_pool):
        try:
            stop()
        except Exception:  # one pool failing to stop must not leave the others running
            logger.debug("An authentication pool could not be shut down", exc_info=True)


atexit.register(shutdown_auth_pools)


def _reset_after_fork() -> None:
    """In a forked child: fresh locks, no provisioning in flight, empty windows' locks, fresh pools.

    A lock another thread held at ``fork`` stays held forever in the child, and the parent's worker
    threads are gone, so everything process-wide that a thread could be holding is replaced.
    """
    global _provisioning_lock, _refusal_log_lock, _denial_audit_lock, _bad_credentials_lock
    _provisioning_lock = threading.Lock()
    _PROVISIONING.clear()
    _plugin_inflight.clear()
    global _plugin_alive, _plugin_alive_lock
    _plugin_alive = 0
    _plugin_alive_lock = threading.Lock()
    _NOT_PROVISIONABLE.clear()
    _PROVISION_LOCKS[:] = [threading.Lock() for _ in range(len(_PROVISION_LOCKS))]
    _refusal_log_lock = threading.Lock()
    _denial_audit_lock = threading.Lock()
    _bad_credentials_lock = threading.Lock()
    _AUTH_DB_POOL.reset_after_fork()
    _PROVISION_POOL.reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)
