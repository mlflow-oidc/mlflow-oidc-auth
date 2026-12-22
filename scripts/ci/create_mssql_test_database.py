"""Create the empty database ``MLFLOW_OIDC_TEST_MSSQL_URI`` names, waiting for the server to start.

Run by ``tox -e mssql``. Fails when the variable is unset, so that environment can never pass
having tested nothing.
"""

import os
import sys
import time

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

DEADLINE_SECONDS = 120


def main() -> None:
    uri = os.environ.get("MLFLOW_OIDC_TEST_MSSQL_URI")
    if not uri:
        sys.exit("MLFLOW_OIDC_TEST_MSSQL_URI is not set")
    url = make_url(uri)
    name = url.database or ""
    if not name.replace("_", "").isalnum() or "test" not in name:
        sys.exit("MLFLOW_OIDC_TEST_MSSQL_URI must name a database for tests, of letters, digits and underscores")
    engine = create_engine(url.set(database="master"), isolation_level="AUTOCOMMIT")
    deadline = time.monotonic() + DEADLINE_SECONDS
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text(f"IF DB_ID('{name}') IS NULL CREATE DATABASE [{name}]"))
            return
        except DBAPIError as e:
            if time.monotonic() > deadline:
                sys.exit(f"SQL Server did not accept connections within {DEADLINE_SECONDS} seconds: {type(e.orig).__name__}")
            time.sleep(2)


if __name__ == "__main__":
    main()
