from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, false, func, text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from mlflow_oidc_auth.db.models._base import Base
from mlflow_oidc_auth.db.models.experiment import SqlExperimentPermission
from mlflow_oidc_auth.db.models.gateway_endpoint import SqlGatewayEndpointPermission
from mlflow_oidc_auth.db.models.gateway_model_definition import SqlGatewayModelDefinitionPermission
from mlflow_oidc_auth.db.models.gateway_secret import SqlGatewaySecretPermission
from mlflow_oidc_auth.db.models.registered_model import SqlRegisteredModelPermission
from mlflow_oidc_auth.db.models.scorer import SqlScorerPermission
from mlflow_oidc_auth.entities import Group, User, UserGroup


class SqlUser(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer(), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), unique=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_service_account: Mapped[bool] = mapped_column(Boolean, default=False)
    # Phase 0 lifecycle columns (issue #333). Schema only — nothing enforces ``active`` or
    # honours ``managed_by`` yet; that is #311 and #319 respectively.
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true(), default=True)
    managed_by: Mapped[str] = mapped_column(String(255), nullable=False, server_default="manual", default="manual")
    external_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # How a service account signs in (utils/service_accounts.py): ``internal`` — only with access
    # tokens this plugin issues — or the id of the one provider whose tokens it accepts. None for
    # a person's account.
    service_account_source: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Whether an administrator lets this user create workspaces (#539). Administrators always may.
    can_create_workspaces: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false(), default=False)
    # Nullable at the DB level: they are added to an existing table, and SQLite refuses
    # ADD COLUMN with a non-constant default once the table has rows. The migration backfills
    # existing rows; ``default`` populates new ones.
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(), nullable=True, default=func.now())
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(), nullable=True, default=func.now(), onupdate=func.now())
    experiment_permissions: Mapped[list["SqlExperimentPermission"]] = relationship("SqlExperimentPermission", backref="users")
    registered_model_permissions: Mapped[list["SqlRegisteredModelPermission"]] = relationship("SqlRegisteredModelPermission", backref="users")
    scorer_permissions: Mapped[list["SqlScorerPermission"]] = relationship("SqlScorerPermission", backref="users")
    gateway_endpoint_permissions: Mapped[list["SqlGatewayEndpointPermission"]] = relationship("SqlGatewayEndpointPermission", backref="users")
    gateway_model_definition_permissions: Mapped[list["SqlGatewayModelDefinitionPermission"]] = relationship(
        "SqlGatewayModelDefinitionPermission", backref="users"
    )
    gateway_secret_permissions: Mapped[list["SqlGatewaySecretPermission"]] = relationship("SqlGatewaySecretPermission", backref="users")
    groups: Mapped[list["SqlGroup"]] = relationship(
        "SqlGroup",
        secondary="user_groups",
        back_populates="users",
    )
    # Unique index rather than constraint: repeated NULLs are allowed, which is what "unique when
    # present" means for an optional external identifier. SQL Server treats NULLs as equal in a
    # unique index, so there it is filtered to the values that are present (#544).
    __table_args__ = (Index("ix_users_external_id", "external_id", unique=True, mssql_where=text("external_id IS NOT NULL")),)

    def to_mlflow_entity(self):
        return User(
            id_=self.id,
            username=self.username,
            display_name=self.display_name,
            is_admin=self.is_admin,
            is_service_account=self.is_service_account,
            active=self.active,
            managed_by=self.managed_by,
            service_account_source=self.service_account_source,
            can_create_workspaces=self.can_create_workspaces,
            experiment_permissions=[p.to_mlflow_entity() for p in self.experiment_permissions],
            registered_model_permissions=[p.to_mlflow_entity() for p in self.registered_model_permissions],
            scorer_permissions=[p.to_mlflow_entity() for p in self.scorer_permissions],
            gateway_endpoint_permissions=[p.to_mlflow_entity() for p in self.gateway_endpoint_permissions],
            gateway_model_definition_permissions=[p.to_mlflow_entity() for p in self.gateway_model_definition_permissions],
            gateway_secret_permissions=[p.to_mlflow_entity() for p in self.gateway_secret_permissions],
            groups=[g.to_mlflow_entity() for g in self.groups],
        )


class SqlGroup(Base):
    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(Integer(), primary_key=True)
    group_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Phase 0 lifecycle columns (issue #333); see SqlUser for why they carry no behaviour yet.
    external_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Which source created the group (#323 review): ``manual`` (administrator, CLI, or any group
    # that predates the column), ``scim``, or ``oidc:<id>`` / ``saml:<id>`` for a group a login
    # created. SCIM may write only groups it owns under ``enforce``.
    managed_by: Mapped[str] = mapped_column(String(255), nullable=False, server_default="manual", default="manual")
    # Nullable at the DB level: they are added to an existing table, and SQLite refuses
    # ADD COLUMN with a non-constant default once the table has rows. The migration backfills
    # existing rows; ``default`` populates new ones.
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(), nullable=True, default=func.now())
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(), nullable=True, default=func.now(), onupdate=func.now())
    __table_args__ = (
        UniqueConstraint("group_name"),
        Index("ix_groups_external_id", "external_id", unique=True, mssql_where=text("external_id IS NOT NULL")),
    )
    users: Mapped[list["SqlUser"]] = relationship(
        "SqlUser",
        secondary="user_groups",
        back_populates="groups",
    )

    def to_mlflow_entity(self):
        return Group(
            id_=self.id,
            group_name=self.group_name,
        )


class SqlUserGroup(Base):
    __tablename__ = "user_groups"
    id: Mapped[int] = mapped_column(Integer(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), nullable=False)
    # Whether this membership was set by an admin or derived from a provider claim (issue #333).
    managed_by: Mapped[str] = mapped_column(String(255), nullable=False, server_default="manual", default="manual")
    __table_args__ = (UniqueConstraint("user_id", "group_id", name="unique_user_group"),)

    def to_mlflow_entity(self):
        return UserGroup(
            user_id=self.user_id,
            group_id=self.group_id,
        )
