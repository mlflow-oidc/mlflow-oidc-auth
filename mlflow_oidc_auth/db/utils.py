from pathlib import Path

from alembic.command import upgrade
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.engine.base import Engine


def _get_alembic_dir() -> str:
    return Path(__file__).parent / "migrations"


def _get_alembic_config(url: str) -> Config:
    alembic_dir = _get_alembic_dir()
    alembic_ini_path = alembic_dir / "alembic.ini"
    alembic_cfg = Config(alembic_ini_path)
    alembic_cfg.set_main_option("script_location", str(alembic_dir))
    url = url.replace("%", "%%")  # Same as here: https://github.com/mlflow/mlflow/issues/1487
    alembic_cfg.set_main_option("sqlalchemy.url", url)
    # Every caller of this helper is running Alembic *inside* an already-running process, so
    # env.py must not apply the .ini's logging sections: fileConfig replaces the root handlers
    # and, by default, disables every logger that already exists — which silenced the audit
    # trail for the life of the process (issue #342). The .ini's logging config exists for the
    # `alembic` CLI, which does not come through here.
    alembic_cfg.attributes["configure_logging"] = False
    return alembic_cfg


def migrate(engine: Engine, revision: str) -> None:
    alembic_cfg = _get_alembic_config(engine.url.render_as_string(hide_password=False))
    with engine.begin() as conn:
        alembic_cfg.attributes["connection"] = conn
        upgrade(alembic_cfg, revision)


def migrate_if_needed(engine: Engine, revision: str) -> None:
    alembic_cfg = _get_alembic_config(engine.url.render_as_string(hide_password=False))
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    from mlflow_oidc_auth.config import config

    with engine.begin() as conn:
        # The table the migrations record their revision in (env.py), not necessarily the default one.
        context = MigrationContext.configure(conn, opts={"version_table": config.OIDC_ALEMBIC_VERSION_TABLE})
        if context.get_current_revision() != script_dir.get_current_head():
            upgrade(alembic_cfg, revision)


class AuthDatabaseNotFoundError(RuntimeError):
    """The auth database does not exist (a SQLite file that is not there); it is never created by a read-only open."""


class SchemaAheadError(RuntimeError):
    """The database is at a revision this code does not know: it was migrated by a newer version."""


class SchemaBehindError(RuntimeError):
    """The database schema is not at the revision this code expects."""


def _known_revision(alembic_cfg: Config, revision: str) -> bool:
    """Whether ``revision`` is in this code's migration scripts."""
    try:
        return ScriptDirectory.from_config(alembic_cfg).get_revision(revision) is not None
    except Exception:
        return False


def assert_schema_current(engine: Engine) -> None:
    """Raise unless the database is at the head revision; never migrates.

    Parameters:
        engine: The engine of the database to check.

    Raises:
        SchemaBehindError: The database is not at head (a fresh database counts as behind).
        SchemaAheadError: The database is at a revision this code does not know (migrated by a newer version).
    """
    alembic_cfg = _get_alembic_config(engine.url.render_as_string(hide_password=False))
    head = ScriptDirectory.from_config(alembic_cfg).get_current_head()
    from mlflow_oidc_auth.config import config

    # The table the migrations record their revision in (env.py), not necessarily the default one.
    with engine.connect() as conn:
        current = MigrationContext.configure(conn, opts={"version_table": config.OIDC_ALEMBIC_VERSION_TABLE}).get_current_revision()
    if current != head:
        if current is not None and not _known_revision(alembic_cfg, current):
            raise SchemaAheadError(f"The auth schema is newer than this image (revision {current}); run the job with the server's image.")
        raise SchemaBehindError(f"The auth database schema is at revision {current!r}, the code expects {head!r}.")
