from typing import Dict, Optional

from pydantic import BaseModel, Field

from mlflow_oidc_auth.models.group import GroupPermissionEntry
from mlflow_oidc_auth.models.permission import UserPermission
from mlflow_oidc_auth.models.trace_limit import TRACES_REQUEST, TRACES_STORED, TracesPermission


class ExperimentPermission(BaseModel):
    """
    Model for creating or updating an experiment permission.

    Parameters:
    -----------
    permission : str
        The permission level to grant (e.g., "READ", "WRITE", "MANAGE").
    """

    permission: str = Field(..., description="Permission level for the experiment")
    traces_permission: Optional[TracesPermission] = Field(None, description=TRACES_REQUEST)


class ExperimentRegexCreate(BaseModel):
    """
    Model for creating or updating a regex-based experiment permission.

    Parameters:
    -----------
    regex : str
        Regular expression pattern to match experiment names/IDs.
    priority : int
        Priority of this rule (lower numbers = higher priority).
    permission : str
        The permission level to grant.
    """

    regex: str = Field(..., description="Regex pattern to match experiments")
    priority: int = Field(..., description="Priority of the permission rule")
    permission: str = Field(..., description="Permission level for matching experiments")
    traces_permission: Optional[TracesPermission] = Field(None, description=TRACES_REQUEST)


class ExperimentPermissionSummary(BaseModel):
    """
    Summary of an experiment with its associated permission for a user.

    Parameters:
    -----------
    name : str
        The name of the experiment.
    id : str
        The unique identifier of the experiment.
    permission : str
        The permission level the user has for this experiment.
    kind : str
        The kind of permission (direct, regex, etc.).
    """

    name: str = Field(..., description="The name of the experiment")
    id: str = Field(..., description="The experiment ID")
    permission: str = Field(..., description="The permission level")
    kind: str = Field(..., description="The kind of permission (direct, regex, etc.)")
    traces_permission: str = Field(..., description="What the user may do with the experiment's traces, after any limit in the deciding grant")


class ExperimentSummary(BaseModel):
    """
    Summary information about an MLflow experiment.

    Parameters:
    -----------
    name : str
        The name of the experiment.
    id : str
        The unique identifier of the experiment.
    tags : Optional[Dict[str, str]]
        Key-value pairs of tags associated with the experiment.
    """

    name: str = Field(..., description="The name of the experiment")
    id: str = Field(..., description="The unique identifier of the experiment")
    tags: Optional[Dict[str, str]] = Field(None, description="Tags associated with the experiment")


class ExperimentRegexPermission(BaseModel):
    """
    Regex-based experiment permission information.

    Parameters:
    -----------
    id : str
        Unique identifier for the regex pattern.
    regex : str
        Regular expression pattern to match experiment names/IDs.
    priority : int
        Priority of this rule (lower numbers = higher priority).
    permission : str
        The permission level to grant.
    """

    id: str = Field(..., description="Unique identifier for the regex pattern")
    regex: str = Field(..., description="Regex pattern to match experiments")
    priority: int = Field(..., description="Priority of the permission rule")
    permission: str = Field(..., description="Permission level for matching experiments")
    traces_permission: str = Field(..., description=TRACES_STORED)
    workspace: Optional[str] = Field(None, description='Workspace the pattern applies in; "*" for every workspace')


class ExperimentUserPermission(UserPermission):
    """A user's grant on an experiment."""

    traces_permission: str = Field(..., description=TRACES_STORED)


class ExperimentGroupPermissionEntry(GroupPermissionEntry):
    """A group's grant on an experiment."""

    traces_permission: str = Field(..., description=TRACES_STORED)
