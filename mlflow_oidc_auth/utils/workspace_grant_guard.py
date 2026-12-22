"""Keep a resource's grants inside the resource's workspace (``RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS``).

With workspaces enabled the creator of a resource holds ``MANAGE`` on it, and ``MANAGE`` lets a
non-admin grant the resource to any user or group. A resource grant is decided before the workspace
fallback, so such a grant shares the resource with a principal that has no access to its workspace.

With the setting on, a non-admin who creates or updates a user or group grant on a workspace-scoped
resource is refused (403) unless the grantee holds at least ``READ`` on the resource's workspace.
Admins are not restricted and deletes are never refused. The check runs when the grant is written
only: grants that already exist keep working.

What "holds READ on the workspace" means is what actually gives the grantee access, so the check
asks the resolver the workspace fallback uses, not a copy of it:

* a user: :func:`~mlflow_oidc_auth.utils.grant_context.resolve_workspace_permission`, which walks
  ``PERMISSION_SOURCE_ORDER`` (user grant, group grants, user regex, group regex). The workspace
  default permission (``OIDC_WORKSPACE_DEFAULT_PERMISSION``), when above ``NO_PERMISSIONS``, is written
  as a workspace grant at the sign-in of a user with no other, so it is part of those sources and needs no case of its own;
* a group: the same walk restricted to the sources that belong to a group (``group``: the group's own
  workspace grant; ``group-regex``: the group's workspace patterns), in ``PERMISSION_SOURCE_ORDER``;
* an admin grantee reaches every workspace and always passes.

Cache: neither lookup goes through the workspace permission cache. ``resolve_workspace_permission``
reads the database on every call, so a workspace grant revoked a moment ago is not honoured from a
cached decision. A failed lookup refuses the grant (deny by default).
"""

from typing import Any, Callable, Dict, Optional

from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import PERMISSION_DENIED

from mlflow_oidc_auth.audit import emit_audit_event
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.entities import ExperimentPermission
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.permissions import grant_trace_level
from mlflow_oidc_auth.utils.grant_context import is_not_found, match_workspace_pattern, resolve_workspace_permission, sanitize_log_value

logger = get_logger()

GRANTEE_USER = "user"
GRANTEE_GROUP = "group"


def restriction_active() -> bool:
    """Whether grants are kept within the resource's workspace.

    Returns:
        True when ``MLFLOW_ENABLE_WORKSPACES`` and ``RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS`` are both on.
        A cheap configuration read: callers test it before doing any lookup.
    """
    return bool(config.MLFLOW_ENABLE_WORKSPACES and config.RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS)


def experiment_workspace(experiment_id: Any) -> Optional[str]:
    """The workspace an experiment lives in, whichever workspace the request names.

    The request's workspace is tried first; an experiment of another workspace is then looked up in
    every workspace (experiment ids are unique across workspaces).

    Parameters:
        experiment_id: The experiment id.

    Returns:
        The workspace name, or ``None`` when no workspace holds the experiment or the lookup fails.
    """
    experiment_id = str(experiment_id)
    try:
        from mlflow.server.handlers import _get_tracking_store

        workspace = getattr(_get_tracking_store().get_experiment(experiment_id), "workspace", None)
        if isinstance(workspace, str) and workspace:
            return workspace
    except Exception as error:
        # Normally "not in the request's workspace"; the every-workspace lookup below decides.
        logger.debug("Experiment %s is not readable in the request's workspace (%s)", sanitize_log_value(experiment_id), type(error).__name__)
    try:
        from mlflow_oidc_auth.orphans import locate_experiments

        location = locate_experiments([experiment_id]).get(experiment_id)
    except Exception:
        logger.warning("Could not look up the workspace of experiment %s", sanitize_log_value(experiment_id), exc_info=True)
        return None
    return location[1] if location else None


def request_grant_workspace(_: Any = None) -> str:
    """The workspace a name-keyed grant (registered model, prompt, MCP server, skill) is written in.

    Parameters:
        _: Ignored. It lets this function stand in for a ``workspace`` callable that is passed the
            route's arguments, which a name-keyed resource does not need.

    Returns:
        The request's grant workspace (see ``current_grant_workspace``), or ``default`` when it
        names none.
    """
    from mlflow_oidc_auth.utils.grant_workspace import current_grant_workspace

    return current_grant_workspace()


def _store():
    from mlflow_oidc_auth.store import store

    return store


def _user_can_read(store: Any, username: str, workspace: str) -> bool:
    """Whether a user holds READ on ``workspace``; an unknown user does not."""
    try:
        user = store.get_user_profile(username)
    except Exception as error:
        if is_not_found(error):
            return False
        raise
    if getattr(user, "is_admin", False):
        return True
    permission, errored = resolve_workspace_permission(username, workspace)
    if errored:
        raise RuntimeError("workspace permission lookup failed")
    return permission is not None and permission.can_read


def _group_can_read(store: Any, group_name: str, workspace: str) -> bool:
    """Whether a group holds READ on ``workspace``; an unknown group does not.

    Each source is read only when ``PERMISSION_SOURCE_ORDER`` reaches it and nothing before it matched.
    """
    from mlflow_oidc_auth.permissions import get_permission

    for source in config.PERMISSION_SOURCE_ORDER:
        permission = None
        if source == "group":
            try:
                permission = get_permission(store.get_workspace_group_permission(workspace, group_name).permission)
            except Exception as error:
                if not is_not_found(error):
                    raise
        elif source == "group-regex":
            try:
                patterns = store.list_workspace_group_regex_permissions(group_name) or []
            except Exception as error:
                if not is_not_found(error):
                    raise
                patterns = []
            permission = match_workspace_pattern(patterns, workspace)
        if permission is not None:
            return permission.can_read
    return False


#: How capable each permission is, for telling whether a change raises one. ``NO_PERMISSIONS`` is the
#: lowest (its ``priority`` of 100 is a tie-break rank, not a level).
_LEVEL = {"NO_PERMISSIONS": 0, "READ": 1, "USE": 2, "EDIT": 3, "MANAGE": 4}


def _lowers_or_keeps(existing: Optional[str], requested: Optional[str]) -> bool:
    """Whether changing a grant from ``existing`` to ``requested`` leaves it no more capable."""
    if existing is None or requested is None or existing not in _LEVEL or requested not in _LEVEL:
        return False
    return _LEVEL[requested] <= _LEVEL[existing]


def _lowers_or_keeps_grant(existing: Any, requested: Optional[str], requested_traces: Optional[str]) -> bool:
    """:func:`_lowers_or_keeps` for a grant, which on an experiment also covers its traces.

    Parameters:
        existing: The permission the grantee has; for an experiment the grant itself, as lifting its
            trace limit raises it too.
        requested: The permission being set.
        requested_traces: The ``traces_permission`` being set; ``None`` keeps the grant's.
    """
    if not isinstance(existing, ExperimentPermission):
        return _lowers_or_keeps(existing, requested)
    if requested is None or not _lowers_or_keeps(existing.permission, requested):
        return False
    traces = existing.traces_permission if requested_traces is None else requested_traces
    return _lowers_or_keeps(existing.trace_level, grant_trace_level(requested, traces))


#: The one refusal text, whatever the reason: it names neither the grantee nor the workspace and does not
#: say whether the grantee exists. The reason is in the server log and the audit event only.
REFUSAL = "Grant refused: the grantee cannot be granted access in this workspace"


def _denied(message: str) -> MlflowException:
    return MlflowException(message, error_code=PERMISSION_DENIED)


def require_grantee_in_workspace(
    kind: str,
    grantee: str,
    workspace_of: Callable[[], Optional[str]],
    *,
    is_admin: bool,
    actor: Optional[str],
    op: str,
    resource_type: str,
    resource_id: Any,
    requested: Optional[str] = None,
    requested_traces: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    existing: Optional[Callable[[], Any]] = None,
) -> None:
    """Refuse a non-admin's grant to a principal outside the resource's workspace.

    Call before the grant is created or updated. Does nothing when the setting is off, workspaces are
    disabled or the caller is an admin. A grantee that does not exist is refused exactly like one
    outside the workspace (the same status and the same body, :data:`REFUSAL`, which names neither the grantee nor the workspace), so a non-admin cannot use the answer to learn
    which users and groups exist, or who belongs to another tenant; an admin still gets the store's 404.
    A refusal is audited (``status="denied"``).

    A create is refused for an outsider whatever the permission requested, ``NO_PERMISSIONS`` included,
    and exactly like a missing grantee: allowing it would answer differently for the two.

    An update that leaves a grant no more capable than it is (lowering it, or setting
    ``NO_PERMISSIONS``) is allowed even for a grantee outside the workspace, so an owner can narrow a
    grant that reaches beyond the workspace. Raising it stays refused.

    Parameters:
        kind: :data:`GRANTEE_USER` or :data:`GRANTEE_GROUP`.
        grantee: The user name or group name being granted.
        workspace_of: The resource's workspace; called only when the check applies.
        is_admin: Whether the caller is an admin.
        actor: The caller, for the audit event.
        op: ``"create"`` or ``"update"``.
        resource_type: Audit resource type of the grant, as the success event names it.
        resource_id: Audit resource id of the grant.
        requested: The permission being set.
        requested_traces: For an experiment, the ``traces_permission`` being set, if any.
        detail: The detail of the success audit event of the same route; the denied event carries it, plus
            the workspace and the reason, so the two line up. Defaults to the grantee and the permission.
        existing: Reads the grantee's current permission on the resource, or on an experiment its grant
            (``None`` when it has none); used by an update only.

    Raises:
        MlflowException: ``PERMISSION_DENIED`` (the app answers 403 with an MLflow error body) when the
            grantee has no READ on the resource's workspace (or does not exist), when the workspace
            cannot be determined, or when the grantee's workspace permission cannot be read.
    """
    if is_admin or not restriction_active():
        return
    workspace: Optional[str] = None
    reason = "the resource's workspace could not be determined"
    try:
        workspace = workspace_of()
    except Exception:
        logger.warning("Could not determine the workspace of a resource a grant was requested on", exc_info=True)
    if workspace:
        reason = "the grantee has no READ on the resource's workspace, or does not exist"
        try:
            store = _store()
            if _user_can_read(store, grantee, workspace) if kind == GRANTEE_USER else _group_can_read(store, grantee, workspace):
                return
            # Fail closed: a grant that cannot be read (none, or a lookup error) counts as one that would be raised.
            if op == "update" and existing is not None and _lowers_or_keeps_grant(existing(), requested, requested_traces):
                return
        except Exception as error:
            if not is_not_found(error):
                reason = f"the grantee's workspace access or current grant could not be read ({type(error).__name__})"
    logger.warning("Grant to %s refused: %s", sanitize_log_value(grantee), reason)
    emit_audit_event(
        f"permission.{op}",
        actor=actor or "",
        resource_type=resource_type,
        resource_id=None if resource_id is None else str(resource_id),
        detail={**(detail if detail is not None else {kind: grantee, "permission": requested}), "workspace": workspace, "reason": reason},
        status="denied",
    )
    raise _denied(REFUSAL)


async def enforce_grantee_in_workspace(*args: Any, is_admin: bool, **kwargs: Any) -> None:
    """:func:`require_grantee_in_workspace`, run off the event loop when it has work to do.

    The check reads the auth database and, for an experiment, MLflow's tracking store, all
    synchronous. When the restriction is off or the caller is an admin nothing is read and this
    returns at once on the loop. Otherwise the check runs in the thread pool, which copies the
    request's context, so the request workspace and ``AuthContext`` resolve there as on the loop.

    Parameters:
        args: Positional arguments of :func:`require_grantee_in_workspace`.
        is_admin: Whether the caller is an admin.
        kwargs: Keyword arguments of :func:`require_grantee_in_workspace`.

    Raises:
        MlflowException: As :func:`require_grantee_in_workspace`.
    """
    if is_admin or not restriction_active():
        return
    from starlette.concurrency import run_in_threadpool

    await run_in_threadpool(lambda: require_grantee_in_workspace(*args, is_admin=is_admin, **kwargs))
