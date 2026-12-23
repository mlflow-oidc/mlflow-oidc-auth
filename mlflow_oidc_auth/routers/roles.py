"""Admin API for named roles: reusable sets of pattern grants given to users and groups (issue #553).

Mounted at ``/api/3.0/mlflow/permissions/roles``. Every endpoint is for administrators only: a role is
a set of patterns, and pattern grants are administrator-only too. The endpoints are plain functions,
so their database work runs off the event loop.
"""

from dataclasses import asdict
from typing import Annotated, Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from mlflow_oidc_auth import workspace_rules
from mlflow_oidc_auth.audit import emit_audit_event
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.dependencies import check_admin_permission
from mlflow_oidc_auth.entities.role import Role
from mlflow_oidc_auth.models.role import (
    RoleCreateRequest,
    RoleGrantCreateRequest,
    RoleGrantResponse,
    RoleGrantUpdateRequest,
    RoleHolderRequest,
    RoleListResponse,
    RoleResponse,
    RoleUpdateRequest,
)
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils.grant_workspace import EVERY_WORKSPACE

from ._prefix import ROLES_ROUTER_PREFIX

roles_router = APIRouter(
    prefix=ROLES_ROUTER_PREFIX,
    tags=["roles"],
    dependencies=[Depends(check_admin_permission)],
    responses={
        400: {"description": "Invalid value"},
        403: {"description": "Forbidden - administrators only"},
        404: {"description": "The role, grant, user or group does not exist"},
        409: {"description": "The name, pattern or holder is already there"},
    },
)

ROLE = "/{role_id}"
GRANTS = "/{role_id}/grants"
GRANT = "/{role_id}/grants/{grant_id}"
HOLDERS = "/{role_id}/holders"

RoleId = Annotated[int, Path(ge=1, le=2**31 - 1, description="The role id")]
GrantId = Annotated[int, Path(ge=1, le=2**31 - 1, description="The grant id")]
Admin = Annotated[str, Depends(check_admin_permission)]


def _response(role: Role) -> RoleResponse:
    return RoleResponse(**asdict(role))


def _audit(event: str, admin: str, role_id: int, detail: Dict[str, Any]) -> None:
    emit_audit_event(event, admin, resource_type="role", resource_id=str(role_id), detail=detail)


def _scope(workspace: Optional[str]) -> str:
    """The scope a new role is stored with.

    Raises:
        HTTPException: 400 for a missing or unknown workspace, 503 when MLflow cannot say whether it exists.
    """
    if not config.MLFLOW_ENABLE_WORKSPACES:
        if workspace not in (None, EVERY_WORKSPACE):
            raise HTTPException(status_code=400, detail="Workspaces are disabled")
        return EVERY_WORKSPACE
    if workspace is None:
        raise HTTPException(status_code=400, detail=f'workspace is required: a workspace name, or "{EVERY_WORKSPACE}" for every workspace')
    if workspace != EVERY_WORKSPACE:
        try:
            stored = workspace_rules.stored_workspace_name(workspace)
        except workspace_rules.WorkspaceStoreUnavailable as exc:
            raise HTTPException(status_code=503, detail="MLflow's workspace store is unavailable; try again") from exc
        # A database that ignores case finds "Team-A" as "team-a", but grants are matched exactly.
        if stored is None:
            raise HTTPException(status_code=400, detail="The workspace does not exist")
        if stored != workspace:
            raise HTTPException(status_code=400, detail=f"The workspace is called {stored!r}; use that spelling")
    return workspace


@roles_router.get("", response_model=RoleListResponse, summary="List roles")
def list_roles(
    username: Annotated[Optional[str], Query(min_length=1, max_length=255, description="Only roles given to this user directly")] = None,
    group_name: Annotated[Optional[str], Query(min_length=1, max_length=255, description="Only roles given to this group")] = None,
) -> RoleListResponse:
    """Every role with its grants and holders, by name; or the ones a user or a group was given."""
    if username is not None and group_name is not None:
        raise HTTPException(status_code=400, detail="Name either username or group_name")
    return RoleListResponse(roles=[_response(role) for role in store.list_roles(username=username, group_name=group_name)])


@roles_router.post("", response_model=RoleResponse, status_code=201, summary="Create a role")
def create_role(body: RoleCreateRequest, admin: Admin) -> RoleResponse:
    """Create a role. It grants nothing until it has grants and holders."""
    role = store.create_role(name=body.name, description=body.description, workspace=_scope(body.workspace), created_by=admin)
    _audit("role.create", admin, role.id, {"name": role.name, "workspace": role.workspace})
    return _response(role)


@roles_router.get(ROLE, response_model=RoleResponse, summary="Get a role")
def get_role(role_id: RoleId) -> RoleResponse:
    return _response(store.get_role(role_id))


@roles_router.patch(ROLE, response_model=RoleResponse, summary="Rename or describe a role")
def update_role(role_id: RoleId, body: RoleUpdateRequest, admin: Admin) -> RoleResponse:
    """Change the name or description. Neither changes what anyone may do."""
    fields = body.model_dump(exclude_unset=True)
    if fields.get("name", "") is None:
        raise HTTPException(status_code=400, detail="name must not be null")
    before = store.get_role(role_id)
    role = store.update_role(role_id, fields)
    _audit("role.update", admin, role_id, {"before": {name: getattr(before, name) for name in fields}, "after": fields})
    return _response(role)


@roles_router.delete(ROLE, response_model=RoleResponse, summary="Delete a role")
def delete_role(role_id: RoleId, admin: Admin) -> RoleResponse:
    """Delete a role with its grants. Its holders lose what it granted, and also what it denied. Returns what it was."""
    role = store.delete_role(role_id)
    _audit(
        "role.delete",
        admin,
        role_id,
        role.audit_detail(),
    )
    return _response(role)


@roles_router.post(GRANTS, response_model=RoleGrantResponse, status_code=201, summary="Add a grant to a role")
def create_role_grant(role_id: RoleId, body: RoleGrantCreateRequest, admin: Admin) -> RoleGrantResponse:
    """Add a pattern grant. It applies to every holder at once."""
    grant = asdict(store.create_role_grant(role_id, **body.model_dump()))
    _audit("role.grant.create", admin, role_id, grant)
    return RoleGrantResponse(**grant)


@roles_router.patch(GRANT, response_model=RoleGrantResponse, summary="Change a grant of a role")
def update_role_grant(role_id: RoleId, grant_id: GrantId, body: RoleGrantUpdateRequest, admin: Admin) -> RoleGrantResponse:
    """Change a pattern grant. It applies to every holder at once."""
    before, after = store.update_role_grant(role_id, grant_id, body.model_dump(exclude_none=True))
    _audit("role.grant.update", admin, role_id, {"before": asdict(before), "after": asdict(after)})
    return RoleGrantResponse(**asdict(after))


@roles_router.delete(GRANT, response_model=RoleGrantResponse, summary="Remove a grant from a role")
def delete_role_grant(role_id: RoleId, grant_id: GrantId, admin: Admin) -> RoleGrantResponse:
    """Remove a pattern grant from every holder. Returns what it was."""
    grant = asdict(store.delete_role_grant(role_id, grant_id))
    _audit("role.grant.delete", admin, role_id, grant)
    return RoleGrantResponse(**grant)


@roles_router.post(HOLDERS, response_model=RoleResponse, status_code=201, summary="Give a role to a user or a group")
def assign_role(role_id: RoleId, body: RoleHolderRequest, admin: Admin) -> RoleResponse:
    """Give the role to one user or one group."""
    store.assign_role(role_id, username=body.username, group_name=body.group_name)
    _audit("role.assign", admin, role_id, body.model_dump(exclude_none=True))
    return _response(store.get_role(role_id))


@roles_router.delete(HOLDERS, response_model=RoleResponse, summary="Take a role from a user or a group")
def unassign_role(
    role_id: RoleId,
    admin: Admin,
    username: Annotated[Optional[str], Query(min_length=1, max_length=255)] = None,
    group_name: Annotated[Optional[str], Query(min_length=1, max_length=255)] = None,
) -> RoleResponse:
    """Take the role from one user or one group; name exactly one."""
    if (username is None) == (group_name is None):
        raise HTTPException(status_code=400, detail="Name either username or group_name")
    store.unassign_role(role_id, username=username, group_name=group_name)
    _audit("role.unassign", admin, role_id, {"username": username} if username is not None else {"group_name": group_name})
    return _response(store.get_role(role_id))
