"""Operator commands that run in-process, with the tracking server's configuration: ``mlflow-oidc-auth``.

``mlflow-oidc-auth trash cleanup`` empties MLflow's trash the way ``POST /oidc/trash/cleanup`` does, and
``mlflow-oidc-auth trash sweep-permissions`` runs the orphaned-permission sweep the way
``POST /oidc/trash/permissions/sweep`` does. Both call the same functions as the routes
(:mod:`mlflow_oidc_auth.trash_cleanup`), so stock ``mlflow gc`` - which leaves this plugin's permission rows
behind - and admin tokens minted for a garbage-collection job are both unnecessary.

**Trust boundary.** There is no network listener, no HTTP route and no authentication here: the command
acts with the database credentials of the process that runs it. Whoever can run it inside the pod already
holds those credentials (tracking DB, auth DB, artifact store), which is full access, so it grants nothing
new. Every action is audited under the fixed actor :data:`CLI_ACTOR` with ``"source": "cli"``.

**Configuration** is the server's: the config providers are applied first (as ``mlflow-oidc-server`` does),
then the backend store comes from ``--backend-store-uri`` or ``MLFLOW_BACKEND_STORE_URI`` and the artifact
destination from ``--artifacts-destination`` or ``MLFLOW_ARTIFACTS_DESTINATION``. They are exported under the
internal ``_MLFLOW_SERVER_*`` names ``mlflow server`` gives its workers, so MLflow's own store lookup and
``mlflow-artifacts:`` resolution behave as inside the server.

Exit codes: 0 everything requested was done; 1 something failed or was refused (failed entities, failed
permission cleanups, a refused sweep, a sweep stopped by ``--max-pages`` or an ``--apply`` that left experiments unresolved); 2 usage or configuration error.
Standard output is one JSON document; logs and audit events go to standard error.
"""

import contextlib
import getpass
import json
import os
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import click

from mlflow_oidc_auth.audit import emit_audit_event
from mlflow_oidc_auth.config_providers.mlflow_env import configure_mlflow_environment, redact_uri_passwords
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.trash_cleanup import (
    AUDIT_ID_SAMPLE,
    TrashPorts,
    TrashResult,
    cleanup_trash,
    parse_time_delta,
    resolve_run_artifact_repository,
    search_deleted_run_ids,
    sweep_permissions,
)
from mlflow_oidc_auth.utils.data_fetching import fetch_all_experiments

logger = get_logger()

#: The actor of every audit event this module emits: fixed, and not a username a person can hold.
CLI_ACTOR = "system:cli"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

#: Backends that are not a database or a file store, so cannot hard-delete anything.
_REMOTE_SCHEMES = {"http", "https", "databricks", "databricks-uc", "uc"}
_FAILURE_LISTS = ("failed_runs", "failed_experiments", "failed_permission_cleanups")


class ConfigurationError(click.ClickException):
    """A usage or configuration problem; exits with 2."""

    exit_code = EXIT_USAGE


def _prepare_environment(backend_store_uri: Optional[str], artifacts_destination: Optional[str], need_hard_delete: bool = False) -> bool:
    """Configure MLflow the way ``mlflow server`` configures its workers.

    Parameters:
        backend_store_uri: ``--backend-store-uri``; falls back to ``MLFLOW_BACKEND_STORE_URI``.
        artifacts_destination: ``--artifacts-destination``; falls back to ``MLFLOW_ARTIFACTS_DESTINATION``.
        need_hard_delete: Require a store that can permanently delete runs (``trash cleanup`` does; the sweep only reads).

    Returns:
        Whether workspaces are enabled.

    Raises:
        ConfigurationError: The backend store is missing, remote, or (with ``need_hard_delete``) cannot hard-delete.
    """
    configure_mlflow_environment()
    from mlflow.server.constants import ARTIFACT_ROOT_ENV_VAR, ARTIFACTS_DESTINATION_ENV_VAR, BACKEND_STORE_URI_ENV_VAR

    backend = backend_store_uri or os.environ.get("MLFLOW_BACKEND_STORE_URI")
    if not backend:
        raise ConfigurationError("The backend store is not configured: set MLFLOW_BACKEND_STORE_URI or pass --backend-store-uri.")
    if urlparse(backend).scheme in _REMOTE_SCHEMES:
        raise ConfigurationError("The backend store is not a database or a file store, so it cannot permanently delete anything.")

    os.environ[BACKEND_STORE_URI_ENV_VAR] = backend
    destination = artifacts_destination or os.environ.get("MLFLOW_ARTIFACTS_DESTINATION")
    if destination:
        os.environ[ARTIFACTS_DESTINATION_ENV_VAR] = destination
    # The default artifact root only matters for experiments created later, never for deleting. It is still always
    # exported, so that MLflow never falls back to ``./mlruns`` in the job's working directory, and so that
    # the two ways MLflow's code reaches the store (the tracking registry and the server handlers) build the same one.
    artifact_root = os.environ.get("MLFLOW_DEFAULT_ARTIFACT_ROOT") or "mlflow-artifacts:/"
    os.environ[ARTIFACT_ROOT_ENV_VAR] = artifact_root

    from mlflow_oidc_auth.config import config

    if config.MLFLOW_ENABLE_WORKSPACES:
        # MLflow reads the switch from the environment only; the plugin may have it from a provider.
        os.environ["MLFLOW_ENABLE_WORKSPACES"] = "true"

    try:
        from mlflow.server.handlers import _get_tracking_store
        from mlflow.tracking import _get_store, set_tracking_uri

        set_tracking_uri(backend)
        backend_store = _get_store(backend, artifact_root)
        _state["backend_store"] = backend_store
        _get_tracking_store(backend, artifact_root)
    except Exception as e:
        raise ConfigurationError(f"The backend store could not be opened: {redact_uri_passwords(str(e))}")
    if need_hard_delete and not hasattr(backend_store, "_hard_delete_run"):
        raise ConfigurationError("The backend store does not support permanent deletion of runs.")
    _open_auth_store()
    return bool(config.MLFLOW_ENABLE_WORKSPACES)


def _open_auth_store() -> None:
    """Open the auth database without migrating it: a scheduled job must not change the schema.

    Raises:
        ConfigurationError: The auth database cannot be opened or its schema is behind this code (the job's image must
            match the server's; the server migrates on start).
    """
    from mlflow_oidc_auth.db.utils import AuthDatabaseNotFoundError, SchemaAheadError, SchemaBehindError
    from mlflow_oidc_auth.store import _LazyStore

    if not isinstance(store, _LazyStore):
        return
    try:
        store.init_without_migration()
    except AuthDatabaseNotFoundError:
        raise ConfigurationError("The auth database was not found; check OIDC_USERS_DB_URI. This command never creates it.")
    except SchemaAheadError as e:
        raise ConfigurationError(str(e))
    except SchemaBehindError as e:
        raise ConfigurationError(f"{e} Run the job with the same image as the tracking server, after the server has started and migrated it.")
    except Exception as e:
        raise ConfigurationError(f"The auth database could not be opened: {redact_uri_passwords(str(e))}")


def _list_workspaces() -> List[str]:
    """Every workspace MLflow lists."""
    from mlflow.server.workspace_helpers import _get_workspace_store

    try:
        names = sorted(w.name for w in _get_workspace_store().list_workspaces())
    except Exception as e:
        raise ConfigurationError(f"The workspaces could not be listed: {redact_uri_passwords(str(e))}")
    if not names:
        raise ConfigurationError("No workspaces found. Ensure the workspace provider is configured correctly.")
    return names


def _in_workspace(workspace: Optional[str]):
    if workspace is None:
        return contextlib.nullcontext()
    from mlflow.utils.workspace_context import ServerWorkspaceContext

    return ServerWorkspaceContext(workspace)


def _invoked_by() -> Optional[str]:
    """The OS user running the command, for the audit trail (None when it cannot be told)."""
    try:
        return getpass.getuser()
    except Exception:
        return None


# Whether the cache warning was logged in this process (logged at most once).
_CACHE_WARNING_STATE = {"logged": False}


def _warn_if_cache_not_shared(removed_rows: int) -> None:
    """Warn, once, that rows were removed where the tracking server's permission cache cannot be flushed."""
    from mlflow_oidc_auth.config import config

    if not removed_rows or _CACHE_WARNING_STATE["logged"] or getattr(config, "CACHE_BACKEND", "local") == "redis":
        return
    _CACHE_WARNING_STATE["logged"] = True
    # Fixed text only: no configuration value is logged.
    logger.warning(
        "Removed %d permission row(s), but CACHE_BACKEND is not redis: the permission cache is not shared with the tracking server, "
        "so the tracking server may keep serving these grants for up to PERMISSION_CACHE_TTL_SECONDS.",
        removed_rows,
    )


#: The tracking store ``_prepare_environment`` built; every operation uses this instance, not a second lookup.
_state: Dict[str, Any] = {}


def _ports(workspace: Optional[str] = None) -> TrashPorts:
    def emit(event: str, actor: str, **kwargs: Any) -> None:
        detail = dict(kwargs.pop("detail", None) or {})
        detail["source"] = "cli"
        detail["invoked_by"] = _invoked_by()
        detail["host"] = os.environ.get("HOSTNAME")
        if workspace is not None:
            detail["workspace"] = workspace
        _warn_if_cache_not_shared(int(detail.get("removed_rows") or 0))
        emit_audit_event(event, actor, detail=detail, **kwargs)

    return TrashPorts(
        get_backend_store=lambda: _state["backend_store"],
        auth_store=store,
        resolve_artifact_repository=resolve_run_artifact_repository,
        search_deleted_run_ids=lambda backend_store, experiment_ids: search_deleted_run_ids(backend_store, experiment_ids, fetch_all_experiments),
        emit=emit,
        replica_refusal=(
            "the tracking store reads from a replica, which cannot prove an experiment is gone; omit --apply for a dry run, "
            "or use `mlflow-oidc-auth trash cleanup`, or run the sweep where no read replica is configured"
        ),
        workspace_store_refusal=(
            "the workspace store is not MLflow's built-in one, whose listing may hide workspaces, so an experiment cannot be proven gone; "
            "omit --apply for a dry run, or use `mlflow-oidc-auth trash cleanup`"
        ),
    )


def _redacted(value: Any) -> Any:
    """``value`` with every URI credential in its strings masked (the structure is walked, so the JSON stays valid)."""
    if isinstance(value, str):
        return redact_uri_passwords(value)
    if isinstance(value, dict):
        return {key: _redacted(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redacted(item) for item in value]
    return value


def _print(document: Dict[str, Any]) -> None:
    """The one JSON document on stdout, with any URI credential in a string value masked as a last resort."""
    click.echo(json.dumps(_redacted(document), indent=2, default=str))


def _failed(result: TrashResult) -> bool:
    if result.body.get("dry_run"):
        return result.status_code != 200  # a dry run only reports; runs it would keep are information, not failure
    return result.status_code != 200 or any(result.body.get(key) for key in _FAILURE_LISTS)


_backend_options = [
    click.option("--backend-store-uri", default=None, help="Tracking store URI. Default: MLFLOW_BACKEND_STORE_URI."),
    click.option("--artifacts-destination", default=None, help="Artifact destination behind mlflow-artifacts: URIs. Default: MLFLOW_ARTIFACTS_DESTINATION."),
]


def _with_backend_options(func):
    for option in reversed(_backend_options):
        func = option(func)
    return func


@click.group()
def main() -> None:
    """Operator commands for MLflow Access Control, run in-process with the server's configuration."""


@main.group()
def trash() -> None:
    """Empty MLflow's trash and clean up the permission rows it leaves behind. Use instead of `mlflow gc`."""


@trash.command("cleanup")
@click.option("--older-than", default=None, help="Only entities in the trash for longer than this, e.g. 30d, 1d2h3m4s.")
@click.option("--run-ids", default=None, help="Comma-separated run ids to delete permanently (they must be in the trash).")
@click.option("--experiment-ids", default=None, help="Comma-separated experiment ids to delete permanently with their runs.")
@click.option("--dry-run", "dry_run", is_flag=True, default=False, help="Report what would be deleted (ids capped, with counts) and delete nothing.")
@click.option("--workspace", default=None, help="The workspace to clean (workspaces enabled only).")
@click.option(
    "--all-workspaces", is_flag=True, default=False, help="Clean every workspace. With workspaces disabled it is accepted and means the one unscoped cleanup."
)
@_with_backend_options
def cleanup(
    older_than: Optional[str],
    run_ids: Optional[str],
    experiment_ids: Optional[str],
    workspace: Optional[str],
    all_workspaces: bool,
    dry_run: bool,
    backend_store_uri: Optional[str],
    artifacts_destination: Optional[str],
) -> None:
    """Permanently delete trashed runs and experiments, then their permission rows (POST /oidc/trash/cleanup)."""
    if workspace and all_workspaces:
        raise click.UsageError("Cannot use --workspace and --all-workspaces together.")
    if older_than is not None:
        try:
            delta = parse_time_delta(older_than)
        except Exception:
            raise click.UsageError(f"Could not parse a time from '{older_than}'. Examples: 8h, 2d8h5m20s, 30d.")
        if delta <= 0:
            # Zero (or empty, as an unset $RETENTION expands) would select the whole trash.
            raise click.UsageError(
                f"--older-than '{older_than}' is empty or zero, which would delete the whole trash; give a duration such as 30d, or omit the option."
            )
    workspaces_enabled = _prepare_environment(backend_store_uri, artifacts_destination, need_hard_delete=True)
    if workspace and not workspaces_enabled:
        raise ConfigurationError("--workspace needs MLFLOW_ENABLE_WORKSPACES; workspaces are not enabled. (--all-workspaces is accepted either way.)")
    if all_workspaces and workspaces_enabled and (run_ids or experiment_ids):
        raise click.UsageError("--run-ids and --experiment-ids name entities of one workspace: use --workspace NAME, not --all-workspaces.")
    if workspaces_enabled and not (workspace or all_workspaces):
        raise ConfigurationError("Workspaces are enabled: pass --workspace NAME or --all-workspaces.")

    def run(name: Optional[str]) -> TrashResult:
        try:
            with _in_workspace(name):
                return cleanup_trash(CLI_ACTOR, older_than=older_than, run_ids=run_ids, experiment_ids=experiment_ids, ports=_ports(name), dry_run=dry_run)
        except Exception:
            logger.exception("Cleanup failed in workspace %s", name)
            return TrashResult(500, {"error": "Cleanup operation failed"})

    if not workspaces_enabled:
        result = run(None)
        _print(result.body)
        raise SystemExit(EXIT_FAILED if _failed(result) else EXIT_OK)

    listed = _list_workspaces()
    if workspace and workspace not in listed:
        raise ConfigurationError(f"Unknown workspace '{workspace}'. Known workspaces: {', '.join(listed)}.")
    names = listed if all_workspaces else [str(workspace)]
    results = {name: run(name) for name in names}
    _print({"workspaces": {name: result.body for name, result in results.items()}})
    raise SystemExit(EXIT_FAILED if any(_failed(r) for r in results.values()) else EXIT_OK)


@trash.command("sweep-permissions")
@click.option("--apply", "apply_", is_flag=True, default=False, help="Delete the orphaned rows. Without it nothing is deleted (dry run).")
@click.option("--max-pages", type=click.IntRange(min=1), default=50, show_default=True, help="Most sweep pages (1000 lookups each) to run.")
@_with_backend_options
def sweep_permissions_command(apply_: bool, max_pages: int, backend_store_uri: Optional[str], artifacts_destination: Optional[str]) -> None:
    """Remove permission rows of experiments that no longer exist (POST /oidc/trash/permissions/sweep)."""
    _prepare_environment(backend_store_uri, artifacts_destination)
    ports = _ports()
    pages: List[TrashResult] = []
    after: Optional[str] = None
    while True:
        result = sweep_permissions(CLI_ACTOR, dry_run=not apply_, after=after, ports=ports)
        if result.status_code != 200:
            # A refusal or a failure: say so, with what earlier pages already did.
            _print({"error": result.body.get("error"), "dry_run": not apply_, "pages": len(pages), "removed_rows": sum(p.body["removed_rows"] for p in pages)})
            raise SystemExit(EXIT_FAILED)
        pages.append(result)
        after = result.body.get("next_after")
        if not result.body.get("truncated") or not after or len(pages) >= max_pages:
            break

    last = pages[-1].body
    missing: List[str] = [e for p in pages for e in p.body["missing_experiments"]]
    unresolved: List[str] = [e for p in pages for e in p.body["unresolved_experiments"]]
    stopped_early = bool(last.get("truncated"))
    # Two different stops: the page limit (more to do, a cursor to continue from) and a page the sweep could not
    # get past (its budget ran out before it decided anything, so there is no cursor).
    stop_reason = None if not stopped_early else ("max_pages" if last.get("next_after") else "no_next_after")
    if unresolved:
        logger.warning("%d experiment(s) could not be proven gone or present and were kept: %s", len(unresolved), ", ".join(unresolved[:20]))
    _print(
        {
            "dry_run": not apply_,
            "pages": len(pages),
            "checked_experiments": sum(p.body["checked_experiments"] for p in pages),
            # Capped like the audit events: a sweep over a large store must not print an unbounded document.
            "missing_experiments": missing[:AUDIT_ID_SAMPLE],
            "missing_count": len(missing),
            "unresolved_experiments": unresolved[:AUDIT_ID_SAMPLE],
            "unresolved_count": len(unresolved),
            "lists_truncated": len(missing) > AUDIT_ID_SAMPLE or len(unresolved) > AUDIT_ID_SAMPLE,
            "truncated": stopped_early,
            "stop_reason": stop_reason,
            "next_after": last.get("next_after") if stopped_early else None,
            "removed_rows": sum(p.body["removed_rows"] for p in pages),
            "replica_reads": last.get("replica_reads"),
        }
    )
    if stop_reason == "max_pages":
        logger.warning("The sweep stopped at --max-pages=%d; run again with a higher limit to finish", max_pages)
    elif stop_reason == "no_next_after":
        stuck_after = pages[-2].body.get("next_after") if len(pages) > 1 else None
        logger.warning("The sweep could not continue past experiment %s; re-run", stuck_after if stuck_after else "(the first one)")
    raise SystemExit(EXIT_FAILED if stopped_early or (apply_ and unresolved) else EXIT_OK)


def run() -> None:
    """Entry point wrapper for setuptools console_scripts."""
    main()


if __name__ == "__main__":
    run()
