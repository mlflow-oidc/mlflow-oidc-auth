"""Workspace permission validators for before_request hooks.

All validators follow the standard bool contract used throughout the codebase:
return True to allow the request, False to deny (403 Forbidden).
"""

from flask import request

from mlflow_oidc_auth.bridge.user import get_auth_context
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

logger = get_logger()


def _extract_workspace_name_from_path() -> str | None:
    """Extract workspace_name from Flask request path.

    Workspace paths: /api/3.0/mlflow/workspaces/<workspace_name>
    or: /ajax-api/3.0/mlflow/workspaces/<workspace_name>
    """
    parts = request.path.split("/mlflow/workspaces/")
    if len(parts) == 2 and parts[1]:
        # Remove trailing slash and any further path segments
        return parts[1].rstrip("/").split("/")[0]
    return None


#: What a user who is not an administrator may put in a create or update request. The rest of a
#: workspace (``default_artifact_root``, ``trace_archival_config`` and whatever MLflow adds) says
#: where the server stores data, with the server's own credentials: an administrator's decision.
_NON_ADMIN_CREATE_FIELDS = frozenset({"name", "description"})
_NON_ADMIN_UPDATE_FIELDS = frozenset({"description", "workspace_name", "workspaceName"})


def _request_fields() -> dict | None:
    """The request body as MLflow's workspace handlers parse it, or None when they could not."""
    from mlflow_oidc_auth.hooks.dual_spelling_guard import _request_body

    return _request_body(request)


def _names_only(allowed: frozenset) -> bool:
    """Whether the request body has no field beyond ``allowed``. An unreadable body does not pass."""
    fields = _request_fields()
    if fields is None:
        logger.warning("Refusing a workspace request: its body could not be read")
        return False
    if set(fields) - allowed:
        logger.warning("Refusing a workspace request: only an administrator may set where a workspace stores its data")
        return False
    return True


def validate_can_create_workspace(username: str) -> bool:
    """Administrators, and users an administrator lets create workspaces (#539). Denied when workspaces are disabled.

    The latter choose a name and a description only. Creating a workspace makes them its manager, so
    the name must not be one that belongs to others: one a workspace group rule gives to a group
    they are not in, or one that already has permissions recorded, their own included (their
    ``MANAGE`` could not be recorded over it).
    """
    if not config.MLFLOW_ENABLE_WORKSPACES:
        return False
    auth_context = get_auth_context()
    if auth_context.is_admin:
        return True
    try:
        if store.get_user_profile(auth_context.username).can_create_workspaces is not True or not _names_only(_NON_ADMIN_CREATE_FIELDS):
            return False
        from mlflow_oidc_auth.utils.mlflow_workspaces import is_creatable_workspace_name
        from mlflow_oidc_auth.workspace_rules import reserved_for_other_groups

        name = (_request_fields() or {}).get("name")
        # MLflow's own name check lets a trailing newline through: a look-alike of another workspace.
        if not isinstance(name, str) or not is_creatable_workspace_name(name):
            logger.warning("Refusing to create a workspace: its name is not valid")
            return False
        if store.list_workspace_permissions(name) or store.list_workspace_group_permissions(name):
            logger.warning("Refusing to create a workspace: there are permissions on its name already")
            return False
        if reserved_for_other_groups(name, auth_context.username):
            logger.warning("Refusing to create a workspace: a workspace group rule maps another group to its name")
            return False
        return True
    except Exception as exc:
        logger.warning("Refusing to create a workspace: the user's right to could not be checked (%s)", type(exc).__name__)
        return False


def validate_can_read_workspace(username: str) -> bool:
    """User must have at least READ workspace permission to view workspace details. Denied when workspaces are disabled."""
    if not config.MLFLOW_ENABLE_WORKSPACES:
        return False
    auth_context = get_auth_context()
    if auth_context.is_admin:
        return True
    workspace_name = _extract_workspace_name_from_path()
    if workspace_name is None:
        return False
    perm = get_workspace_permission_cached(auth_context.username, workspace_name)
    return perm is not None and perm.can_read


def validate_can_update_workspace(username: str) -> bool:
    """Admins or users with MANAGE workspace permission can update workspaces. Denied when workspaces are disabled.

    Only administrators change where a workspace stores its data (#539).
    """
    if not config.MLFLOW_ENABLE_WORKSPACES:
        return False
    auth_context = get_auth_context()
    if auth_context.is_admin:
        return True
    workspace_name = _extract_workspace_name_from_path()
    if workspace_name is None:
        return False
    perm = get_workspace_permission_cached(auth_context.username, workspace_name)
    return perm is not None and perm.can_manage and _names_only(_NON_ADMIN_UPDATE_FIELDS)


def validate_can_delete_workspace(username: str) -> bool:
    """Admins or users with MANAGE workspace permission can delete workspaces. Denied when workspaces are disabled."""
    if not config.MLFLOW_ENABLE_WORKSPACES:
        return False
    auth_context = get_auth_context()
    if auth_context.is_admin:
        return True
    workspace_name = _extract_workspace_name_from_path()
    if workspace_name is None:
        return False
    perm = get_workspace_permission_cached(auth_context.username, workspace_name)
    return perm is not None and perm.can_manage


def validate_can_list_workspaces(username: str) -> bool:
    """All authenticated users can list workspaces (filtered in after_request). Denied when workspaces are disabled."""
    if not config.MLFLOW_ENABLE_WORKSPACES:
        return False
    return True
