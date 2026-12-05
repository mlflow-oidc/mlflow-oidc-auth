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
  default permission (``OIDC_WORKSPACE_DEFAULT_PERMISSION``) is written as a workspace grant at
  sign-in, so it is part of those sources and needs no case of its own;
* a group: the same walk restricted to the sources that belong to a group (``group``: the group's own
  workspace grant; ``group-regex``: the group's workspace patterns), in ``PERMISSION_SOURCE_ORDER``;
* an admin grantee reaches every workspace and always passes.

Cache: neither lookup goes through the workspace permission cache. ``resolve_workspace_permission``
reads the database on every call, so a workspace grant revoked a moment ago is not honoured from a
cached decision. A failed lookup refuses the grant (deny by default).
"""

from typing import Any, Callable, Optional

from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import PERMISSION_DENIED

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.utils.grant_context import _is_not_found as is_not_found
from mlflow_oidc_auth.utils.grant_context import match_workspace_pattern, resolve_workspace_permission, sanitize_log_value

logger = get_logger()

USER = "user"
GROUP = "group"


def restriction_active() -> bool:
    """Whether grants are kept within the resource's workspace: the setting is on and workspaces are enabled."""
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
    except Exception:
        pass
    try:
        from mlflow_oidc_auth.orphans import _experiment_locations

        location = _experiment_locations([experiment_id]).get(experiment_id)
    except Exception:
        logger.warning("Could not look up the workspace of experiment %s", sanitize_log_value(experiment_id), exc_info=True)
        return None
    return location[1] if location else None


def request_grant_workspace(_: Any = None) -> str:
    """The workspace a name-keyed grant (registered model, prompt, MCP server, skill) is written in."""
    from mlflow_oidc_auth.utils.grant_workspace import current_grant_workspace

    return current_grant_workspace()


def _store():
    from mlflow_oidc_auth.store import store

    return store


def _user_can_read(store: Any, username: str, workspace: str) -> Optional[bool]:
    """Whether a user holds READ on ``workspace``; ``None`` when the user does not exist."""
    try:
        user = store.get_user_profile(username)
    except Exception as error:
        if is_not_found(error):
            return None
        raise
    if getattr(user, "is_admin", False):
        return True
    permission, errored = resolve_workspace_permission(username, workspace)
    if errored:
        raise RuntimeError("workspace permission lookup failed")
    return permission is not None and permission.can_read


def _group_can_read(store: Any, group_name: str, workspace: str) -> Optional[bool]:
    """Whether a group holds READ on ``workspace``; ``None`` when the group does not exist."""
    from mlflow_oidc_auth.permissions import get_permission

    try:
        patterns = store.list_workspace_group_regex_permissions(group_name) or []
    except Exception as error:
        if is_not_found(error):
            return None
        raise
    for source in config.PERMISSION_SOURCE_ORDER:
        permission = None
        if source == "group":
            try:
                permission = get_permission(store.get_workspace_group_permission(workspace, group_name).permission)
            except Exception as error:
                if not is_not_found(error):
                    raise
        elif source == "group-regex":
            permission = match_workspace_pattern(patterns, workspace)
        if permission is not None:
            return permission.can_read
    return False


def _denied(message: str) -> MlflowException:
    return MlflowException(message, error_code=PERMISSION_DENIED)


def require_grantee_in_workspace(kind: str, grantee: str, workspace_of: Callable[[], Optional[str]], *, is_admin: bool) -> None:
    """Refuse a non-admin's grant to a principal outside the resource's workspace.

    Call before the grant is created or updated. Does nothing when the setting is off, workspaces are
    disabled, the caller is an admin, or the grantee does not exist (the store then answers as it
    always did).

    Parameters:
        kind: :data:`USER` or :data:`GROUP`.
        grantee: The user name or group name being granted.
        workspace_of: The resource's workspace; called only when the check applies.
        is_admin: Whether the caller is an admin.

    Raises:
        MlflowException: ``PERMISSION_DENIED`` (the app answers 403 with an MLflow error body) when the grantee has no READ on the resource's workspace, when the
            workspace cannot be determined, or when the grantee's workspace permission cannot be read.
    """
    if is_admin or not restriction_active():
        return
    try:
        workspace = workspace_of()
    except Exception:
        logger.warning("Could not determine the workspace of a resource a grant was requested on", exc_info=True)
        workspace = None
    if not workspace:
        raise _denied("Cannot grant: the resource's workspace could not be determined")
    try:
        store = _store()
        allowed = _user_can_read(store, grantee, workspace) if kind == USER else _group_can_read(store, grantee, workspace)
    except Exception as error:
        logger.warning("Workspace check of a grant to %s failed (%s); refusing", sanitize_log_value(grantee), type(error).__name__)
        raise _denied(f"Cannot grant: access of {grantee} to workspace {workspace} could not be verified")
    if allowed is False:
        raise _denied(f"{grantee} has no access to workspace {workspace}")
