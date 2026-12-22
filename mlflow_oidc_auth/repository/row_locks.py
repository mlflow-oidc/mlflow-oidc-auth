"""Row locks that hold on every supported database."""

from sqlalchemy.orm import Query

#: SQL Server's row lock, held to the end of the transaction like ``FOR UPDATE``.
_MSSQL_LOCK_HINT = "WITH (UPDLOCK, ROWLOCK)"


def lock_rows(query: Query, model: type) -> Query:
    """``query``, locking the ``model`` rows it reads until the transaction ends.

    ``SELECT ... FOR UPDATE``, or on SQL Server, which has none and for which SQLAlchemy silently
    leaves it out, the equivalent table hint (#544). SQLite has no row locks and ignores both.

    Without an index to find the rows by, SQL Server takes the lock on each row it scans as well, so
    there a caller may also wait for a transaction that is writing another row of the table.

    Parameters:
        query: A query over ``model``.
        model: The mapped class whose rows to lock.

    Returns:
        The locking query.
    """
    return query.with_hint(model.__table__, _MSSQL_LOCK_HINT, "mssql").with_for_update()
