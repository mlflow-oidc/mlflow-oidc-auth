"""The authentication thread pools, the database-pool sizing behind them, and the "not judged" classification.

Neutral ground for the middleware, the routers, the dependencies and the request helpers: all of them need the same
pools, the same deadline and the same answer to "is this exception the store being unavailable", and none of them
should have to import the middleware for it. Process-wide state here (the refusal log window and its lock, the pools)
is replaced in a forked child by :func:`_reset_after_fork`.
"""

import logging
import os
import threading
import time
from typing import Optional

from fastapi import HTTPException, status

from mlflow_oidc_auth.auth import AuthUnavailable
from mlflow_oidc_auth.bounded_pool import BoundedPool
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.inmemory_db import users_db_is_in_memory
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.responses.client_error import AUTH_UNAVAILABLE_MESSAGE, AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS

logger = get_logger()

REFUSAL_LOG_WINDOW_SECONDS = 60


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


def auth_db_workers() -> int:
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
        small = auth_db_workers() < _SQLITE_MIN_WORKERS_BEFORE_WARNING
    else:
        small = capacity < _AUTH_POOL_COMFORTABLE_CAPACITY
    if small:
        logger.warning(
            "The database pool (size + max overflow = %d) is small for the authentication pools (%d auth-facts workers plus %d other threads): "
            "raise OIDC_DB_POOL_SIZE or OIDC_DB_POOL_MAX_OVERFLOW so that it is at least %d, or requests may wait for a connection and fail as 503.",
            capacity,
            auth_db_workers(),
            _AUTH_POOL_RESERVED_FOR_OTHER_THREADS,
            _AUTH_POOL_COMFORTABLE_CAPACITY,
        )


AUTH_DB_POOL = BoundedPool(workers=auth_db_workers(), name="mlflow-oidc-auth-db", max_queued=lambda: config.AUTH_DB_MAX_QUEUED)
# First-request provisioning waits on per-username locks (and writes), so it gets its own small pool:
# a burst of first logins for one account must not occupy the threads that read every other
# user's auth facts. Only the accounts that do not exist yet come here: every request first looks the account up on
# ``AUTH_DB_POOL``, without a lock, so steady-state traffic never queues behind provisioning.
# Longest a request waits for first-use provisioning (a stripe lock held by a slow or hung group-detection
# plugin included) before it is answered 503; the worker itself runs on and releases its lock when done.
PROVISION_WAIT_SECONDS = 30.0
PROVISION_POOL = BoundedPool(workers=2, name="mlflow-oidc-auth-provision", max_queued=lambda: config.AUTH_PROVISION_MAX_QUEUED)


# Misconfiguration or a missing schema: waiting does not fix it, so it is a 401 logged at ERROR.
# Operational errors that are routine under load: answered 503 without the ERROR line unclassified ones get.
_KNOWN_TRANSIENT_STORE_MARKERS = (
    "database is locked",
    "database table is locked",
    "busy",
    # The routine outages of a networked database (psycopg2, mysqlclient, pyodbc): a 503, not an "unrecognised" ERROR.
    "connection refused",
    "could not connect",
    "server closed the connection",
    "connection reset",
    "timeout expired",
)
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


def error_chain(error: Optional[BaseException]):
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


def is_store_unavailable(error: BaseException) -> bool:
    """Whether ``error``, or anything it was raised from, is the database being unreachable or too slow (see :func:`_is_unavailable_one`).

    Parameters:
        error: What the lookup raised, possibly wrapped by MLflow's managed session.

    Returns:
        True when any exception in the chain is a connection-level or timeout failure.
    """
    return any(_is_unavailable_one(e) for e in error_chain(error))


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
    log_refusal("store_unclassified", "Unrecognised database operational error treated as unavailable: %s" % describe_error(error), level=logging.ERROR)
    return True


def describe_error(error: BaseException) -> str:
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

    chain = list(error_chain(error))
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


refusal_log: dict = {}
_refusal_log_lock = threading.Lock()


def log_refusal(kind: str, message: str, level: int = logging.WARNING, error_type: str = "") -> None:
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
        state = refusal_log.setdefault((kind, error_type), {"start": None, "suppressed": 0})
        if state["start"] is None or now - state["start"] >= REFUSAL_LOG_WINDOW_SECONDS:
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


def raise_503_if_not_judged(error: BaseException) -> None:
    """Raise a retryable 503 ``HTTPException`` when ``error`` means the caller could not be judged; otherwise return.

    "Not judged" is a saturated or shut-down authentication pool, or an unreachable user store (also when wrapped);
    it must never be answered as a 401 or 403, which say the credentials or the rights are wrong.

    Parameters:
        error: The exception being handled.

    Raises:
        HTTPException: 503 with ``Retry-After``: ``error`` already is one, or is an ``AuthUnavailable`` or a store outage.
    """
    if isinstance(error, HTTPException):
        if error.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            raise error
        return
    if isinstance(error, AuthUnavailable) or is_store_unavailable(error):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_UNAVAILABLE_MESSAGE,
            headers={"Retry-After": str(AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS)},
        ) from None


def _reset_after_fork() -> None:
    """In a forked child: a fresh refusal-log lock and window (a lock another thread held stays held), fresh pools."""
    global _refusal_log_lock
    _refusal_log_lock = threading.Lock()
    refusal_log.clear()
    AUTH_DB_POOL.reset_after_fork()
    PROVISION_POOL.reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)
