"""Models of the effective permission API (issue #550)."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

ResourceType = Literal[
    "experiment",
    "registered_model",
    "prompt",
    "scorer",
    "gateway_endpoint",
    "gateway_secret",
    "gateway_model_definition",
    "mcp_server",
    "skill",
    "workspace",
]

PermissionSource = Literal["admin", "user", "group", "regex", "group-regex", "workspace", "default", "deactivated"]


class EffectivePermission(BaseModel):
    """What a user may do on one resource, and what decided it."""

    username: str = Field(..., description="The user the answer is about")
    resource_type: ResourceType
    resource_id: str
    scorer_name: Optional[str] = Field(None, description="The scorer, when resource_type is scorer")
    permission: str = Field(..., description="The effective permission; NO_PERMISSIONS when access is denied")
    traces_permission: Optional[str] = Field(
        None, description="For an experiment, the effective permission on its traces, which a grant can limit; null for other resources"
    )
    source: Optional[PermissionSource] = Field(
        None,
        description="What decided the permission. Null when a non-admin caller cannot read the resource, "
        "whether or not it exists, and when the deciding grant could not be determined.",
    )
    groups: List[str] = Field(
        default_factory=list,
        description="The user's groups holding the deciding grant, for a group source; the group whose pattern decided, for a group-regex source",
    )
    pattern: Optional[str] = Field(None, description="The deciding pattern, for a regex source; a group's or a role's pattern is shown to administrators only")
    role: Optional[str] = Field(
        None, description="The role that holds the deciding pattern, for a regex source; null for a pattern granted directly. Shown to administrators only"
    )
    inherited_from_experiment: bool = Field(False, description="The scorer has no grant of its own and follows its experiment")
    workspace: Optional[str] = Field(None, description="The workspace whose permission decided, for a workspace source")
    workspace_source: Optional[PermissionSource] = Field(
        None, description="What decided the permission on that workspace; groups and pattern then describe it. Null when that permission does not apply."
    )
