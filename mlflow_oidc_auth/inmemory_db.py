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
    if not uri.startswith("sqlite"):
        return False
    return uri in ("sqlite://", "sqlite:///") or ":memory:" in uri or "mode=memory" in uri
