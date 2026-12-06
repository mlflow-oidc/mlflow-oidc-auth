from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from mlflow.entities import ViewType
from mlflow.entities.lifecycle_stage import LifecycleStage
from mlflow.exceptions import MlflowException
from mlflow.store.artifact.artifact_repository_registry import get_artifact_repository
from mlflow.tracking import _get_store

from mlflow_oidc_auth.audit import emit_audit_event
from mlflow_oidc_auth.dependencies import check_admin_permission
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.models.trash import (
    PermissionSweepResponse,
    TRASH_CLEANUP_ERROR_RESPONSES,
    TRASH_SWEEP_ERROR_RESPONSES,
    TRASH_ERROR_RESPONSES,
    DeletedExperimentListResponse,
    DeletedRunListResponse,
    RestoredExperimentResponse,
    RestoredRunResponse,
    TrashCleanupResponse,
)
from mlflow_oidc_auth.orphans import experiments_definitively_missing
from mlflow_oidc_auth.trash_cleanup import (
    AUDIT_ID_SAMPLE,
    TrashPorts,
    cleanup_trash,
    parse_time_delta,
    resolve_run_artifact_repository,
    search_deleted_run_ids,
    split_csv,
    sweep_permissions,
)
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils.data_fetching import fetch_all_experiments
from mlflow_oidc_auth.utils.pagination import NO_PAGE, PageQuery, paginate_with_headers

from ._prefix import TRASH_ROUTER_PREFIX

logger = get_logger()

trash_router = APIRouter(
    prefix=TRASH_ROUTER_PREFIX,
    tags=["trash"],
    responses={
        403: {"description": "Forbidden - Insufficient permissions"},
        404: {"description": "Resource not found"},
    },
)


EXPERIMENTS = "/experiments"
RUNS = "/runs"
CLEANUP = "/cleanup"
RESTORE_EXPERIMENT = f"{EXPERIMENTS}/{{experiment_id}}/restore"
RESTORE_RUN = f"{RUNS}/{{run_id}}/restore"
PERMISSIONS_SWEEP = "/permissions/sweep"
_AUDIT_ID_SAMPLE = AUDIT_ID_SAMPLE


@trash_router.get(
    EXPERIMENTS,
    response_model=DeletedExperimentListResponse,
    summary="List deleted experiments",
    description="Retrieves a list of deleted experiments in the MLflow tracking server.",
)
async def list_deleted_experiments(
    admin_username: str = Depends(check_admin_permission),
    page: PageQuery = NO_PAGE,
) -> JSONResponse:
    """
    List all deleted experiments.

    This endpoint returns all experiments that have been deleted (moved to trash).
    The requesting user must be an admin.

    Parameters:
    -----------
    admin_username : str
        The authenticated admin username (injected by dependency).
    page : PageParams
        Opt-in ``limit`` / ``offset`` / ``search`` on the experiment name (see
        ``utils/pagination.py``). The total is returned in ``X-Total-Count``.

    Returns:
    --------
    JSONResponse
        A JSON response containing a list of deleted experiments with their details.

    Raises:
    -------
    HTTPException
        403 - If the user does not have admin permissions.
    """
    try:
        deleted_experiments = fetch_all_experiments(view_type=ViewType.DELETED_ONLY)

        # Format the response data
        experiments_list = []
        for exp in deleted_experiments:
            experiment_data = {
                "experiment_id": exp.experiment_id,
                "name": exp.name,
                "lifecycle_stage": exp.lifecycle_stage,
                "artifact_location": exp.artifact_location,
                "tags": exp.tags if exp.tags else {},
                "creation_time": exp.creation_time,
                "last_update_time": exp.last_update_time,
            }
            experiments_list.append(experiment_data)

        experiments_list, headers = paginate_with_headers(experiments_list, key=lambda e: e["name"], params=page, tiebreak=lambda e: e["experiment_id"])

        logger.info(f"Admin user '{admin_username}' listed {len(experiments_list)} deleted experiments.")
        return JSONResponse(content={"deleted_experiments": experiments_list}, headers=headers)

    except Exception:
        logger.exception("Error listing deleted experiments for admin %s", admin_username)
        raise HTTPException(status_code=500, detail="Failed to retrieve deleted experiments")


@trash_router.get(
    RUNS,
    response_model=DeletedRunListResponse,
    responses=TRASH_ERROR_RESPONSES,
    summary="List deleted runs",
    description="Retrieves a list of deleted runs in the MLflow tracking server.",
)
async def list_deleted_runs(
    admin_username: str = Depends(check_admin_permission),
    experiment_ids: Optional[str] = Query(None, description="Comma-separated list of experiment IDs to scope deleted runs"),
    older_than: Optional[str] = Query(
        None,
        description="Only include runs deleted more than this duration ago (e.g., '1d2h', '7d').",
    ),
    page: PageQuery = NO_PAGE,
) -> JSONResponse:
    """
    List deleted runs with optional experiment and age filters.

    Parameters
    ----------
    admin_username : str
        The authenticated admin username (injected by dependency).
    experiment_ids : Optional[str]
        Comma-separated list of experiment IDs to filter runs by.
    older_than : Optional[str]
        Time window threshold; runs deleted more recently than this are excluded when the backend
        supports `_get_deleted_runs`.
    page : PageParams
        Opt-in ``limit`` / ``offset`` / ``search`` on the run name (see ``utils/pagination.py``).
        The total is returned in ``X-Total-Count``.

    Returns
    -------
    JSONResponse
        ``{"deleted_runs": [...]}``; 400 for an unparseable ``older_than``.

    Raises
    ------
    HTTPException
        500 when the runs cannot be read.
    """
    backend_store = _get_store()
    experiment_filter = split_csv(experiment_ids)

    try:
        time_delta = parse_time_delta(older_than) if older_than else 0
    except MlflowException as e:
        logger.error(f"Invalid time format '{older_than}': {str(e)}")
        return JSONResponse(status_code=400, content={"error": "Invalid time format"})

    try:
        run_ids: List[str] = []

        if hasattr(backend_store, "_get_deleted_runs"):
            run_ids = backend_store._get_deleted_runs(older_than=time_delta)
        else:
            # Fallback to search without age filtering when the backend lacks _get_deleted_runs. A
            # page that cannot be read fails the listing rather than show part of the trash.
            run_ids = search_deleted_run_ids(backend_store, experiment_filter or None, fetch_all_experiments)

        runs_payload = []
        for run_id in run_ids:
            try:
                run = backend_store.get_run(run_id)
            except Exception as exc:  # pragma: no cover - defensive log path
                logger.warning(f"Could not fetch run {run_id}: {str(exc)}")
                continue

            if run.info.lifecycle_stage != LifecycleStage.DELETED:
                continue
            if experiment_filter and run.info.experiment_id not in experiment_filter:
                continue

            runs_payload.append(
                {
                    "run_id": run.info.run_id,
                    "experiment_id": run.info.experiment_id,
                    "run_name": run.info.run_name,
                    "status": run.info.status,
                    "start_time": run.info.start_time,
                    "end_time": run.info.end_time,
                    "lifecycle_stage": run.info.lifecycle_stage,
                }
            )

        runs_payload, headers = paginate_with_headers(runs_payload, key=lambda r: r["run_name"], params=page, tiebreak=lambda r: r["run_id"])

        logger.info(
            f"Admin user '{admin_username}' listed {len(runs_payload)} deleted runs"
            f" (experiments filter: {experiment_filter or 'all'}, older_than: {older_than or 'not set'})."
        )
        return JSONResponse(content={"deleted_runs": runs_payload}, headers=headers)

    except Exception:
        logger.exception("Error listing deleted runs for admin %s", admin_username)
        raise HTTPException(status_code=500, detail="Failed to retrieve deleted runs")


@trash_router.post(
    CLEANUP,
    response_model=TrashCleanupResponse,
    responses=TRASH_CLEANUP_ERROR_RESPONSES,
    summary="Permanently delete trashed entities",
    description=(
        "Permanently deletes entities (experiments, runs) that are in the trash based on specified criteria. "
        "With `run_ids` or `experiment_ids`, only the named runs, and the named experiments with their own runs, are deleted; "
        "with neither, the whole trash is emptied (limited by `older_than` if given). "
        "The response is 200 even when some named entities were kept: they are listed in `failed_runs` and `failed_experiments`. "
        "An empty or malformed `older_than` (`older_than=`, `..d`) is a 400 `Invalid time format`; a zero duration such as `0d` is accepted "
        "deliberately (every trashed entity is old enough), which the `mlflow-oidc-auth trash cleanup` command refuses. "
        "A run whose artifact location may point outside the run's own root is kept and listed in `failed_runs` as "
        "`Refused artifact location (...)`."
    ),
)
async def permanently_delete_all_trashed_entities(
    admin_username: str = Depends(check_admin_permission),
    older_than: Optional[str] = Query(
        None,
        description="Remove entities older than the specified time limit (e.g., '1d2h3m4s', '7d'). Float values are supported.",
    ),
    run_ids: Optional[str] = Query(
        None,
        description="Comma-separated list of specific run IDs to permanently delete",
    ),
    experiment_ids: Optional[str] = Query(
        None,
        description="Comma-separated list of specific experiment IDs to permanently delete (including all their runs)",
    ),
) -> JSONResponse:
    """
    Permanently delete entities in the trash.

    This endpoint permanently deletes entities (experiments, runs) that are currently
    in the trash. The requesting user must be an admin. This is equivalent to
    MLflow's 'mlflow gc' command.

    Parameters:
    -----------
    admin_username : str
        The authenticated admin username (injected by dependency).
    older_than : Optional[str]
        Time limit for deletion (e.g., '1d', '2h', '30m', '1d2h3m4s').
    run_ids : Optional[str]
        Comma-separated list of specific run IDs to delete.
    experiment_ids : Optional[str]
        Comma-separated list of specific experiment IDs to delete.

    Returns:
    --------
    JSONResponse
        A JSON response indicating the result of the cleanup operation. It is 200 even when some
        entities were kept, which ``failed_runs`` and ``failed_experiments`` list. Every error,
        500 included, is ``{"error": ...}``; a 500 from a failed lookup of candidates means
        nothing was deleted.

    Raises:
    -------
    HTTPException
        403 - If the user does not have admin permissions.
    """
    result = cleanup_trash(admin_username, older_than=older_than, run_ids=run_ids, experiment_ids=experiment_ids, ports=_ports())
    return JSONResponse(status_code=result.status_code, content=result.body)


@trash_router.post(
    PERMISSIONS_SWEEP,
    response_model=PermissionSweepResponse,
    responses=TRASH_SWEEP_ERROR_RESPONSES,
    summary="Remove permission rows of experiments that no longer exist",
    description=(
        "Finds experiment and scorer grant rows whose experiment id is not in the tracking store (for example after "
        "`mlflow gc`) and, unless `dry_run` is true, deletes them. An id is removed only when every workspace "
        "reports it does not exist, in two passes over the same workspace set; any other answer or error keeps it, and it is listed in "
        "`unresolved_experiments`. The workspaces asked are the ones MLflow lists united with every workspace this plugin records "
        "grants for; if the listing changes between the passes, nothing is removed by that call. "
        "A trashed experiment still exists and is kept. Regex grants are patterns and are never touched. `dry_run` defaults to true. "
        "At most 1000 tracking-store lookups are made per call, over ids in ascending order (numeric when all ids are digits). "
        "When the budget runs out `truncated` is true and `next_after` is the last id fully decided: call again with `after=<next_after>` "
        "to continue with the ids after it. "
        "Only rows that existed when the sweep started are deleted. On stores that reuse experiment ids (SQLite), an id removed by `mlflow gc` "
        "and already reused by a new experiment looks like an existing experiment, so its stale grants cannot be told apart and are kept: "
        "run the sweep promptly, or use the cleanup endpoint instead of `mlflow gc`. "
        "A sweep with `dry_run=false` is refused with 409 when the tracking store reads from a read replica "
        "(a lagging replica says an experiment that was just created does not exist) and, with workspaces enabled, "
        "when the workspace store is not MLflow's built-in one (a third-party provider may hide workspaces from the listing); "
        "a dry run still works and sets `replica_reads` when a replica is configured, since its results may then include false positives."
    ),
)
def sweep_orphaned_experiment_permissions(
    admin_username: str = Depends(check_admin_permission),
    dry_run: bool = Query(True, description="Only report what would be removed (default). Pass false to delete."),
    after: Optional[str] = Query(None, description="Resume cursor: only experiment ids after this one are checked. Pass the previous response's `next_after`."),
) -> JSONResponse:
    """Remove grant rows that name experiments the tracking store no longer has.

    Parameters:
        admin_username: The authenticated admin username (injected by dependency).
        dry_run: When true (the default) nothing is deleted and no rows are snapshotted. False is refused with 409 when
            the tracking store reads from a replica or, with workspaces enabled, the workspace store is not MLflow's built-in one.
        after: The experiment id to resume after (the previous page's ``next_after``); None starts from the beginning.

    Returns:
        A ``PermissionSweepResponse`` body; a 409 ``{"error": ...}`` for a deleting sweep that cannot be trusted; a 500 ``{"error": ...}`` when the grant rows cannot be
        listed or deleted.

    Raises:
        Nothing: failures are returned as the 500 body.
    """
    result = sweep_permissions(admin_username, dry_run=dry_run, after=after, ports=_ports())
    return JSONResponse(status_code=result.status_code, content=result.body)


@trash_router.post(
    RESTORE_EXPERIMENT,
    response_model=RestoredExperimentResponse,
    responses=TRASH_ERROR_RESPONSES,
    summary="Restore a deleted experiment",
    description="Restores a soft-deleted experiment and all of its runs.",
)
async def restore_experiment(
    experiment_id: str,
    admin_username: str = Depends(check_admin_permission),
) -> JSONResponse:
    """
    Restore a deleted experiment.

    Parameters
    ----------
    experiment_id : str
        The experiment identifier to restore.
    admin_username : str
        The authenticated admin username (injected by dependency).
    """
    backend_store = _get_store()

    try:
        experiment = backend_store.get_experiment(experiment_id)
    except Exception as exc:
        logger.error(f"Experiment {experiment_id} not found for restore: {str(exc)}")
        return JSONResponse(status_code=404, content={"error": f"Experiment {experiment_id} not found"})

    if experiment.lifecycle_stage != LifecycleStage.DELETED:
        return JSONResponse(status_code=400, content={"error": "Experiment is not deleted"})

    try:
        backend_store.restore_experiment(experiment_id)
        restored = backend_store.get_experiment(experiment_id)
        logger.info(f"Admin user '{admin_username}' restored experiment {experiment_id}")
        emit_audit_event(
            "trash.restore",
            admin_username,
            resource_type="experiment",
            resource_id=experiment_id,
        )
        return JSONResponse(
            content={
                "experiment": {
                    "experiment_id": restored.experiment_id,
                    "name": restored.name,
                    "lifecycle_stage": restored.lifecycle_stage,
                    "last_update_time": restored.last_update_time,
                }
            }
        )
    except Exception:  # pragma: no cover - defensive log path
        logger.exception("Error restoring experiment %s", experiment_id)
        raise HTTPException(status_code=500, detail="Failed to restore experiment")


@trash_router.post(
    RESTORE_RUN,
    response_model=RestoredRunResponse,
    responses=TRASH_ERROR_RESPONSES,
    summary="Restore a deleted run",
    description="Restores a soft-deleted run.",
)
async def restore_run(
    run_id: str,
    admin_username: str = Depends(check_admin_permission),
) -> JSONResponse:
    """
    Restore a deleted run.

    Parameters
    ----------
    run_id : str
        Identifier of the run to restore.
    admin_username : str
        The authenticated admin username (injected by dependency).
    """
    backend_store = _get_store()

    try:
        run = backend_store.get_run(run_id)
    except Exception as exc:
        logger.error(f"Run {run_id} not found for restore: {str(exc)}")
        return JSONResponse(status_code=404, content={"error": f"Run {run_id} not found"})

    if run.info.lifecycle_stage != LifecycleStage.DELETED:
        return JSONResponse(status_code=400, content={"error": "Run is not deleted"})

    try:
        backend_store.restore_run(run_id)
        restored = backend_store.get_run(run_id)
        logger.info(f"Admin user '{admin_username}' restored run {run_id}")
        emit_audit_event(
            "trash.restore",
            admin_username,
            resource_type="run",
            resource_id=run_id,
        )
        return JSONResponse(
            content={
                "run": {
                    "run_id": restored.info.run_id,
                    "experiment_id": restored.info.experiment_id,
                    "run_name": restored.info.run_name,
                    "status": restored.info.status,
                    "lifecycle_stage": restored.info.lifecycle_stage,
                }
            }
        )
    except Exception:
        logger.exception("Error restoring run %s", run_id)
        raise HTTPException(status_code=500, detail="Failed to restore run")


def _ports() -> TrashPorts:
    """The collaborators of a trash operation, read from this module's names at call time."""
    return TrashPorts(
        get_backend_store=_get_store,
        auth_store=store,
        resolve_artifact_repository=lambda uri: resolve_run_artifact_repository(uri, get_artifact_repository),
        search_deleted_run_ids=lambda backend_store, experiment_ids: search_deleted_run_ids(backend_store, experiment_ids, fetch_all_experiments),
        emit=emit_audit_event,
        definitively_missing=experiments_definitively_missing,
        audit_id_sample=_AUDIT_ID_SAMPLE,
    )
