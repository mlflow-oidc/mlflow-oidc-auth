"""Whether the plugin's user database lives in memory (SQLite), which only the connecting thread can see.

SQLAlchemy gives an in-memory SQLite engine a ``SingletonThreadPool``: every thread gets its own connection to its
own, empty, database. Anything that runs authentication lookups on a worker thread would find no users, so the
authentication pools run their work inline on the calling thread in that case, as they did before there were pools.
"""

from mlflow_oidc_auth.config import config


def users_db_is_in_memory() -> bool:
    """Whether ``OIDC_USERS_DB_URI`` names an in-memory SQLite database. Evaluated on each call, never at import.

    Returns:
        True for ``sqlite://``, ``sqlite:///``, ``sqlite:///:memory:``, ``file::memory:`` forms and ``mode=memory``.
    """
    uri = str(getattr(config, "OIDC_USERS_DB_URI", "") or "").strip().lower()
    scheme, separator, rest = uri.partition("://")
    if not separator or scheme.split("+", 1)[0] != "sqlite":  # ``sqlite+pysqlite`` and the like name the same database
        return False
    database, _, query = rest.partition("?")
    database = database[1:] if database.startswith("/") else database
    if database in ("", ":memory:") or "mode=memory" in query:
        return True
    return database.startswith("file:") and ":memory:" in database
