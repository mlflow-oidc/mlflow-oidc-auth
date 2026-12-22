"""Named roles: reusable sets of pattern grants given to users and groups (issue #553)."""

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from mlflow_oidc_auth.db.models._base import Base


class SqlRole(Base):
    """A role. Its grants apply in ``workspace``, or in every workspace for ``*``."""

    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(Integer(), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    workspace: Mapped[str] = mapped_column(String(63), nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    __table_args__ = (UniqueConstraint("name", "workspace", name="uq_roles_name_ws"),)


class SqlRoleGrant(Base):
    """One pattern grant of a role."""

    __tablename__ = "role_grants"
    id: Mapped[int] = mapped_column(Integer(), primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    regex: Mapped[str] = mapped_column(String(255), nullable=False)
    priority: Mapped[int] = mapped_column(Integer(), nullable=False)
    permission: Mapped[str] = mapped_column(String(255), nullable=False)
    # Only an experiment grant may hold anything but INHERIT.
    traces_permission: Mapped[str] = mapped_column(String(32), nullable=False, default="INHERIT", server_default="INHERIT")
    __table_args__ = (UniqueConstraint("role_id", "resource_type", "regex", name="uq_role_grants_pattern"),)


class SqlRoleAssignment(Base):
    """A role given to one user or to one group."""

    __tablename__ = "role_assignments"
    id: Mapped[int] = mapped_column(Integer(), primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    group_id: Mapped[Optional[int]] = mapped_column(ForeignKey("groups.id"), nullable=True)
    __table_args__ = (
        CheckConstraint("(user_id IS NULL AND group_id IS NOT NULL) OR (user_id IS NOT NULL AND group_id IS NULL)", name="ck_role_assignments_one_holder"),
        Index("ix_role_assignments_role_id", "role_id"),
        Index("uq_role_assignments_user", "user_id", "role_id", unique=True, mssql_where=text("user_id IS NOT NULL")),
        Index("uq_role_assignments_group", "group_id", "role_id", unique=True, mssql_where=text("group_id IS NOT NULL")),
    )
