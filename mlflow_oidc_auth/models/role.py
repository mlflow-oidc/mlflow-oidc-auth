"""Request and response models of named roles (issue #553)."""

from datetime import datetime, timezone
from typing import Annotated, List, Literal, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from mlflow_oidc_auth.models.trace_limit import TracesPermission

RoleResourceType = Literal["experiment", "registered_model", "prompt", "scorer", "gateway_endpoint", "gateway_model_definition", "gateway_secret"]
PermissionLevel = Literal["READ", "USE", "EDIT", "MANAGE", "NO_PERMISSIONS"]


def _clean(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be blank")
    if not value.isprintable():
        raise ValueError("must not contain control characters")
    return value


RoleName = Annotated[str, Field(max_length=255), AfterValidator(_clean)]
Priority = Annotated[int, Field(ge=-(2**31), le=2**31 - 1, description="Lower numbers are considered first")]
Regex = Annotated[str, Field(min_length=1, max_length=255, description="Python regex, matched from the start of the resource's name")]

_TRACES = "For experiments only: what the grant allows on their traces. INHERIT follows the experiment."


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RoleCreateRequest(_Request):
    """Create a role. It grants nothing until it has grants and holders."""

    name: RoleName
    description: Optional[str] = Field(None, max_length=1000)
    workspace: Optional[str] = Field(
        None, min_length=1, max_length=63, description='The workspace its grants apply in, or "*" for every workspace. Required when workspaces are enabled.'
    )


class RoleUpdateRequest(_Request):
    """Rename or describe a role. Omitted fields keep their value; the workspace cannot change."""

    name: Optional[RoleName] = None
    description: Optional[str] = Field(None, max_length=1000)


class RoleGrantCreateRequest(_Request):
    """Add a pattern grant to a role."""

    resource_type: RoleResourceType
    regex: Regex
    priority: Priority
    permission: PermissionLevel
    traces_permission: TracesPermission = Field("INHERIT", description=_TRACES)


class RoleGrantUpdateRequest(_Request):
    """Change a role's grant. Omitted fields keep their value."""

    resource_type: Optional[RoleResourceType] = None
    regex: Optional[Regex] = None
    priority: Optional[Priority] = None
    permission: Optional[PermissionLevel] = None
    traces_permission: Optional[TracesPermission] = Field(None, description=_TRACES)


class RoleHolderRequest(_Request):
    """Who to give a role to: a user or a group, not both."""

    username: Optional[str] = Field(None, min_length=1, max_length=255)
    group_name: Optional[str] = Field(None, min_length=1, max_length=255)

    @model_validator(mode="after")
    def _one_holder(self) -> "RoleHolderRequest":
        if (self.username is None) == (self.group_name is None):
            raise ValueError("Name either username or group_name")
        return self


class RoleGrantResponse(BaseModel):
    """One pattern grant of a role, as stored."""

    id: int
    resource_type: str
    regex: str
    priority: int
    permission: str
    traces_permission: str


class RoleResponse(BaseModel):
    """A role, what it grants and who holds it."""

    id: int
    name: str
    description: Optional[str] = None
    workspace: str = Field(..., description='The workspace its grants apply in; "*" for every workspace')
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    grants: List[RoleGrantResponse]
    users: List[str] = Field(..., description="The users it is given to directly")
    groups: List[str] = Field(..., description="The groups it is given to")

    @field_validator("created_at", "updated_at")
    @classmethod
    def _as_utc(cls, value: datetime) -> datetime:
        """Stored naive in UTC; sent with its offset so a browser does not read it as local time."""
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class RoleListResponse(BaseModel):
    """Roles by name."""

    roles: List[RoleResponse]
