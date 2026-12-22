"""``GET /api/2.0/mlflow/permissions/effective``: what a user may do on a resource, and why (issue #550)."""

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.dependencies import check_may_ask_about_user
from mlflow_oidc_auth.effective_permission import WORKSPACE, explain, for_non_admin, no_traces
from mlflow_oidc_auth.models.effective_permission import EffectivePermission, ResourceType
from mlflow_oidc_auth.permissions import NO_PERMISSIONS
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils import get_is_admin, get_username
from mlflow_oidc_auth.utils.grant_context import SCORER

from ._errors import has_error_code
from ._prefix import EFFECTIVE_PERMISSION_ROUTER_PREFIX

#: No resource name holds a control character: one is refused before it reaches a log or a database.
_NAME = {"min_length": 1, "max_length": 1000, "pattern": r"^[^\x00-\x1f\x7f-\x9f]+$"}

effective_permission_router = APIRouter(
    prefix=EFFECTIVE_PERMISSION_ROUTER_PREFIX,
    tags=["effective permission"],
    responses={
        400: {"description": "scorer_name is missing or not applicable, or workspaces are disabled"},
        403: {"description": "Forbidden - only administrators may ask about another user"},
        404: {"description": "The user does not exist (administrators only)"},
    },
)


@effective_permission_router.get("", response_model=EffectivePermission, summary="Get a user's effective permission on a resource")
def get_effective_permission(
    resource_type: Annotated[ResourceType, Query(description="The kind of resource")],
    resource_id: Annotated[str, Query(**_NAME, description="The experiment ID for experiments and scorers, else the resource's name")],
    scorer_name: Annotated[Optional[str], Query(**_NAME, description="The scorer's name; required for scorers only")] = None,
    target: str = Depends(check_may_ask_about_user),
    current_username: str = Depends(get_username),
    is_admin: bool = Depends(get_is_admin),
) -> EffectivePermission:
    """The permission requests are judged by, and the grant, workspace or default that decided it.

    The answer is for a request with the same ``X-MLFLOW-WORKSPACE`` header. A caller who is not an
    administrator gets the same answer for a resource they cannot read and one that does not exist.
    """
    if (resource_type == SCORER) != (scorer_name is not None):
        raise HTTPException(status_code=400, detail="scorer_name is required for scorers, and only for them")
    if resource_type == WORKSPACE and not config.MLFLOW_ENABLE_WORKSPACES:
        raise HTTPException(status_code=400, detail="Workspaces are disabled")

    target_is_admin = is_admin
    if target != current_username:
        try:
            profile = store.get_user_profile(target)
        except MlflowException as exc:
            if has_error_code(exc, RESOURCE_DOES_NOT_EXIST):
                raise HTTPException(status_code=404, detail="User not found") from exc
            raise
        target, target_is_admin = profile.username, bool(profile.is_admin)  # grants are found by the stored spelling
        if not profile.active:
            return EffectivePermission(
                username=target,
                resource_type=resource_type,
                resource_id=resource_id,
                scorer_name=scorer_name,
                permission=NO_PERMISSIONS.name,
                traces_permission=no_traces(resource_type),
                source="deactivated",
            )
    answer = explain(resource_type, resource_id, target, scorer_name=scorer_name, is_admin=target_is_admin)
    return answer if is_admin else for_non_admin(answer)
