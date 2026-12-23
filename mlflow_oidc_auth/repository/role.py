"""Storage of named roles, their pattern grants and their holders (issue #553).

Every write locks the role's row first, so a grant or holder added while the role is being deleted
either goes with it or is refused.
"""

from datetime import datetime, timezone
from typing import Any, Collection, Dict, List, Optional, Tuple

from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE, RESOURCE_ALREADY_EXISTS, RESOURCE_DOES_NOT_EXIST
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from mlflow_oidc_auth import permission_kinds
from mlflow_oidc_auth.db.models import SqlGroup, SqlRole, SqlRoleAssignment, SqlRoleGrant, SqlUser
from mlflow_oidc_auth.entities.role import Role, RoleGrant, RolePattern, known_permission
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.permissions import TRACES_INHERIT, _validate_permission, _validate_traces_permission
from mlflow_oidc_auth.repository.row_locks import lock_rows
from mlflow_oidc_auth.repository.utils import chunks, get_group, get_user, validate_regex

logger = get_logger()

#: The resource types a role may grant: those that have pattern grants, workspaces excepted.
ROLE_RESOURCE_TYPES: Tuple[str, ...] = tuple(kind.name for kind in permission_kinds.resource_kinds() if kind.regex_models)

_GRANT_FIELDS = ("resource_type", "regex", "priority", "permission", "traces_permission")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _grant_entity(row: SqlRoleGrant) -> RoleGrant:
    return RoleGrant(row.id, row.resource_type, row.regex, row.priority, row.permission, row.traces_permission)


def _validate_grant(resource_type: str, regex: str, permission: str, traces_permission: str) -> None:
    if resource_type not in ROLE_RESOURCE_TYPES:
        raise MlflowException(f"A role cannot grant '{resource_type}'. Valid resource types are: {ROLE_RESOURCE_TYPES}", INVALID_PARAMETER_VALUE)
    try:
        validate_regex(regex)
    except MlflowException as exc:
        raise MlflowException(exc.message, INVALID_PARAMETER_VALUE) from exc
    _validate_permission(permission)
    if resource_type == permission_kinds.EXPERIMENT.name:
        _validate_traces_permission(permission, traces_permission)
    elif traces_permission != TRACES_INHERIT:
        raise MlflowException("Only a grant on experiments can limit traces", INVALID_PARAMETER_VALUE)


class RoleRepository:
    """Roles, their grants and their holders."""

    def __init__(self, session_maker):
        self.ManagedSessionMaker = session_maker

    @staticmethod
    def _locked(session, role_id: int) -> SqlRole:
        role = lock_rows(session.query(SqlRole).filter(SqlRole.id == role_id), SqlRole).one_or_none()
        if role is None:
            raise MlflowException(f"Role {role_id} not found", RESOURCE_DOES_NOT_EXIST)
        return role

    @staticmethod
    def _entities(session, roles: List[SqlRole]) -> List[Role]:
        """The roles with their grants and holders: three statements per chunk of roles."""
        grants: Dict[int, List[RoleGrant]] = {}
        users: Dict[int, List[str]] = {}
        groups: Dict[int, List[str]] = {}
        for ids in chunks([role.id for role in roles]):
            for row in session.query(SqlRoleGrant).filter(SqlRoleGrant.role_id.in_(ids)).order_by(SqlRoleGrant.priority, SqlRoleGrant.id):
                grants.setdefault(row.role_id, []).append(_grant_entity(row))
            for column, model, key, found in (
                (SqlUser.username, SqlUser, SqlRoleAssignment.user_id, users),
                (SqlGroup.group_name, SqlGroup, SqlRoleAssignment.group_id, groups),
            ):
                rows = session.query(SqlRoleAssignment.role_id, column).join(model, model.id == key).filter(SqlRoleAssignment.role_id.in_(ids))
                for role_id, name in rows.order_by(column):
                    found.setdefault(role_id, []).append(name)
        return [
            Role(
                id=role.id,
                name=role.name,
                description=role.description,
                workspace=role.workspace,
                created_by=role.created_by,
                created_at=role.created_at,
                updated_at=role.updated_at,
                grants=grants.get(role.id, []),
                users=users.get(role.id, []),
                groups=groups.get(role.id, []),
            )
            for role in roles
        ]

    def create(self, *, name: str, description: Optional[str], workspace: str, created_by: Optional[str]) -> Role:
        """Create a role that grants nothing yet.

        Raises:
            MlflowException: ``RESOURCE_ALREADY_EXISTS`` when the workspace has a role of this name.
        """
        now = _now()
        with self.ManagedSessionMaker(read_only=False) as session:
            role = SqlRole(name=name, description=description, workspace=workspace, created_by=created_by, created_at=now, updated_at=now)
            try:
                with session.begin_nested():
                    session.add(role)
            except IntegrityError as exc:
                raise MlflowException(f"Role {name!r} already exists", RESOURCE_ALREADY_EXISTS) from exc
            return self._entities(session, [role])[0]

    def get(self, role_id: int) -> Role:
        """One role; ``RESOURCE_DOES_NOT_EXIST`` for an unknown id."""
        with self.ManagedSessionMaker() as session:
            role = session.get(SqlRole, role_id)
            if role is None:
                raise MlflowException(f"Role {role_id} not found", RESOURCE_DOES_NOT_EXIST)
            return self._entities(session, [role])[0]

    def list(self, *, username: Optional[str] = None, group_name: Optional[str] = None) -> List[Role]:
        """Every role by name, or those given to one user or one group directly.

        Raises:
            MlflowException: ``RESOURCE_DOES_NOT_EXIST`` for an unknown user or group.
        """
        with self.ManagedSessionMaker() as session:
            query = session.query(SqlRole)
            if username is not None:
                held = select(SqlRoleAssignment.role_id).where(SqlRoleAssignment.user_id == get_user(session, username).id)
                query = query.filter(SqlRole.id.in_(held))
            if group_name is not None:
                held = select(SqlRoleAssignment.role_id).where(SqlRoleAssignment.group_id == get_group(session, group_name).id)
                query = query.filter(SqlRole.id.in_(held))
            return self._entities(session, query.order_by(SqlRole.name, SqlRole.workspace).all())

    def update(self, role_id: int, fields: Dict[str, Any]) -> Role:
        """Change a role's ``name`` or ``description``. Its workspace is fixed when it is created.

        Raises:
            MlflowException: ``RESOURCE_DOES_NOT_EXIST`` for an unknown id, ``RESOURCE_ALREADY_EXISTS`` when the name is taken.
        """
        if set(fields) - {"name", "description"}:
            raise ValueError(f"unknown role fields {sorted(set(fields) - {'name', 'description'})}")
        with self.ManagedSessionMaker(read_only=False) as session:
            role = self._locked(session, role_id)
            try:
                with session.begin_nested():
                    for key, value in fields.items():
                        setattr(role, key, value)
                    role.updated_at = _now()
            except IntegrityError as exc:
                raise MlflowException(f"Role {fields.get('name')!r} already exists", RESOURCE_ALREADY_EXISTS) from exc
            return self._entities(session, [role])[0]

    def delete(self, role_id: int) -> Role:
        """Delete a role, its grants and its assignments in one transaction; returns what it was."""
        with self.ManagedSessionMaker(read_only=False) as session:
            role = self._locked(session, role_id)
            entity = self._entities(session, [role])[0]
            self.delete_rows(session, [role_id])
            return entity

    def delete_in_workspace(self, session, workspace: str) -> Tuple[int, List[Role]]:
        """Delete the roles defined in ``workspace``, in an open transaction; returns the rows deleted and what the roles were.

        Call it first in the transaction: it locks the roles, so that a grant or holder being added
        at this moment is waited for and deleted too, instead of failing the caller's transaction.
        """
        roles = lock_rows(session.query(SqlRole).filter(SqlRole.workspace == workspace).order_by(SqlRole.id), SqlRole).all()
        entities = self._entities(session, roles)
        return self.delete_rows(session, [role.id for role in roles]), entities

    @staticmethod
    def delete_rows(session, role_ids: Collection[int]) -> int:
        """Delete these roles with their grants and assignments in ``session``; returns the rows deleted."""
        deleted = 0
        for ids in chunks(list(role_ids)):
            for column in (SqlRoleAssignment.role_id, SqlRoleGrant.role_id, SqlRole.id):
                deleted += session.query(column.class_).filter(column.in_(ids)).delete(synchronize_session=False)
        return deleted

    def add_grant(self, role_id: int, *, resource_type: str, regex: str, priority: int, permission: str, traces_permission: str = TRACES_INHERIT) -> RoleGrant:
        """Add a pattern grant to a role.

        Raises:
            MlflowException: ``INVALID_PARAMETER_VALUE`` for a value a role may not hold,
                ``RESOURCE_ALREADY_EXISTS`` when the role has this pattern for the type already.
        """
        _validate_grant(resource_type, regex, permission, traces_permission)
        with self.ManagedSessionMaker(read_only=False) as session:
            role = self._locked(session, role_id)
            row = SqlRoleGrant(
                role_id=role_id, resource_type=resource_type, regex=regex, priority=priority, permission=permission, traces_permission=traces_permission
            )
            try:
                with session.begin_nested():
                    session.add(row)
                    role.updated_at = _now()
            except IntegrityError as exc:
                raise MlflowException("The role already has a grant for this pattern", RESOURCE_ALREADY_EXISTS) from exc
            return _grant_entity(row)

    def update_grant(self, role_id: int, grant_id: int, fields: Dict[str, Any]) -> Tuple[RoleGrant, RoleGrant]:
        """Change one grant of a role; returns it as it was and as it is. Raises as :meth:`add_grant`."""
        if set(fields) - set(_GRANT_FIELDS):
            raise ValueError(f"unknown role grant fields {sorted(set(fields) - set(_GRANT_FIELDS))}")
        with self.ManagedSessionMaker(read_only=False) as session:
            role = self._locked(session, role_id)
            row = self._grant(session, role_id, grant_id)
            before = _grant_entity(row)
            wanted = {name: fields.get(name, getattr(before, name)) for name in _GRANT_FIELDS}
            # A stored limit may stay when the level is raised to MANAGE, as on any other pattern: it does
            # not hold a manager, and applies again when the level is lowered. It cannot be set then.
            keeps_limit = "traces_permission" not in fields and wanted["resource_type"] == permission_kinds.EXPERIMENT.name
            _validate_grant(wanted["resource_type"], wanted["regex"], wanted["permission"], TRACES_INHERIT if keeps_limit else wanted["traces_permission"])
            try:
                with session.begin_nested():
                    for name, value in wanted.items():
                        setattr(row, name, value)
                    role.updated_at = _now()
            except IntegrityError as exc:
                raise MlflowException("The role already has a grant for this pattern", RESOURCE_ALREADY_EXISTS) from exc
            return before, _grant_entity(row)

    def delete_grant(self, role_id: int, grant_id: int) -> RoleGrant:
        """Remove one grant from a role; returns what it was."""
        with self.ManagedSessionMaker(read_only=False) as session:
            role = self._locked(session, role_id)
            row = self._grant(session, role_id, grant_id)
            entity = _grant_entity(row)
            session.delete(row)
            role.updated_at = _now()
            return entity

    @staticmethod
    def _grant(session, role_id: int, grant_id: int) -> SqlRoleGrant:
        row = session.query(SqlRoleGrant).filter(SqlRoleGrant.id == grant_id, SqlRoleGrant.role_id == role_id).one_or_none()
        if row is None:
            raise MlflowException(f"Role {role_id} has no grant {grant_id}", RESOURCE_DOES_NOT_EXIST)
        return row

    @staticmethod
    def _holder(session, username: Optional[str], group_name: Optional[str]) -> Dict[str, int]:
        if (username is None) == (group_name is None):
            raise MlflowException("Name either a user or a group", INVALID_PARAMETER_VALUE)
        if username is not None:
            return {"user_id": get_user(session, username).id}
        return {"group_id": get_group(session, group_name).id}

    def assign(self, role_id: int, *, username: Optional[str] = None, group_name: Optional[str] = None) -> None:
        """Give a role to one user or one group.

        Raises:
            MlflowException: ``RESOURCE_DOES_NOT_EXIST`` for an unknown role, user or group,
                ``RESOURCE_ALREADY_EXISTS`` when they hold it already.
        """
        with self.ManagedSessionMaker(read_only=False) as session:
            self._locked(session, role_id)
            holder = self._holder(session, username, group_name)
            try:
                with session.begin_nested():
                    session.add(SqlRoleAssignment(role_id=role_id, **holder))
            except IntegrityError as exc:
                raise MlflowException("The role is already given to them", RESOURCE_ALREADY_EXISTS) from exc

    def unassign(self, role_id: int, *, username: Optional[str] = None, group_name: Optional[str] = None) -> None:
        """Take a role from one user or one group; ``RESOURCE_DOES_NOT_EXIST`` when they do not hold it."""
        with self.ManagedSessionMaker(read_only=False) as session:
            self._locked(session, role_id)
            holder = self._holder(session, username, group_name)
            if not session.query(SqlRoleAssignment).filter_by(role_id=role_id, **holder).delete(synchronize_session=False):
                raise MlflowException("The role is not given to them", RESOURCE_DOES_NOT_EXIST)

    def list_patterns(self, resource_type: str, *, username: Optional[str] = None, group_ids: Collection[int] = ()) -> List[RolePattern]:
        """The role grants on one resource type held by a user and by groups, one entry per holder.

        One statement, however many roles they hold, in pattern order (priority, then id).

        Parameters:
            resource_type: One of :data:`ROLE_RESOURCE_TYPES`.
            username: Include the roles given to this user directly.
            group_ids: Include the roles given to these groups.
        """
        holders = []
        if username is not None:
            holders.append(SqlRoleAssignment.user_id.in_(select(SqlUser.id).where(SqlUser.username == username)))
        if group_ids:
            holders.append(SqlRoleAssignment.group_id.in_(group_ids))
        if not holders:
            return []
        with self.ManagedSessionMaker() as session:
            return self.patterns_in_session(session, resource_type, or_(*holders))

    @staticmethod
    def patterns_in_session(session, resource_type: str, holder_condition: Any) -> List[RolePattern]:
        """:meth:`list_patterns` for the assignments matching ``holder_condition``, in an open session."""
        rows = (
            session.query(SqlRoleGrant, SqlRole.name, SqlRole.workspace, SqlRoleAssignment.user_id, SqlRoleAssignment.group_id)
            .join(SqlRole, SqlRole.id == SqlRoleGrant.role_id)
            .join(SqlRoleAssignment, SqlRoleAssignment.role_id == SqlRoleGrant.role_id)
            .filter(SqlRoleGrant.resource_type == resource_type, holder_condition)
            .order_by(SqlRoleGrant.priority, SqlRoleGrant.id)
            .all()
        )
        patterns = []
        for grant, role_name, workspace, user_id, group_id in rows:
            permission = known_permission(grant.permission)
            if permission != grant.permission:
                logger.warning("Role grant %s has a permission this version does not know; it denies access", grant.id)
            patterns.append(
                RolePattern(
                    id=grant.id,
                    regex=grant.regex,
                    priority=grant.priority,
                    permission=permission,
                    traces_permission=grant.traces_permission,
                    workspace=workspace,
                    role_name=role_name,
                    user_id=user_id,
                    group_id=group_id,
                )
            )
        return patterns
