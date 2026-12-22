"""Domain entities of named roles (issue #553)."""

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from mlflow_oidc_auth.permissions import ALL_PERMISSIONS, NO_PERMISSIONS, TRACES_INHERIT, grant_trace_level


@dataclass(frozen=True)
class RoleGrant:
    """One pattern grant of a role, as stored."""

    id: int
    resource_type: str
    regex: str
    priority: int
    permission: str
    traces_permission: str = TRACES_INHERIT


@dataclass(frozen=True)
class Role:
    """A named set of pattern grants and who holds it.

    Attributes:
        workspace: The workspace its grants apply in, or ``*`` for every workspace.
        grants: Its pattern grants.
        users: The names of the users it is given to directly.
        groups: The names of the groups it is given to.
    """

    id: int
    name: str
    description: Optional[str]
    workspace: str
    created_by: Optional[str]
    created_at: datetime
    updated_at: datetime
    grants: List[RoleGrant] = field(default_factory=list)
    users: List[str] = field(default_factory=list)
    groups: List[str] = field(default_factory=list)

    def audit_detail(self) -> Dict[str, Any]:
        """What the audit log keeps of a deleted role: enough to tell who lost what."""
        return {"name": self.name, "workspace": self.workspace, "grants": [asdict(g) for g in self.grants], "users": self.users, "groups": self.groups}


@dataclass(frozen=True)
class RolePattern:
    """A role's grant as one of its holders has it; read wherever a pattern grant is.

    Attributes:
        permission: ``NO_PERMISSIONS`` when the stored level is not one this version knows.
        user_id: The holder, when the role is given to a user.
        group_id: The holder, when the role is given to a group.
    """

    id: int
    regex: str
    priority: int
    permission: str
    traces_permission: str
    workspace: str
    role_name: str
    user_id: Optional[int] = None
    group_id: Optional[int] = None

    @property
    def trace_level(self) -> str:
        """The permission this grant gives on the traces of the experiments it matches."""
        return grant_trace_level(self.permission, self.traces_permission)


def known_permission(stored: str) -> str:
    """``stored`` when it is a permission level, else ``NO_PERMISSIONS``."""
    return stored if stored in ALL_PERMISSIONS else NO_PERMISSIONS.name
