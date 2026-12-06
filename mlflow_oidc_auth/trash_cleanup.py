"""Emptying MLflow's trash and sweeping orphaned permission rows, as plain functions.

The admin routes in :mod:`mlflow_oidc_auth.routers.trash` and the ``mlflow-oidc-auth trash`` command
(:mod:`mlflow_oidc_auth.admin_cli`) both run the code here, so they cannot drift apart. Nothing in this
module knows about HTTP: each function takes the acting name and the request parameters and returns a
:class:`TrashResult`, the status the route answers with and the body it sends.

The collaborators (tracking store, auth store, artifact resolution, audit sink) arrive in a
:class:`TrashPorts`, which the route builds per call from its own module globals and the command builds
from the process it configured.
"""

import os
import posixpath
import re
import urllib.parse
import warnings
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from mlflow.entities import ViewType
from mlflow.entities.lifecycle_stage import LifecycleStage
from mlflow.exceptions import InvalidUrlException, MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE
from mlflow.store.artifact.artifact_repo import ArtifactRepository
from mlflow.store.artifact.artifact_repository_registry import get_artifact_repository
from mlflow.utils.time import get_current_time_millis

from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.orphans import (
    experiments_definitively_missing,
    order_experiment_ids,
    read_replica_configured,
    sweep_workspaces,
    workspace_listing_is_authoritative,
)

logger = get_logger()

#: Most experiment ids an audit event carries; the event also states the total and whether it was cut.
AUDIT_ID_SAMPLE = 100

REPLICA_REFUSAL = (
    "the tracking store reads from a replica, which cannot prove an experiment is gone; run with dry_run=true and remove rows "
    "from the cleanup endpoint, or run the sweep against a server without a read replica"
)
WORKSPACE_STORE_REFUSAL = (
    "the workspace store is not MLflow's built-in one, whose listing may hide workspaces, so an experiment cannot be proven gone; "
    "run with dry_run=true and remove rows from the cleanup endpoint"
)


@dataclass(frozen=True)
class TrashResult:
    """What a trash operation answers: the HTTP status the route uses and the JSON body."""

    status_code: int
    body: Dict[str, Any]


@dataclass(frozen=True)
class TrashPorts:
    """The collaborators of a trash operation.

    Attributes:
        get_backend_store: Returns MLflow's tracking store (called inside the operation, so a failure is a 500 result).
        auth_store: This plugin's store, which holds the permission rows.
        resolve_artifact_repository: Maps a run's artifact URI to the repository to delete from.
        search_deleted_run_ids: ``(backend_store, experiment_ids or None) -> run ids`` of the deleted runs.
        emit: The audit sink, ``emit(event, actor, resource_type=..., detail=...)``.
        definitively_missing: ``experiments_definitively_missing``, injectable so a test can drive the sweep.
        audit_id_sample: Most experiment ids an audit event lists.
        replica_refusal: The 409 text for a deleting sweep against a read replica (the route's own wording by default).
        workspace_store_refusal: The 409 text for a deleting sweep when the workspace store is not MLflow's built-in one.
    """

    get_backend_store: Callable[[], Any]
    auth_store: Any
    resolve_artifact_repository: Callable[[str], Any]
    search_deleted_run_ids: Callable[[Any, Optional[List[str]]], List[str]]
    emit: Callable[..., None]
    # default_factory, not a bare function default: a function stored on the class reads as a method there.
    definitively_missing: Callable[..., Any] = field(default_factory=lambda: experiments_definitively_missing)
    audit_id_sample: int = AUDIT_ID_SAMPLE
    replica_refusal: str = REPLICA_REFUSAL
    workspace_store_refusal: str = WORKSPACE_STORE_REFUSAL


def capped_ids(ids: List[str], sample: int = AUDIT_ID_SAMPLE) -> dict:
    """The audit-event fragment for a possibly long id list: a capped sample plus a truncation flag.

    Parameters:
        ids: The experiment ids.
        sample: The most ids to keep.

    Returns:
        ``{"experiment_ids": [...], "experiment_ids_truncated": bool}``.
    """
    return {"experiment_ids": list(ids[:sample]), "experiment_ids_truncated": len(ids) > sample}


def cleanup_trash(
    actor: str, *, older_than: Optional[str], run_ids: Optional[str], experiment_ids: Optional[str], ports: TrashPorts, dry_run: bool = False
) -> TrashResult:
    """Permanently delete trashed runs and experiments, then the permission rows of the experiments.

    Parameters:
        actor: Who is acting, for the log and the audit events.
        older_than: Time limit such as ``"1d2h3m4s"``; None for no limit.
        run_ids: Comma-separated run ids to delete; None when not limiting to runs.
        experiment_ids: Comma-separated experiment ids to delete with their runs; None when not limiting to experiments.
        ports: The collaborators.
        dry_run: Report what would be deleted (``would_delete_runs`` / ``would_delete_experiments``, ids capped with counts,
            runs that would be kept in ``failed_runs``) and delete nothing: no artifact, no row, no audit event.

    Returns:
        The status and body the cleanup route answers with. 200 even when some named entities were kept (they are
        in ``failed_runs`` / ``failed_experiments``); 400/404 for a bad request; 500 for a failed lookup, before
        anything was deleted.
    """
    try:
        backend_store = ports.get_backend_store()

        if not hasattr(backend_store, "_hard_delete_run"):
            logger.error("Backend store does not support hard deletion of runs")
            return TrashResult(400, {"error": "Backend store does not support permanent deletion of runs"})

        skip_experiments = False
        if not hasattr(backend_store, "_hard_delete_experiment"):
            warnings.warn(
                "The backend store does not allow hard-deleting experiments. Experiments will be skipped.",
                FutureWarning,
                stacklevel=2,
            )
            skip_experiments = True
            logger.warning("Backend store does not support hard deletion of experiments - skipping experiments")

        # Parse time delta if older_than is provided
        time_delta = 0
        if older_than is not None:
            try:
                if not older_than.strip():
                    # An empty value matches the duration pattern as zero and would mean "no limit": a caller with
                    # an unset variable would empty the whole trash. Omit the parameter for that.
                    raise MlflowException("older_than is empty", error_code=INVALID_PARAMETER_VALUE)
                time_delta = parse_time_delta(older_than)
            except MlflowException as e:
                logger.error(f"Invalid time format '{older_than}': {str(e)}")
                return TrashResult(400, {"error": "Invalid time format"})

        # Neither run_ids nor experiment_ids given ("empty trash"): sweep every trashed run and
        # experiment. Naming either limits the call to what was named, plus the named experiments'
        # own runs - a trashed run or experiment elsewhere must stay restorable (#484). A parameter
        # that is present but names nothing (``run_ids=``) deletes nothing; it never empties the
        # trash. Both sweeps below are driven by this one flag so they cannot disagree.
        empty_trash = run_ids is None and experiment_ids is None
        named_experiment_ids = split_csv(experiment_ids)
        time_threshold = get_current_time_millis() - time_delta

        # The named experiments are checked first: it is cheap, and an unknown or active experiment
        # is the same 404/400 on every store, whatever a later lookup would do.
        if named_experiment_ids:
            experiments = []
            for exp_id in named_experiment_ids:
                try:
                    exp = backend_store.get_experiment(exp_id)
                    experiments.append(exp)
                except Exception as e:
                    logger.error(f"Could not fetch experiment {exp_id}: {str(e)}")
                    return TrashResult(404, {"error": f"Experiment {exp_id} not found"})

            # Ensure experiments are deleted
            active_experiment_ids = [e.experiment_id for e in experiments if e.lifecycle_stage != LifecycleStage.DELETED]
            if active_experiment_ids:
                return TrashResult(400, {"error": f"Experiments {active_experiment_ids} are not in deleted lifecycle stage"})

            # Check age requirements
            if older_than:
                non_old_experiment_ids = [e.experiment_id for e in experiments if e.last_update_time is None or e.last_update_time >= time_threshold]
                if non_old_experiment_ids:
                    return TrashResult(400, {"error": f"Experiments {non_old_experiment_ids} are not older than {older_than}"})

        # Get deleted runs that match the time criteria: the empty-trash candidates, and the age
        # check below. Neither is needed otherwise, so the scan over every trashed run is skipped.
        # Without it the call cannot tell which runs to empty or which are old enough, so it stops
        # before deleting anything rather than report every run as "not older than" or empty only
        # part of the trash.
        deleted_run_ids_older_than: Set[str] = set()
        if empty_trash or older_than:
            if hasattr(backend_store, "_get_deleted_runs"):
                try:
                    deleted_run_ids_older_than = set(backend_store._get_deleted_runs(older_than=time_delta))
                except Exception:
                    logger.exception("Could not fetch deleted runs by time criteria")
                    raise CandidateLookupError("Failed to retrieve deleted runs")
            elif older_than:
                # Without _get_deleted_runs a run's deletion time cannot be read at all.
                return TrashResult(400, {"error": "Backend store does not support older_than for runs"})
            else:
                # Same fallback as listing deleted runs: every experiment's deleted runs.
                deleted_run_ids_older_than = set(ports.search_deleted_run_ids(backend_store, None))

        target_run_ids = list(deleted_run_ids_older_than) if empty_trash else split_csv(run_ids)

        # Handle experiment deletion
        target_experiment_ids: List[str] = []
        failed_experiments: List[dict] = []
        if named_experiment_ids:
            candidate_experiment_ids = named_experiment_ids
        elif empty_trash:
            # Sweep every deleted experiment. When run_ids is given without experiment_ids (e.g. the
            # UI's "delete selected runs"), there is none - the caller asked for specific runs only.
            filter_string = f"last_update_time < {time_threshold}" if older_than else None
            experiment_list = fetch_all_pages(
                lambda token: backend_store.search_experiments(view_type=ViewType.DELETED_ONLY, filter_string=filter_string, page_token=token),
                "Failed to retrieve deleted experiments",
            )
            candidate_experiment_ids = [exp.experiment_id for exp in experiment_list]
        else:
            candidate_experiment_ids = []

        if skip_experiments:
            # Neither these experiments nor their runs are touched: report them rather than answer as
            # if they were deleted, whether they were named or found by emptying the trash.
            failed_experiments = [{"experiment_id": exp_id, "error": "Store cannot permanently delete experiments"} for exp_id in candidate_experiment_ids]
        else:
            target_experiment_ids = candidate_experiment_ids

        # Get runs from target experiments
        if target_experiment_ids:
            target_run_ids.extend(ports.search_deleted_run_ids(backend_store, target_experiment_ids))

        if dry_run:
            return _dry_run_result(backend_store, target_run_ids, target_experiment_ids, failed_experiments, older_than, deleted_run_ids_older_than, ports)

        # Snapshot the grant rows of every target experiment once, before anything at all is deleted
        # (runs included): only rows that existed now are removed later, so a new experiment that reuses
        # an id (SQLite) keeps its creator's grant. If the rows cannot be read nothing is deleted: a
        # delete whose permission rows cannot be scoped is not worth the risk of a stale or over-broad
        # cleanup.
        grant_snapshot: Dict[str, Dict[str, List[int]]] = {}
        if target_experiment_ids:
            try:
                grant_snapshot = ports.auth_store.snapshot_experiment_grant_rows(list(target_experiment_ids))
            except Exception:
                logger.exception("Could not snapshot the permission rows of %d trashed experiments; nothing will be deleted", len(target_experiment_ids))
                raise CandidateLookupError("Could not read permission rows; nothing was deleted")

        # Delete runs
        deleted_runs = []
        failed_runs = []

        for run_id in set(target_run_ids):
            try:
                run = backend_store.get_run(run_id)

                # Validate run is deleted
                if run.info.lifecycle_stage != LifecycleStage.DELETED:
                    failed_runs.append(
                        {
                            "run_id": run_id,
                            "error": "Run is not in deleted lifecycle stage",
                        }
                    )
                    continue

                # Check age requirement
                if older_than and run_id not in deleted_run_ids_older_than:
                    failed_runs.append(
                        {
                            "run_id": run_id,
                            "error": f"Run is not older than {older_than}",
                        }
                    )
                    continue

                # Delete artifacts. Resolve proxied `mlflow-artifacts:` URIs to this server's
                # configured artifact destination first (see _resolve_run_artifact_repository) so
                # that hard-deleting the run's metadata does not orphan artifacts we never
                # actually removed.
                try:
                    check_artifact_uri(run.info.artifact_uri, run_id)
                    artifact_repo = ports.resolve_artifact_repository(run.info.artifact_uri)
                    artifact_repo.delete_artifacts()
                except ArtifactLocationRefused as e:
                    # The URI may name a place that is not this run's: nothing is deleted, and the run is kept.
                    logger.error(f"Refused the artifact location of run {run_id}: {str(e)}")
                    failed_runs.append({"run_id": run_id, "error": e.reason})
                    continue
                except InvalidUrlException as e:
                    # The artifact URI itself is malformed or uses an unsupported scheme, so
                    # there is no storage location to act on - matches `mlflow gc`'s own
                    # behavior of bypassing artifact deletion and continuing.
                    logger.warning(f"Could not delete artifacts for run {run_id}: {str(e)}")
                except Exception as e:
                    # A real resolution or deletion failure: the artifacts may still exist.
                    # Fail safe by keeping the run's metadata and reporting the failure instead
                    # of hard-deleting a run whose artifacts were not actually removed.
                    logger.error(f"Error deleting artifacts for run {run_id}: {str(e)}")
                    failed_runs.append({"run_id": run_id, "error": "Failed to delete artifacts"})
                    continue

                # Hard delete the run
                backend_store._hard_delete_run(run_id)
                deleted_runs.append(run_id)
                logger.info(f"Permanently deleted run {run_id}")

            except Exception as e:
                logger.error(f"Error deleting run {run_id}: {str(e)}")
                # The client gets a fixed, classified message; the exception text stays in the
                # server log above because it can carry store or storage internals.
                not_found = isinstance(e, MlflowException) and e.error_code == "RESOURCE_DOES_NOT_EXIST"
                failed_runs.append({"run_id": run_id, "error": "Run not found" if not_found else "Failed to delete run"})

        # Delete experiments
        deleted_experiments = []
        failed_permission_cleanups: List[dict] = []

        if not skip_experiments:
            for experiment_id in target_experiment_ids:
                # A run can be kept above for many reasons (artifact deletion failure, age
                # requirement not met, wrong lifecycle stage, or a get_run error). Rather than track every one of those paths individually, check
                # directly, right before hard-deleting the experiment, whether it still owns
                # any run at all: MLflow's SqlRun -> SqlExperiment relationship cascades on
                # delete, so hard-deleting an experiment that still has a run - kept for any
                # reason - would delete that run's metadata along with it.
                try:
                    remaining_runs = backend_store.search_runs(
                        experiment_ids=[experiment_id],
                        filter_string="",
                        run_view_type=ViewType.ALL,
                        max_results=1,
                    )
                except Exception as e:
                    # Can't confirm the experiment has no runs left - fail safe and skip it
                    # rather than risk cascading a hard delete onto a run we never checked.
                    logger.error(f"Could not verify experiment {experiment_id} has no remaining runs: {str(e)}")
                    failed_experiments.append({"experiment_id": experiment_id, "error": "Could not verify no runs remain"})
                    continue

                if remaining_runs:
                    logger.warning(f"Skipping hard delete of experiment {experiment_id}: run(s) remain")
                    failed_experiments.append({"experiment_id": experiment_id, "error": "Run(s) remain in this experiment"})
                    continue

                try:
                    backend_store._hard_delete_experiment(experiment_id)
                    deleted_experiments.append(experiment_id)
                    logger.info(f"Permanently deleted experiment {experiment_id}")
                except Exception as e:
                    logger.error(f"Error deleting experiment {experiment_id}: {str(e)}")
                    failed_experiments.append({"experiment_id": experiment_id, "error": "Failed to delete experiment"})

            # One batched delete for the experiments actually hard-deleted that had rows: at most one
            # permission-cache flush per call, none when there is nothing to remove. A failure must not
            # undo or hide the successful deletes, so it is reported separately and the sweep endpoint
            # can finish the job later.
            deleted_set = set(deleted_experiments)
            with_rows = sorted({eid for per_experiment in grant_snapshot.values() for eid in per_experiment if eid in deleted_set})
            if with_rows:
                try:
                    removed = ports.auth_store.delete_experiment_grant_rows(grant_snapshot, only_experiments=with_rows)
                    if removed:
                        ports.emit(
                            "trash.permissions_cleanup",
                            actor,
                            resource_type="experiment_permission",
                            detail={"removed_rows": removed, "experiments_with_rows": len(with_rows), **capped_ids(with_rows, ports.audit_id_sample)},
                        )
                except Exception:
                    logger.exception("Could not remove the permission rows of %d permanently deleted experiments", len(with_rows))
                    failed_permission_cleanups.extend({"experiment_id": eid, "error": "Failed to remove permission rows"} for eid in with_rows)

        # Prepare response
        response_data = {
            "deleted_runs": deleted_runs,
            "deleted_experiments": deleted_experiments,
            "total_deleted_runs": len(deleted_runs),
            "total_deleted_experiments": len(deleted_experiments),
        }

        if failed_runs:
            response_data["failed_runs"] = failed_runs

        if failed_experiments:
            response_data["failed_experiments"] = failed_experiments

        if failed_permission_cleanups:
            response_data["failed_permission_cleanups"] = failed_permission_cleanups

        logger.info(f"Actor '{actor}' completed cleanup: " f"{len(deleted_runs)} runs, {len(deleted_experiments)} experiments deleted")

        ports.emit(
            "trash.cleanup",
            actor,
            resource_type="trash",
            detail={
                "deleted_runs_count": len(deleted_runs),
                "deleted_experiments_count": len(deleted_experiments),
                "older_than": older_than,
            },
        )

        return TrashResult(200, response_data)

    except CandidateLookupError as e:
        # Raised before anything was deleted.
        return TrashResult(500, {"error": e.message})
    except Exception:
        logger.exception("Error in cleanup operation for actor %s", actor)
        return TrashResult(500, {"error": "Cleanup operation failed"})


def _dry_run_result(
    backend_store: Any,
    target_run_ids: List[str],
    target_experiment_ids: List[str],
    failed_experiments: List[dict],
    older_than: Optional[str],
    old_enough_run_ids: Set[str],
    ports: TrashPorts,
) -> TrashResult:
    """What a cleanup would delete, judged by the checks a real one makes before each run, without deleting anything."""
    would_runs: List[str] = []
    failed_runs: List[dict] = []
    for run_id in sorted(set(target_run_ids)):
        try:
            run = backend_store.get_run(run_id)
            if run.info.lifecycle_stage != LifecycleStage.DELETED:
                failed_runs.append({"run_id": run_id, "error": "Run is not in deleted lifecycle stage"})
            elif older_than and run_id not in old_enough_run_ids:
                failed_runs.append({"run_id": run_id, "error": f"Run is not older than {older_than}"})
            else:
                try:
                    check_artifact_uri(run.info.artifact_uri, run_id)
                except ArtifactLocationRefused as e:
                    failed_runs.append({"run_id": run_id, "error": e.reason})
                    continue
                except InvalidUrlException:
                    pass  # a real cleanup skips the artifacts of such a run and deletes the run
                would_runs.append(run_id)
        except Exception as e:
            not_found = isinstance(e, MlflowException) and e.error_code == "RESOURCE_DOES_NOT_EXIST"
            failed_runs.append({"run_id": run_id, "error": "Run not found" if not_found else "Failed to read run"})
    sample = ports.audit_id_sample
    body: Dict[str, Any] = {
        "dry_run": True,
        "would_delete_runs": would_runs[:sample],
        "would_delete_runs_count": len(would_runs),
        "would_delete_experiments": list(target_experiment_ids[:sample]),
        "would_delete_experiments_count": len(target_experiment_ids),
        "lists_truncated": len(would_runs) > sample or len(target_experiment_ids) > sample,
    }
    if failed_runs:
        body["failed_runs"] = failed_runs
    if failed_experiments:
        body["failed_experiments"] = failed_experiments
    return TrashResult(200, body)


def sweep_permissions(actor: str, *, dry_run: bool, after: Optional[str], ports: TrashPorts) -> TrashResult:
    """Remove grant rows that name experiments the tracking store no longer has.

    Parameters:
        actor: Who is acting, for the log and the audit event.
        dry_run: When true nothing is deleted and no rows are snapshotted. False is refused (409) when the tracking
            store reads from a replica or, with workspaces enabled, the workspace store is not MLflow's built-in one.
        after: The experiment id to resume after (the previous page's ``next_after``); None starts from the beginning.
        ports: The collaborators.

    Returns:
        The ``PermissionSweepResponse`` body with 200; a 409 ``{"error": ...}`` for a deleting sweep that cannot be
        trusted; a 500 ``{"error": ...}`` when the grant rows cannot be listed or deleted.
    """
    replica_reads = read_replica_configured()
    if not dry_run:
        # Fail closed before anything is read or snapshotted: these two setups cannot prove an experiment is gone.
        if replica_reads:
            return TrashResult(409, {"error": ports.replica_refusal})
        if not workspace_listing_is_authoritative():
            return TrashResult(409, {"error": ports.workspace_store_refusal})
    try:
        page_ids = order_experiment_ids(ports.auth_store.list_experiment_ids_with_grants(), after)
        # A real sweep snapshots the rows before any tracking-store lookup and deletes only those rows: a
        # grant created afterwards (an experiment id reused by a new experiment) is never touched. A dry
        # run deletes nothing, so it takes no snapshot.
        snapshot = {} if dry_run else ports.auth_store.snapshot_experiment_grant_rows(page_ids)
        workspaces = sweep_workspaces(ports.auth_store)
        first = ports.definitively_missing(page_ids, workspaces)
        missing_set, unresolved_set = set(first.missing), set(first.unresolved)
        removed = 0
        if missing_set and not dry_run:
            # Confirm again right before deleting, over the workspaces as they are now: an id that exists by
            # now (moved between workspaces, or recreated) is dropped, and if the workspace set changed
            # since the first pass nothing is confirmed. The confirmation has its own budget, sized to the
            # candidates alone, so it never eats into the next page's.
            candidates = order_experiment_ids(missing_set)
            confirm_workspaces = sweep_workspaces(ports.auth_store)
            if confirm_workspaces is None or confirm_workspaces != workspaces:
                unresolved_set |= missing_set
                missing_set = set()
            else:
                confirmed = ports.definitively_missing(candidates, confirm_workspaces, limit=len(candidates) * len(confirm_workspaces.checked))
                # An id the confirmation could not settle is kept, and reported as unresolved.
                unresolved_set |= confirmed.unresolved
                missing_set = set(confirmed.missing)
            if missing_set:
                removed = ports.auth_store.delete_experiment_grant_rows(snapshot, only_experiments=missing_set)
        missing, unresolved = order_experiment_ids(missing_set), order_experiment_ids(unresolved_set)
    except Exception:
        logger.exception("Error sweeping orphaned experiment permissions for actor %s", actor)
        return TrashResult(500, {"error": "Permission sweep failed"})

    logger.info(f"Actor '{actor}' swept experiment permissions (dry_run={dry_run}): {len(missing)} missing experiments, {removed} rows removed")
    ports.emit(
        "trash.permissions_sweep",
        actor,
        resource_type="experiment_permission",
        detail={
            "dry_run": dry_run,
            "missing_count": len(missing),
            "unresolved_count": len(unresolved),
            "truncated": first.truncated,
            "next_after": first.next_after,
            "after": after,
            "removed_rows": removed,
            **capped_ids(missing, ports.audit_id_sample),
        },
    )
    return TrashResult(
        200,
        {
            "dry_run": dry_run,
            "checked_experiments": first.checked,
            "missing_experiments": missing,
            "unresolved_experiments": unresolved,
            "truncated": first.truncated,
            "next_after": first.next_after,
            "removed_rows": removed,
            "replica_reads": replica_reads,
        },
    )


def parse_time_delta(older_than: str) -> int:
    """Parse a duration such as ``"1d2h3m4s"`` into milliseconds.

    Parameters:
        older_than: A duration in the form ``#d#h#m#s``; each part is optional and may be fractional.

    Returns:
        The duration in milliseconds (0 for an empty string, which callers must treat with care).

    Raises:
        MlflowException: ``INVALID_PARAMETER_VALUE`` when the text is not a duration or a number in it is malformed or too large.
    """
    regex = re.compile(r"^((?P<days>[\.\d]+?)d)?((?P<hours>[\.\d]+?)h)?((?P<minutes>[\.\d]+?)m)" r"?((?P<seconds>[\.\d]+?)s)?$")
    parts = regex.match(older_than)
    if parts is None:
        raise MlflowException(
            f"Could not parse any time information from '{older_than}'. " "Examples of valid strings: '8h', '2d8h5m20s', '2m4s'",
            error_code=INVALID_PARAMETER_VALUE,
        )
    try:
        time_params = {name: float(param) for name, param in parts.groupdict().items() if param}
        time_delta = int(timedelta(**time_params).total_seconds() * 1000)
    except (ValueError, OverflowError):
        # The pattern lets through numbers float() rejects ("..d", "1.2.3d") or that overflow a timedelta.
        raise MlflowException(f"Could not parse a number in '{older_than}'.", error_code=INVALID_PARAMETER_VALUE)
    return time_delta


def split_csv(raw: Optional[str]) -> List[str]:
    """Split a comma-separated query parameter into trimmed, non-empty, distinct values, in order.

    Parameters:
        raw: The raw parameter, or None.

    Returns:
        The values, in order of first appearance; an empty list for None or an empty string.
    """
    if not raw:
        return []
    return list(dict.fromkeys(value.strip() for value in raw.split(",") if value.strip()))


class CandidateLookupError(Exception):
    """A lookup of cleanup candidates failed; ``message`` is the client-facing reason."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def fetch_all_pages(fetch_page: Callable[[Optional[str]], Any], error: str) -> List[Any]:
    """Collect every page of a paged store search.

    Parameters:
        fetch_page: Returns the page for a page token (None for the first page).
        error: The client-facing reason if the pages cannot all be fetched.

    Returns:
        The items of every page, in order.

    Raises:
        CandidateLookupError: With ``error``, when a page fails or the store hands back a page
            token it already gave - a partial list must never be taken for the whole.
    """
    items: List[Any] = []
    seen_tokens: Set[str] = set()
    token = None
    while True:
        try:
            page = fetch_page(token)
        except Exception:
            logger.exception(error)
            raise CandidateLookupError(error)
        items.extend(page)
        # Only a real page token continues; anything else (a store that pages differently) ends
        # the search.
        token = getattr(page, "token", None)
        if not isinstance(token, str) or not token:
            return items
        if token in seen_tokens:
            logger.error(f"{error}: the store repeated a page token")
            raise CandidateLookupError(error)
        seen_tokens.add(token)


def search_deleted_run_ids(backend_store: Any, experiment_ids: Optional[List[str]], list_experiments: Callable[..., List[Any]]) -> List[str]:
    """The ids of the deleted runs of ``experiment_ids``, or of every experiment when None (listed with ``list_experiments``).

    Parameters:
        backend_store: MLflow's tracking store.
        experiment_ids: The experiments to look in; None for every experiment.
        list_experiments: Lists every experiment, ``(view_type=...) -> experiments``.

    Returns:
        The run ids.

    Raises:
        CandidateLookupError: When the experiments or any page of runs cannot be read.
    """
    if experiment_ids is None:
        try:
            experiment_ids = [exp.experiment_id for exp in list_experiments(view_type=ViewType.ALL)]
        except Exception:
            logger.exception("Could not list experiments")
            raise CandidateLookupError("Failed to retrieve deleted runs")
    if not experiment_ids:
        return []
    runs = fetch_all_pages(
        lambda token: backend_store.search_runs(
            experiment_ids=experiment_ids,
            filter_string="",
            run_view_type=ViewType.DELETED_ONLY,
            page_token=token,
        ),
        "Failed to retrieve deleted runs",
    )
    return [run.info.run_id for run in runs]


#: What a run is reported with when its artifact location is refused (distinct from a deletion that failed).
REFUSED_ARTIFACT_LOCATION = "Refused artifact location (path escapes the run's root)"
REFUSED_ARTIFACT_HOST = "Refused artifact location (file host is not local)"


class ArtifactLocationRefused(MlflowException):
    """A run's artifact URI may point outside the run's own artifact root; ``reason`` is what the run is reported with."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message, error_code=INVALID_PARAMETER_VALUE)
        self.reason = reason


def _decoded_path(path: str) -> str:
    """``path`` percent-decoded until stable (at most three rounds, so ``%252e%252e`` is seen), with ``\\`` as ``/``."""
    for _ in range(3):
        decoded = urllib.parse.unquote(path)
        if decoded == path:
            break
        path = decoded
    return path.replace("\\", "/")


def _walk_segments(path: str) -> Tuple[List[str], List[str]]:
    """Resolve ``.`` and ``..`` in a path by walking its segments.

    Unlike ``posixpath.normpath`` this never clamps a ``..`` at the root: one that would pop past the start of the
    path is an escape, because a path that is later joined onto a destination root would leave it.

    Parameters:
        path: The path, percent-decoded already.

    Returns:
        ``(raw, resolved)``: the non-empty segments as written (doubled and trailing slashes drop out) and the
        segments after ``.`` and ``..`` are resolved.

    Raises:
        ArtifactLocationRefused: A ``..`` pops past the start of the path.
    """
    raw = [segment for segment in path.split("/") if segment]
    resolved: List[str] = []
    for segment in raw:
        if segment == ".":
            continue
        if segment == "..":
            if not resolved:
                raise ArtifactLocationRefused("Refusing to delete artifacts: the artifact URI climbs above its own root.", REFUSED_ARTIFACT_LOCATION)
            resolved.pop()
            continue
        resolved.append(segment)
    return raw, resolved


def _refuse_unsafe_parts(artifact_uri: str) -> None:
    """Refuse an empty URI, or one with a query or fragment (``file:///d/x?/1/<run>/artifacts`` resolves to ``/d/x``).

    Raises:
        ArtifactLocationRefused: The URI is empty or has a ``?`` or ``#`` component.
    """
    if not artifact_uri or not artifact_uri.strip():
        raise ArtifactLocationRefused("Refusing to delete artifacts: the artifact URI is empty.", REFUSED_ARTIFACT_LOCATION)
    parsed = urllib.parse.urlparse(artifact_uri)
    if parsed.query or parsed.fragment or "?" in artifact_uri or "#" in artifact_uri:
        raise ArtifactLocationRefused("Refusing to delete artifacts: the artifact URI has a query or fragment.", REFUSED_ARTIFACT_LOCATION)


def check_artifact_uri(artifact_uri: str, run_id: str) -> None:
    """Refuse an artifact URI that does not stay inside the run's own artifact root.

    The path is percent-decoded (repeatedly, ``\\`` counting as ``/``) and walked segment by segment. A URI without
    ``..`` segments is as MLflow wrote it and is accepted (trailing and doubled slashes are ignored). One with ``..`` is
    refused when a ``..`` would pop past the start of the path, or when, once ``.`` and ``..`` are resolved, the path no
    longer ends with the same ``<experiment>/<run_id>/artifacts`` it names. So ``s3://bucket/a/../b/<exp>/<run>/artifacts``
    and ``file:///data/mlruns/../mlruns/1/<run>/artifacts`` are the run's own root; ``mlflow-artifacts:/../1/<run>/artifacts``,
    anything that climbs out of the root and anything that lands in another run's are refused. A ``file:`` URI naming a
    host other than ``localhost`` is refused.

    Parameters:
        artifact_uri: The run's artifact URI, as the backend store returned it.
        run_id: The run being deleted.

    Raises:
        ArtifactLocationRefused: When the URI is empty, has a query or fragment, or may point outside the run's own artifact root.
    """
    _refuse_unsafe_parts(artifact_uri)
    parsed = urllib.parse.urlparse(artifact_uri)
    if parsed.scheme == "file" and parsed.netloc not in ("", "localhost"):
        raise ArtifactLocationRefused("Refusing to delete artifacts: the artifact URI names a remote file host.", REFUSED_ARTIFACT_HOST)
    raw, resolved = _walk_segments(_decoded_path(parsed.path))
    if ".." not in raw:
        return
    if resolved[-3:] != raw[-3:] or resolved[-2:] != [run_id, "artifacts"]:
        raise ArtifactLocationRefused("Refusing to delete artifacts: the artifact URI leaves the run's own artifact root.", REFUSED_ARTIFACT_LOCATION)


def resolve_run_artifact_repository(artifact_uri: str, get_repository: Optional[Callable[[str], ArtifactRepository]] = None) -> ArtifactRepository:
    """Resolve the artifact repository backing a run's artifact root.

    A proxied ``mlflow-artifacts:`` URI (the tracking server serves artifacts itself) is translated to this
    server's configured artifact destination, the way ``mlflow.server.handlers`` resolves it when it serves or
    deletes proxied artifacts. ``get_artifact_repository`` alone cannot: it resolves ``mlflow-artifacts:`` against
    the process-global tracking URI, which here is the backend-store URI (a database), not an HTTP(S) endpoint.

    Parameters:
        artifact_uri: The run's artifact root URI, as returned by the backend store.
        get_repository: Opens a repository for a concrete URI; defaults to MLflow's ``get_artifact_repository``.

    Returns:
        The repository backing the run's real artifact storage location.

    Raises:
        MlflowException: The URI uses the ``mlflow-artifacts`` scheme but no artifacts destination is configured, so
            the real location is unknown, or it has no path component of its own, so it cannot be mapped to anything
            narrower than the whole destination root.
    """
    get_repository = get_repository or get_artifact_repository
    if urllib.parse.urlparse(artifact_uri).scheme != "mlflow-artifacts":
        # Defence in depth: whatever is deleted must not climb above its own root, whoever called this. A path with
        # ``.`` or ``..`` is handed over resolved: an object store would take ``a/..`` literally and miss.
        _refuse_unsafe_parts(artifact_uri)
        parsed = urllib.parse.urlparse(artifact_uri)
        raw_segments, resolved_segments = _walk_segments(_decoded_path(parsed.path))
        if ".." in raw_segments or "." in raw_segments:
            quoted = "/".join(urllib.parse.quote(segment, safe="@:+,=~-_.!$&'()*;") for segment in resolved_segments)
            artifact_uri = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, ("/" if parsed.path.startswith("/") else "") + quoted, "", "", ""))
        return get_repository(artifact_uri)

    from mlflow.server import ARTIFACTS_DESTINATION_ENV_VAR
    from mlflow.server.handlers import _get_proxied_run_artifact_destination_path

    destination_root = os.environ.get(ARTIFACTS_DESTINATION_ENV_VAR)
    if not destination_root:
        raise MlflowException(
            f"Cannot resolve proxied artifact URI '{artifact_uri}': this server is not "
            "configured with --artifacts-destination, so the underlying storage location "
            "for proxied artifacts is unknown.",
            error_code=INVALID_PARAMETER_VALUE,
        )

    relative_path = _get_proxied_run_artifact_destination_path(artifact_uri)
    if not relative_path:
        # An empty relative path means the URI names no location under the destination root at
        # all (e.g. "mlflow-artifacts:/" or "mlflow-artifacts://host"). Falling back to the
        # destination root itself would treat every other run's artifacts under it as this
        # run's own - raise instead so the run is kept rather than deleting unrelated artifacts.
        raise MlflowException(
            f"Cannot resolve proxied artifact URI '{artifact_uri}': it has no path component, "
            "so it cannot be mapped to a location under --artifacts-destination without "
            "resolving to the destination root itself.",
            error_code=INVALID_PARAMETER_VALUE,
        )

    # Joining a relative path that starts with ``..`` would leave the destination root: resolve it first, refusing a
    # path that climbs above its start.
    raw_segments, resolved_segments = _walk_segments(_decoded_path(relative_path))
    if not resolved_segments:
        raise ArtifactLocationRefused("Refusing to delete artifacts: the artifact URI resolves to the destination root.", REFUSED_ARTIFACT_LOCATION)
    if ".." in raw_segments or "." in raw_segments:
        resolved_uri = posixpath.join(destination_root, *resolved_segments)
    else:
        resolved_uri = posixpath.join(destination_root, relative_path)
    return get_repository(resolved_uri)
