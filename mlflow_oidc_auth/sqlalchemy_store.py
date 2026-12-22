import functools
import os
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

import sqlalchemy
from sqlalchemy.engine import make_url
from mlflow.store.db.utils import (
    _get_managed_session_maker,
    _make_parent_dirs_if_sqlite,
)
from mlflow.utils.uri import extract_db_type_from_uri
from sqlalchemy.orm import sessionmaker

from mlflow_oidc_auth.db import utils as dbutils
from mlflow_oidc_auth.entities import (
    ExperimentGroupRegexPermission,
    ExperimentPermission,
    ExperimentRegexPermission,
    RegisteredModelGroupRegexPermission,
    RegisteredModelPermission,
    RegisteredModelRegexPermission,
    ScorerGroupRegexPermission,
    ScorerPermission,
    ScorerRegexPermission,
    User,
    WorkspaceGroupPermission,
    WorkspaceGroupRegexPermission,
    WorkspacePermission,
    WorkspaceRegexPermission,
)
from mlflow_oidc_auth.entities.gateway_endpoint import (
    GatewayEndpointGroupRegexPermission,
)
from mlflow_oidc_auth.entities.gateway_model_definition import (
    GatewayModelDefinitionGroupRegexPermission,
)
from mlflow_oidc_auth.entities.gateway_secret import GatewaySecretGroupRegexPermission
from mlflow_oidc_auth.entities.role import Role, RoleGrant, RolePattern
from mlflow_oidc_auth.entities.workspace_rule import RuleGrantChange, WorkspaceGroupRule
from mlflow_oidc_auth.permission_kinds import GrantKind
from mlflow_oidc_auth.repository import (
    ExperimentPermissionGroupRegexRepository,
    ExperimentPermissionGroupRepository,
    ExperimentPermissionRegexRepository,
    ExperimentPermissionRepository,
    GroupRepository,
    PromptGroupRegexPermissionRepository,
    PromptPermissionGroupRepository,
    PromptPermissionRegexRepository,
    RegisteredModelGroupRegexPermissionRepository,
    RegisteredModelPermissionGroupRepository,
    RegisteredModelPermissionRegexRepository,
    RegisteredModelPermissionRepository,
    ScorerPermissionGroupRegexRepository,
    ScorerPermissionGroupRepository,
    ScorerPermissionRegexRepository,
    ScorerPermissionRepository,
    GatewaySecretPermissionRepository,
    GatewaySecretPermissionRegexRepository,
    GatewaySecretGroupPermissionRepository,
    GatewaySecretPermissionGroupRegexRepository,
    GatewayEndpointPermissionRepository,
    GatewayEndpointPermissionRegexRepository,
    GatewayEndpointGroupPermissionRepository,
    GatewayEndpointPermissionGroupRegexRepository,
    GatewayModelDefinitionPermissionRepository,
    GatewayModelDefinitionPermissionRegexRepository,
    GatewayModelDefinitionGroupPermissionRepository,
    GatewayModelDefinitionPermissionGroupRegexRepository,
    MCPServerGroupPermissionRepository,
    MCPServerPermissionRepository,
    SkillGroupPermissionRepository,
    SkillPermissionRepository,
    UserRepository,
    UserTokenRepository,
    UserIdentityRepository,
    AuthSessionRepository,
    AuthStateRepository,
    WorkspacePermissionRepository,
    WorkspaceGroupPermissionRepository,
)
from mlflow_oidc_auth.repository.saml_assertion import SamlAssertionRepository
from mlflow_oidc_auth.repository.utils import IN_CLAUSE_CHUNK_SIZE, chunks
from mlflow_oidc_auth.repository.workspace_regex_permission import (
    WorkspaceRegexPermissionRepository,
)
from mlflow_oidc_auth.repository.workspace_group_regex_permission import (
    WorkspaceGroupRegexPermissionRepository,
)
from mlflow_oidc_auth.repository.role import RoleRepository
from mlflow_oidc_auth.repository.workspace_rule import WorkspaceGroupRuleRepository
from mlflow_oidc_auth.repository.user_token import TokenCandidate, TokenCheck


class SqlAlchemyStore:
    def init_db(self, db_uri, migrate: bool = True):
        """Open the database.

        Parameters:
            db_uri: The auth database URI.
            migrate: Bring the schema to head (the default). False only checks that it is there already.

        Raises:
            mlflow_oidc_auth.db.utils.SchemaBehindError: ``migrate`` is False and the schema is not at head.
            mlflow_oidc_auth.db.utils.AuthDatabaseNotFoundError: ``migrate`` is False and a SQLite file does not exist.
        """
        self.db_uri = db_uri
        self.db_type = extract_db_type_from_uri(db_uri)
        if not migrate and self.db_type == "sqlite":
            # Connecting would create an empty file: a read-only open must not.
            url = make_url(db_uri)
            database = url.database
            # A URI-form database (``file:...`` or ``?uri=true``) is not a plain path: it cannot be checked here.
            plain_path = database and database != ":memory:" and not database.startswith("file:") and not url.query.get("uri")
            if plain_path and not os.path.exists(database):
                raise dbutils.AuthDatabaseNotFoundError("The auth database was not found.")
        self.engine = self._create_engine(db_uri)
        try:
            if migrate:
                dbutils.migrate_if_needed(self.engine, "head")
            else:
                dbutils.assert_schema_current(self.engine)
        except BaseException:
            if not migrate:
                self.engine.dispose()
            raise
        SessionMaker = sessionmaker(bind=self.engine)
        self.ManagedSessionMaker = _get_managed_session_maker(SessionMaker, self.db_type)
        self.user_repo = UserRepository(self.ManagedSessionMaker)
        self.user_token_repo = UserTokenRepository(self.ManagedSessionMaker)
        self.user_identity_repo = UserIdentityRepository(self.ManagedSessionMaker)
        self.auth_session_repo = AuthSessionRepository(self.ManagedSessionMaker, row_locks=self.db_type != "sqlite")
        self.auth_state_repo = AuthStateRepository(self.ManagedSessionMaker)
        self.saml_assertion_repo = SamlAssertionRepository(self.ManagedSessionMaker)
        self.experiment_repo = ExperimentPermissionRepository(self.ManagedSessionMaker)
        self.experiment_group_repo = ExperimentPermissionGroupRepository(self.ManagedSessionMaker)
        self.group_repo = GroupRepository(self.ManagedSessionMaker)
        self.registered_model_repo = RegisteredModelPermissionRepository(self.ManagedSessionMaker)
        self.registered_model_group_repo = RegisteredModelPermissionGroupRepository(self.ManagedSessionMaker)
        self.prompt_group_repo = PromptPermissionGroupRepository(self.ManagedSessionMaker)
        self.experiment_regex_repo = ExperimentPermissionRegexRepository(self.ManagedSessionMaker)
        self.experiment_group_regex_repo = ExperimentPermissionGroupRegexRepository(self.ManagedSessionMaker)
        self.registered_model_regex_repo = RegisteredModelPermissionRegexRepository(self.ManagedSessionMaker)
        self.registered_model_group_regex_repo = RegisteredModelGroupRegexPermissionRepository(self.ManagedSessionMaker)
        self.prompt_group_regex_repo = PromptGroupRegexPermissionRepository(self.ManagedSessionMaker)
        self.prompt_regex_repo = PromptPermissionRegexRepository(self.ManagedSessionMaker)

        # Scorer permissions
        self.scorer_repo = ScorerPermissionRepository(self.ManagedSessionMaker)
        self.scorer_group_repo = ScorerPermissionGroupRepository(self.ManagedSessionMaker)
        self.scorer_regex_repo = ScorerPermissionRegexRepository(self.ManagedSessionMaker)
        self.scorer_group_regex_repo = ScorerPermissionGroupRegexRepository(self.ManagedSessionMaker)

        # Gateway permissions
        self.gateway_secret_repo = GatewaySecretPermissionRepository(self.ManagedSessionMaker)
        self.gateway_secret_group_repo = GatewaySecretGroupPermissionRepository(self.ManagedSessionMaker)
        self.gateway_secret_regex_repo = GatewaySecretPermissionRegexRepository(self.ManagedSessionMaker)
        self.gateway_secret_group_regex_repo = GatewaySecretPermissionGroupRegexRepository(self.ManagedSessionMaker)

        self.gateway_endpoint_repo = GatewayEndpointPermissionRepository(self.ManagedSessionMaker)
        self.gateway_endpoint_group_repo = GatewayEndpointGroupPermissionRepository(self.ManagedSessionMaker)
        self.gateway_endpoint_regex_repo = GatewayEndpointPermissionRegexRepository(self.ManagedSessionMaker)
        self.gateway_endpoint_group_regex_repo = GatewayEndpointPermissionGroupRegexRepository(self.ManagedSessionMaker)

        self.gateway_model_definition_repo = GatewayModelDefinitionPermissionRepository(self.ManagedSessionMaker)
        self.gateway_model_definition_group_repo = GatewayModelDefinitionGroupPermissionRepository(self.ManagedSessionMaker)
        self.gateway_model_definition_regex_repo = GatewayModelDefinitionPermissionRegexRepository(self.ManagedSessionMaker)
        self.gateway_model_definition_group_regex_repo = GatewayModelDefinitionPermissionGroupRegexRepository(self.ManagedSessionMaker)

        # MCP server registry permissions (workspace-scoped; no regex sources)
        self.mcp_server_repo = MCPServerPermissionRepository(self.ManagedSessionMaker)
        self.mcp_server_group_repo = MCPServerGroupPermissionRepository(self.ManagedSessionMaker)
        # Skill registry permissions (workspace-scoped; no regex sources)
        self.skill_repo = SkillPermissionRepository(self.ManagedSessionMaker)
        self.skill_group_repo = SkillGroupPermissionRepository(self.ManagedSessionMaker)

        # Workspace permissions
        self.workspace_permission_repo = WorkspacePermissionRepository(self.ManagedSessionMaker)
        self.workspace_group_permission_repo = WorkspaceGroupPermissionRepository(self.ManagedSessionMaker)
        self.workspace_regex_permission_repo = WorkspaceRegexPermissionRepository(self.ManagedSessionMaker)
        self.workspace_group_regex_permission_repo = WorkspaceGroupRegexPermissionRepository(self.ManagedSessionMaker)
        self.workspace_group_rule_repo = WorkspaceGroupRuleRepository(self.ManagedSessionMaker)
        self.role_repo = RoleRepository(self.ManagedSessionMaker)

        # Outside any request: the failed-credential path then finds the answer already cached.
        self.user_token_repo.warm_legacy_flag()

    @staticmethod
    def _create_engine(db_uri):
        """Create a SQLAlchemy engine with connection pool configuration.

        Uses OIDC_DB_POOL_SIZE, OIDC_DB_POOL_MAX_OVERFLOW, and
        OIDC_DB_POOL_RECYCLE_SECONDS from AppConfig. When a setting is 0
        (default), SQLAlchemy's built-in defaults are used.  SQLite ignores
        pool_size and max_overflow.

        Includes retry logic matching MLflow's create_sqlalchemy_engine_with_retry.
        """
        import time

        from mlflow_oidc_auth.config import config
        from mlflow_oidc_auth.logger import get_logger

        _logger = get_logger()
        _make_parent_dirs_if_sqlite(db_uri)

        kwargs = {"pool_pre_ping": True}
        if not db_uri.startswith("sqlite"):
            pool_size = getattr(config, "DB_POOL_SIZE", 0)
            max_overflow = getattr(config, "DB_POOL_MAX_OVERFLOW", 0)
            pool_recycle = getattr(config, "DB_POOL_RECYCLE_SECONDS", 0)
            if pool_size:
                kwargs["pool_size"] = pool_size
            if max_overflow:
                kwargs["max_overflow"] = max_overflow
            if pool_recycle:
                kwargs["pool_recycle"] = pool_recycle
            if pool_size or max_overflow or pool_recycle:
                _logger.info(
                    "Auth DB engine pool options: pool_size=%s, max_overflow=%s, pool_recycle=%s",
                    pool_size or "default",
                    max_overflow or "default",
                    pool_recycle or "default",
                )

        max_retries = 3
        for attempt in range(1, max_retries + 1):
            engine = sqlalchemy.create_engine(db_uri, **kwargs)
            try:
                sqlalchemy.inspect(engine)
                return engine
            except Exception as exc:
                if attempt < max_retries:
                    sleep_duration = 0.1 * ((2**attempt) - 1)
                    _logger.warning(
                        "Auth DB engine creation failed (attempt %d/%d): %s. " "Retrying in %.1fs",
                        attempt,
                        max_retries,
                        exc,
                        sleep_duration,
                    )
                    time.sleep(sleep_duration)
                else:
                    raise
        raise RuntimeError("unreachable: the last engine creation attempt re-raises its error")

    def ping(self) -> bool:
        """Lightweight database connectivity check for health probes.

        Returns:
            True if database is reachable, False otherwise.
        """
        from sqlalchemy import text

        try:
            with self.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    # Scorer CRUD (user-scoped)
    def create_scorer_permission(self, experiment_id: str, scorer_name: str, username: str, permission: str) -> ScorerPermission:
        return self.scorer_repo.grant_permission(experiment_id, scorer_name, username, permission)

    def get_scorer_permission(self, experiment_id: str, scorer_name: str, username: str) -> ScorerPermission:
        return self.scorer_repo.get_permission(experiment_id, scorer_name, username)

    def list_scorer_permissions(self, username: str) -> List[ScorerPermission]:
        return self.scorer_repo.list_permissions_for_user(username)

    def update_scorer_permission(self, experiment_id: str, scorer_name: str, username: str, permission: str) -> ScorerPermission:
        return self.scorer_repo.update_permission(experiment_id, scorer_name, username, permission)

    def delete_scorer_permission(self, experiment_id: str, scorer_name: str, username: str) -> None:
        return self.scorer_repo.revoke_permission(experiment_id, scorer_name, username)

    def delete_scorer_permissions_for_scorer(self, experiment_id: str, scorer_name: str) -> None:
        """Delete all stored permissions for a scorer.

        This is used when a scorer is deleted. Unlike experiment permissions (keyed by UUID),
        scorer permissions are keyed by (experiment_id, scorer_name, subject). If the scorer
        is later recreated with the same name, stale permission rows could either conflict
        with inserts or unintentionally grant access.

        Args:
            experiment_id: The experiment ID owning the scorer.
            scorer_name: The scorer name.
        """

        from mlflow_oidc_auth.db.models import (
            SqlScorerGroupPermission,
            SqlScorerPermission,
        )

        with self.ManagedSessionMaker() as session:
            session.query(SqlScorerPermission).filter(
                SqlScorerPermission.experiment_id == experiment_id,
                SqlScorerPermission.scorer_name == scorer_name,
            ).delete(synchronize_session=False)
            session.query(SqlScorerGroupPermission).filter(
                SqlScorerGroupPermission.experiment_id == experiment_id,
                SqlScorerGroupPermission.scorer_name == scorer_name,
            ).delete(synchronize_session=False)
            session.flush()

    @staticmethod
    def _experiment_keyed_models() -> list:
        """The tables keyed by an experiment id: user/group experiment grants, user/group scorer grants, schedule authors."""
        from mlflow_oidc_auth.db.models import (
            SqlExperimentGroupPermission,
            SqlExperimentPermission,
            SqlIssueDetectionScheduleAuthor,
            SqlScorerGroupPermission,
            SqlScorerPermission,
        )

        return [SqlExperimentPermission, SqlExperimentGroupPermission, SqlScorerPermission, SqlScorerGroupPermission, SqlIssueDetectionScheduleAuthor]

    def snapshot_experiment_grant_rows(self, experiment_ids: List[str]) -> Dict[str, Dict[str, List[int]]]:
        """Record the primary keys of every row keyed by one of these experiment ids, as of now.

        Covers the user and group experiment grants, the user and group scorer grants (a scorer belongs
        to an experiment) and the issue-detection schedule author. Regex grants are patterns, not ids,
        and are not included. Take the snapshot *before* establishing that the experiments are gone and
        pass it to :meth:`delete_experiment_grant_rows`: a row created afterwards (an experiment id
        reused by a new experiment) is then never deleted.

        Parameters:
            experiment_ids: Experiment ids to snapshot.

        Returns:
            ``{table name: {experiment id: [row ids]}}``; tables and ids without rows are omitted.

        Raises:
            sqlalchemy.exc.SQLAlchemyError: When the rows cannot be read; nothing is snapshotted then.
        """
        ids = sorted({str(i) for i in experiment_ids if i})
        snapshot: Dict[str, Dict[str, List[int]]] = {}
        if not ids:
            return snapshot
        with self.ManagedSessionMaker() as session:
            for model in self._experiment_keyed_models():
                per_experiment: Dict[str, List[int]] = {}
                for chunk in chunks(ids, IN_CLAUSE_CHUNK_SIZE):
                    for row_id, experiment_id in session.query(model.id, model.experiment_id).filter(model.experiment_id.in_(chunk)).all():
                        per_experiment.setdefault(experiment_id, []).append(row_id)
                if per_experiment:
                    snapshot[model.__tablename__] = per_experiment
        return snapshot

    def delete_experiment_grant_rows(self, snapshot: Dict[str, Dict[str, List[int]]], only_experiments: Optional[Iterable[str]] = None) -> int:
        """Delete exactly the rows named by a :meth:`snapshot_experiment_grant_rows` result, in one transaction.

        Rows inserted after the snapshot are never touched, whatever experiment id they carry. Either
        all tables are cleaned or none is. Rows are deleted in batches per table, not one statement per
        experiment.

        Parameters:
            snapshot: The result of :meth:`snapshot_experiment_grant_rows`.
            only_experiments: When given, only rows of these experiment ids are deleted.

        Returns:
            The number of rows deleted.

        Raises:
            sqlalchemy.exc.SQLAlchemyError: When a delete fails; the transaction is rolled back and nothing is deleted.
        """
        keep = None if only_experiments is None else {str(i) for i in only_experiments}
        deleted = 0
        with self.ManagedSessionMaker() as session:
            for model in self._experiment_keyed_models():
                pairs = [
                    (row_id, experiment_id)
                    for experiment_id, row_ids in snapshot.get(model.__tablename__, {}).items()
                    if keep is None or experiment_id in keep
                    for row_id in row_ids
                ]
                for chunk in chunks(pairs, IN_CLAUSE_CHUNK_SIZE):
                    # The experiment_id filter stays next to the row ids: a row id can be reused (SQLite
                    # reuses the highest id after a delete), so a row inserted after the snapshot may carry
                    # a snapshotted id for another experiment. It must not be deleted, which the
                    # experiments of this batch's own rows guard against.
                    deleted += (
                        session.query(model)
                        .filter(model.id.in_([row_id for row_id, _ in chunk]), model.experiment_id.in_(sorted({experiment_id for _, experiment_id in chunk})))
                        .delete(synchronize_session=False)
                    )
            session.flush()
        return deleted

    def list_experiment_ids_with_grants(self) -> List[str]:
        """The distinct experiment ids that any experiment/scorer grant row or schedule-author row names.

        Returns:
            Sorted experiment ids.

        Raises:
            sqlalchemy.exc.SQLAlchemyError: When the rows cannot be read.
        """
        found = set()
        with self.ManagedSessionMaker() as session:
            for model in self._experiment_keyed_models():
                found.update(row[0] for row in session.query(model.experiment_id).distinct().all())
        return sorted(found)

    # Scorer permissions (group-scoped)
    def create_group_scorer_permission(self, group_name: str, experiment_id: str, scorer_name: str, permission: str):
        return self.scorer_group_repo.grant_group_permission(group_name, experiment_id, scorer_name, permission)

    def update_group_scorer_permission(self, group_name: str, experiment_id: str, scorer_name: str, permission: str) -> ScorerGroupRegexPermission:
        return self.scorer_group_repo.update_group_permission(group_name, experiment_id, scorer_name, permission)

    def delete_group_scorer_permission(self, group_name: str, experiment_id: str, scorer_name: str) -> None:
        return self.scorer_group_repo.revoke_group_permission(group_name, experiment_id, scorer_name)

    def list_group_scorer_permissions(self, group_name: str):
        return self.scorer_group_repo.list_permissions_for_group(group_name)

    def get_user_groups_scorer_permission(self, experiment_id: str, scorer_name: str, username: str):
        return self.scorer_group_repo.get_group_permission_for_user_scorer(experiment_id, scorer_name, username)

    # Scorer regex (user-scoped)
    def create_scorer_regex_permission(self, regex: str, priority: int, permission: str, username: str) -> ScorerRegexPermission:
        return self.scorer_regex_repo.grant(regex=regex, priority=priority, permission=permission, username=username)

    def list_scorer_regex_permissions(self, username: str) -> List[ScorerRegexPermission]:
        return self.scorer_regex_repo.list_regex_for_user(username)

    def get_scorer_regex_permission(self, username: str, id: int) -> ScorerRegexPermission:
        return self.scorer_regex_repo.get(username=username, id=id)

    def update_scorer_regex_permission(self, id: int, regex: str, priority: int, permission: str, username: str) -> ScorerRegexPermission:
        return self.scorer_regex_repo.update(
            id=id,
            regex=regex,
            priority=priority,
            permission=permission,
            username=username,
        )

    def delete_scorer_regex_permission(self, id: int, username: str) -> None:
        return self.scorer_regex_repo.revoke(id=id, username=username)

    # Scorer regex (group-scoped)
    def create_group_scorer_regex_permission(self, group_name: str, regex: str, priority: int, permission: str) -> ScorerGroupRegexPermission:
        return self.scorer_group_regex_repo.grant(group_name=group_name, regex=regex, priority=priority, permission=permission)

    def list_group_scorer_regex_permissions_for_groups_ids(self, group_ids: List[int]) -> List[ScorerGroupRegexPermission]:
        return self.scorer_group_regex_repo.list_permissions_for_groups_ids(group_ids)

    def list_group_scorer_regex_permissions(self, group_name: str) -> List[ScorerGroupRegexPermission]:
        from mlflow_oidc_auth.db.models import SqlGroup

        with self.ManagedSessionMaker() as session:
            group = session.query(SqlGroup).filter(SqlGroup.group_name == group_name).one_or_none()
            if group is None:
                return []
            return self.scorer_group_regex_repo.list_permissions_for_groups_ids([group.id])

    def get_group_scorer_regex_permission(self, group_name: str, id: int) -> ScorerGroupRegexPermission:
        return self.scorer_group_regex_repo.get(group_name=group_name, id=id)

    def update_group_scorer_regex_permission(self, id: int, group_name: str, regex: str, priority: int, permission: str) -> ScorerGroupRegexPermission:
        return self.scorer_group_regex_repo.update(
            id=id,
            group_name=group_name,
            regex=regex,
            priority=priority,
            permission=permission,
        )

    def delete_group_scorer_regex_permission(self, id: int, group_name: str) -> None:
        return self.scorer_group_regex_repo.revoke(id=id, group_name=group_name)

    def authenticate_user(self, username: str, password: str) -> bool:
        """Whether ``password`` is a live access token of ``username`` (issue #189)."""
        return self.user_token_repo.authenticate(username, password)

    def check_user_token(self, username: str, password: str) -> TokenCheck:
        """Like :meth:`authenticate_user`, but says why a credential failed (#244).

        Parameters:
            username: The normalised username.
            password: The presented access token.

        Returns:
            ``TokenCheck.OK`` (truthy) when valid, otherwise the failure reason. The reason is for
            the operator's audit trail and must never reach the client.
        """
        return self.user_token_repo.check(username, password)

    def lookup_user_token(self, username: str, password: str) -> Union[TokenCheck, TokenCandidate]:
        """Stage one of :meth:`check_user_token`: the query, with nothing hashed.

        Parameters:
            username: The normalised username.
            password: The presented access token (never logged).

        Returns:
            ``TokenCheck.MALFORMED``, ``UNKNOWN_USER`` or ``UNKNOWN`` when there is nothing to verify
            against; otherwise a :class:`TokenCandidate` for :meth:`verify_user_token`.

        Raises:
            MlflowException: The store could not be read (the managed session wraps database errors).
        """
        return self.user_token_repo.lookup(username, password)

    def verify_user_token(self, candidate: TokenCandidate, password: str) -> TokenCheck:
        """Stage two of :meth:`check_user_token`: the hash verification of what :meth:`lookup_user_token` found.

        Parameters:
            candidate: What :meth:`lookup_user_token` returned.
            password: The presented access token (never logged).

        Returns:
            ``TokenCheck.OK``, or ``MISMATCH``, ``EXPIRED`` or ``UNKNOWN`` (revoked since the lookup).

        Raises:
            MlflowException: The store could not be written while recording the use.
        """
        return self.user_token_repo.verify(candidate, password)

    def create_user_token(self, username: str, name: str, expires_at: datetime, created_by: Optional[str]):
        """Issue a named access token. Returns ``(record, plaintext)``; the plaintext is not stored."""
        return self.user_token_repo.create(username, name, expires_at, created_by)

    def replace_user_token(self, username: str, name: str, expires_at: datetime, created_by: Optional[str]):
        """Issue a token named ``name``, replacing any of that name. Returns ``(record, plaintext, replaced)``."""
        return self.user_token_repo.replace(username, name, expires_at, created_by)

    def list_user_tokens(self, username: str):
        """Every access token of ``username``, expired ones included. Records carry no hash."""
        return self.user_token_repo.list(username)

    def delete_user_token(self, username: str, token_id: int):
        """Delete one access token of ``username``. Returns the deleted record."""
        return self.user_token_repo.delete(username, token_id)

    def delete_user_tokens(self, username: str) -> int:
        """Delete every access token of ``username``. Returns how many were deleted."""
        return self.user_token_repo.delete_all(username)

    def create_user(
        self,
        username: str,
        display_name: str,
        is_admin: bool = False,
        is_service_account=False,
        *,
        written_by: Optional[str] = None,
        service_account_source: Optional[str] = None,
    ):
        """Create a ``manual`` user row. Refused, and never re-owned, if the username exists (#360)."""
        return self.user_repo.create(username, display_name, is_admin, is_service_account, written_by=written_by, service_account_source=service_account_source)

    def set_service_account_source(self, username: str, source: str) -> None:
        """Record how service account ``username`` signs in (see utils/service_accounts.py)."""
        self.user_repo.set_service_account_source(username, source)

    def set_can_create_workspaces(self, username: str, allowed: bool) -> bool:
        """Let a user create workspaces, or stop letting them (#539). Returns whether it changed."""
        return self.user_repo.set_can_create_workspaces(username, allowed)

    def create_auth_session(self, username: str, expires_at, provider_id: Optional[str] = None, encrypted_tokens: Optional[str] = None) -> str:
        """Open a server-side session and return its opaque id (issue #310).

        ``encrypted_tokens`` is the session's provider token blob, already encrypted (#367).
        """
        return self.auth_session_repo.create(username, expires_at, provider_id, encrypted_tokens=encrypted_tokens)

    def store_auth_session_tokens(self, session_id: str, encrypted_tokens: Optional[str]) -> bool:
        """Replace a live session's encrypted provider tokens. True if it was updated (#367)."""
        return self.auth_session_repo.store_tokens(session_id, encrypted_tokens)

    def auth_session_refresh_guard(self, session_id: str):
        """Context manager holding exclusive refresh rights over one session (#367).

        Yields a ``RefreshGuard`` whose ``encrypted_tokens`` is read after acquiring.
        """
        return self.auth_session_repo.refresh_guard(session_id)

    def create_auth_state(self, provider_id: str, **kwargs) -> str:
        """Start a login attempt and return its ``state`` (issue #316)."""
        return self.auth_state_repo.create(provider_id, **kwargs)

    def consume_auth_state(self, state: str):
        """Take the login attempt named by ``state``, removing it. None if there is none."""
        return self.auth_state_repo.consume(state)

    def resolve_auth_session(self, session_id: str):
        """Resolve a session id to its user in one statement, or None if it is not honoured."""
        return self.auth_session_repo.resolve(session_id)

    def revoke_auth_session(self, session_id: str) -> bool:
        """Revoke one session. True if it was live until now."""
        return self.auth_session_repo.revoke(session_id)

    def revoke_all_auth_sessions(self, username: str) -> int:
        """Revoke every live session for a user. Returns how many were revoked."""
        return self.auth_session_repo.revoke_all_for_user(username)

    def list_live_auth_session_details(self, username: str):
        """A user's live sessions for administration (#325). Never carries a full session id."""
        return self.auth_session_repo.list_live_details_for_user(username)

    def revoke_auth_session_by_pk(self, username: str, session_pk: int) -> bool:
        """Revoke one of ``username``'s sessions by row id. False if it is not a live session of theirs."""
        return self.auth_session_repo.revoke_by_pk_for_user(username, session_pk)

    def list_live_auth_sessions_for_provider(self, username: str, provider_id: str):
        """``(session_id, encrypted_tokens)`` for a user's live sessions opened by one provider (#329)."""
        return self.auth_session_repo.list_live_for_provider(username, provider_id)

    def record_saml_assertion(self, assertion_id: str, provider_id: str, not_on_or_after) -> bool:
        """Record an accepted SAML assertion. False when it was already recorded — a replay (#328)."""
        return self.saml_assertion_repo.record(assertion_id, provider_id, not_on_or_after)

    def release_saml_assertion(self, assertion_id: str) -> bool:
        """Forget one recorded SAML message ID so it can be processed again (a failed SLO, #329)."""
        return self.saml_assertion_repo.release(assertion_id)

    def delete_expired_saml_assertions(self, before=None) -> int:
        """Sweep replay records for assertions that can no longer validate. Returns the count."""
        return self.saml_assertion_repo.delete_expired(before)

    def has_user(self, username: str) -> bool:
        return self.user_repo.exist(username)

    def get_user(self, username: str) -> User:
        return self.user_repo.get(username)

    def get_user_profile(self, username: str) -> User:
        """Return a lightweight user entity for UI/admin checks.

        Unlike `get_user`, this method avoids loading permission collections.
        It is suitable for endpoints that only need basic user metadata.
        """

        return self.user_repo.get_profile(username)

    def list_users(self, is_service_account: bool = False, all: bool = False) -> List[User]:
        return self.user_repo.list(is_service_account, all)

    def list_usernames(self, is_service_account: bool = False) -> List[str]:
        """Return only usernames without loading permission relationships."""
        return self.user_repo.list_usernames(is_service_account)

    def list_user_names(self, is_service_account: bool = False) -> List[dict]:
        """Usernames with their display names, without loading permission relationships."""
        return self.user_repo.list_user_names(is_service_account)

    def update_user(
        self,
        username: str,
        is_admin: Optional[bool] = None,
        is_service_account: Optional[bool] = None,
        active: Optional[bool] = None,
        managed_by: Optional[str] = None,
        written_by: Optional[str] = None,
        admin_override: bool = False,
        revoke_tokens: bool = False,
    ) -> User:
        """Update the supplied fields of a user, leaving omitted ones untouched.

        ``None`` means "not supplied": the corresponding column is left as it is. See
        :meth:`mlflow_oidc_auth.repository.user.UserRepository.update` (issue #338).

        Parameters:
            username: Identity key of the user to update.
            is_admin: New administrator flag.
            is_service_account: New service-account flag.
            active: Whether the account may authenticate.
            managed_by: Which source owns this row.
            written_by: Which source is performing this write, for the ownership guard.
            admin_override: Break glass for a row another source owns.
            revoke_tokens: Delete every access token of the user in the same transaction.

        Returns:
            User: The updated user entity.

        Raises:
            MlflowException: If the user does not exist.
        """
        updated = self.user_repo.update(
            username=username,
            is_admin=is_admin,
            is_service_account=is_service_account,
            active=active,
            managed_by=managed_by,
            written_by=written_by,
            admin_override=admin_override,
            revoke_tokens=revoke_tokens,
        )
        if active is False or is_admin is False:
            # A deactivated or demoted writer's schedules may have to stop.
            from mlflow_oidc_auth.utils.schedule_guard_signal import notify_schedule_guard

            notify_schedule_guard()
        return updated

    def delete_user(self, username: str, *, written_by: Optional[str] = None, admin_override: bool = False, actor: Optional[str] = None):
        """Hard-delete a user through the ownership guard (#360). See :meth:`UserRepository.delete`."""
        return self.user_repo.delete(username, written_by=written_by, admin_override=admin_override, actor=actor)

    def create_experiment_permission(self, experiment_id: str, username: str, permission: str, traces_permission: Optional[str] = None) -> ExperimentPermission:
        return self.experiment_repo.grant_permission(experiment_id, username, permission, traces_permission=traces_permission)

    def get_experiment_permission(self, experiment_id: str, username: str) -> ExperimentPermission:
        return self.experiment_repo.get_permission(experiment_id, username)

    def get_user_groups_experiment_permission(self, experiment_id: str, username: str) -> ExperimentPermission:
        return self.experiment_group_repo.get_group_permission_for_user_experiment(experiment_id, username)

    def list_experiment_permissions(self, username: str) -> List[ExperimentPermission]:
        return self.experiment_repo.list_permissions_for_user(username)

    def list_group_experiment_permissions(self, group_name: str) -> List[ExperimentPermission]:
        return self.experiment_group_repo.list_permissions_for_group(group_name)

    def list_group_id_experiment_permissions(self, group_id: int) -> List[ExperimentPermission]:
        return self.experiment_group_repo.list_permissions_for_group_id(group_id)

    def list_user_groups_experiment_permissions(self, username: str) -> List[ExperimentPermission]:
        return self.experiment_group_repo.list_permissions_for_user_groups(username)

    def update_experiment_permission(self, experiment_id: str, username: str, permission: str, traces_permission: Optional[str] = None) -> ExperimentPermission:
        return self.experiment_repo.update_permission(experiment_id, username, permission, traces_permission=traces_permission)

    def delete_experiment_permission(self, experiment_id: str, username: str):
        return self.experiment_repo.revoke_permission(experiment_id, username)

    def create_registered_model_permission(self, name: str, username: str, permission: str) -> RegisteredModelPermission:
        return self.registered_model_repo.create(name, username, permission)

    def get_registered_model_permission(self, name: str, username: str) -> RegisteredModelPermission:
        return self.registered_model_repo.get(name, username)

    def get_user_groups_registered_model_permission(self, name: str, username: str) -> RegisteredModelPermission:
        return self.registered_model_group_repo.get_for_user(name, username)

    def list_registered_model_permissions(self, username: str) -> List[RegisteredModelPermission]:
        return self.registered_model_repo.list_for_user(username)

    def list_user_groups_registered_model_permissions(self, username: str) -> List[RegisteredModelPermission]:
        return self.registered_model_group_repo.list_for_user(username)

    def list_user_grants(self, resource_type: str, username: str) -> list:
        """Every direct grant of ``username`` on ``resource_type``, in precedence order, in one JOIN.

        For the grant context (``utils/grant_context.py``). Of several grants on one resource the
        first is the one the per-resource lookup returns (``_GrantWorkspaceScope._precedence``).
        Prompts are registered models: pass ``"registered_model"``.

        Parameters:
            resource_type: One of ``experiment``, ``registered_model``, ``scorer``,
                ``gateway_endpoint``, ``gateway_secret``, ``gateway_model_definition``, ``mcp_server``, ``skill``.
            username: The user.

        Returns:
            The grant entities.

        Raises:
            KeyError: For an unknown resource type.
        """
        repos = {
            "experiment": self.experiment_repo,
            "registered_model": self.registered_model_repo,
            "scorer": self.scorer_repo,
            "gateway_endpoint": self.gateway_endpoint_repo,
            "gateway_secret": self.gateway_secret_repo,
            "gateway_model_definition": self.gateway_model_definition_repo,
            "mcp_server": self.mcp_server_repo,
            "skill": self.skill_repo,
        }
        return repos[resource_type].list_permissions_for_user_by_precedence(username)

    def list_user_groups_grants(self, resource_type: str, username: str) -> list:
        """Every grant on ``resource_type`` held by a group ``username`` belongs to, in one JOIN.

        For the grant context (``utils/grant_context.py``), which folds them per resource. Grants
        on name-keyed resources are those of the request's grant workspace, as for the
        per-resource lookups. Prompts are registered models: pass ``"registered_model"``.

        Parameters:
            resource_type: One of ``experiment``, ``registered_model``, ``scorer``,
                ``gateway_endpoint``, ``gateway_secret``, ``gateway_model_definition``, ``mcp_server``, ``skill``.
            username: The user.

        Returns:
            The grant entities, ordered by group id.

        Raises:
            KeyError: For a resource type without group grants.
        """
        repos = {
            "experiment": self.experiment_group_repo,
            "registered_model": self.registered_model_group_repo,
            "scorer": self.scorer_group_repo,
            "gateway_endpoint": self.gateway_endpoint_group_repo,
            "gateway_secret": self.gateway_secret_group_repo,
            "gateway_model_definition": self.gateway_model_definition_group_repo,
            "mcp_server": self.mcp_server_group_repo,
            "skill": self.skill_group_repo,
        }
        return repos[resource_type].list_permissions_for_user_groups(username)

    def update_registered_model_permission(self, name: str, username: str, permission: str) -> RegisteredModelPermission:
        return self.registered_model_repo.update(name, username, permission)

    def rename_registered_model_permissions(self, old_name: str, new_name: str):
        return self.registered_model_repo.rename(old_name, new_name)

    def delete_registered_model_permission(self, name: str, username: str):
        return self.registered_model_repo.delete(name, username)

    def wipe_registered_model_permissions(self, name: str):
        return self.registered_model_repo.wipe(name)

    def list_experiment_permissions_for_experiment(self, experiment_id: str) -> List[ExperimentPermission]:
        return self.experiment_repo.list_permissions_for_experiment(experiment_id)

    def populate_groups(self, group_names: List[str], written_by: Optional[str] = None) -> List[str]:
        """Create the missing groups, owned by ``written_by`` (default ``manual``).

        Returns the subset of ``group_names`` this call actually inserted; see
        :meth:`GroupRepository.create_groups`.
        """
        return self.group_repo.create_groups(group_names, written_by=written_by)

    def get_groups(self) -> List[str]:
        return self.group_repo.list_groups()

    def get_group_users(self, group_name: str) -> List[User]:
        return self.group_repo.list_group_members(group_name)

    def add_user_to_group(self, username: str, group_name: str, **kwargs) -> None:
        """Add one membership, owned by ``written_by`` (default ``manual``)."""
        return self.group_repo.add_user_to_group(username, group_name, **kwargs)

    def remove_user_from_group(self, username: str, group_name: str, **kwargs) -> None:
        """Remove one membership through the ownership guard (``written_by``, ``admin_override``, ``actor``)."""
        return self.group_repo.remove_user_from_group(username, group_name, **kwargs)

    def get_groups_for_user(self, username: str) -> List[str]:
        return self.group_repo.list_groups_for_user(username)

    def get_group_names_by_ids(self, group_ids: List[int]) -> Dict[int, str]:
        """The names of the groups with the given ids; an id without a group is left out."""
        return self.group_repo.names_by_ids(group_ids)

    def list_user_groups_holding(self, kind: GrantKind, key: Tuple[str, ...], username: str, permission: str) -> List[str]:
        """The user's groups whose direct grant on one resource is ``permission``; see ``GroupRepository``."""
        return self.group_repo.list_user_groups_holding(kind, key, username, permission)

    def get_groups_ids_for_user(self, username: str) -> List[int]:
        return self.group_repo.list_group_ids_for_user(username)

    def set_user_groups(
        self,
        username: str,
        group_names: List[str],
        *,
        written_by: Optional[str] = None,
        admin_override: bool = False,
        actor: Optional[str] = None,
    ):
        """Sync a user's membership as ``written_by`` sees it, through the ownership guard (#360).

        See :meth:`GroupRepository.set_groups_for_user` for which memberships are added, kept and
        removed.
        """
        return self.group_repo.set_groups_for_user(username, group_names, written_by=written_by, admin_override=admin_override, actor=actor)

    def get_group_experiments(self, group_name: str) -> List[ExperimentPermission]:
        return self.experiment_group_repo.list_permissions_for_group(group_name)

    def create_group_experiment_permission(
        self, group_name: str, experiment_id: str, permission: str, traces_permission: Optional[str] = None
    ) -> ExperimentPermission:
        return self.experiment_group_repo.grant_group_permission(group_name, experiment_id, permission, traces_permission=traces_permission)

    def delete_group_experiment_permission(self, group_name: str, experiment_id: str) -> None:
        return self.experiment_group_repo.revoke_group_permission(group_name, experiment_id)

    def update_group_experiment_permission(
        self, group_name: str, experiment_id: str, permission: str, traces_permission: Optional[str] = None
    ) -> ExperimentPermission:
        return self.experiment_group_repo.update_group_permission(group_name, experiment_id, permission, traces_permission=traces_permission)

    def get_group_models(self, group_name: str) -> List[RegisteredModelPermission]:
        return self.registered_model_group_repo.get(group_name)

    def create_group_model_permission(self, group_name: str, name: str, permission: str):
        return self.registered_model_group_repo.create(group_name, name, permission)

    def rename_group_model_permissions(self, old_name: str, new_name: str):
        return self.registered_model_group_repo.rename(old_name, new_name)

    def delete_group_model_permission(self, group_name: str, name: str):
        return self.registered_model_group_repo.delete(group_name, name)

    def wipe_group_model_permissions(self, name: str):
        return self.registered_model_group_repo.wipe(name)

    def update_group_model_permission(self, group_name: str, name: str, permission: str):
        return self.registered_model_group_repo.update(group_name, name, permission)

    # Prompt CRUD
    def create_group_prompt_permission(self, group_name: str, name: str, permission: str):
        return self.prompt_group_repo.grant_group_permission(group_name, name, permission)

    def get_group_prompts(self, group_name: str) -> List[RegisteredModelPermission]:
        return self.prompt_group_repo.list_permissions_for_group(group_name)

    def update_group_prompt_permission(self, group_name: str, name: str, permission: str):
        return self.prompt_group_repo.update_group_permission(group_name, name, permission)

    def delete_group_prompt_permission(self, group_name: str, name: str):
        return self.prompt_group_repo.revoke_group_permission(group_name, name)

    # Experiment regex CRUD
    def create_experiment_regex_permission(self, regex: str, priority: int, permission: str, username: str, traces_permission: Optional[str] = None):
        return self.experiment_regex_repo.grant(regex, priority, permission, username, traces_permission=traces_permission)

    def get_experiment_regex_permission(self, username: str, id: int) -> ExperimentRegexPermission:
        return self.experiment_regex_repo.get(username=username, id=id)

    def list_experiment_regex_permissions(self, username: str) -> List[ExperimentRegexPermission]:
        return self.experiment_regex_repo.list_regex_for_user(username)

    def update_experiment_regex_permission(
        self, regex: str, priority: int, permission: str, username: str, id: int, traces_permission: Optional[str] = None
    ) -> ExperimentRegexPermission:
        return self.experiment_regex_repo.update(
            regex=regex,
            priority=priority,
            permission=permission,
            username=username,
            id=id,
            traces_permission=traces_permission,
        )

    def delete_experiment_regex_permission(self, username: str, id: int) -> None:
        return self.experiment_regex_repo.revoke(username=username, id=id)

    # Experiment regex group CRUD
    def create_group_experiment_regex_permission(
        self, group_name: str, regex: str, priority: int, permission: str, traces_permission: Optional[str] = None
    ) -> ExperimentGroupRegexPermission:
        return self.experiment_group_regex_repo.grant(group_name, regex, priority, permission, traces_permission=traces_permission)

    def get_group_experiment_regex_permission(self, group_name: str, id: int) -> ExperimentGroupRegexPermission:
        return self.experiment_group_regex_repo.get(group_name, id)

    def list_group_experiment_regex_permissions(self, group_name: str) -> List[ExperimentGroupRegexPermission]:
        return self.experiment_group_regex_repo.list_permissions_for_group(group_name)

    def list_group_experiment_regex_permissions_for_groups(self, group_names: List[str]) -> List[ExperimentGroupRegexPermission]:
        return self.experiment_group_regex_repo.list_permissions_for_groups(group_names)

    def list_group_experiment_regex_permissions_for_groups_ids(self, group_ids: List[int]) -> List[ExperimentGroupRegexPermission]:
        return self.experiment_group_regex_repo.list_permissions_for_groups_ids(group_ids)

    def update_group_experiment_regex_permission(
        self, id: int, group_name: str, regex: str, priority: int, permission: str, traces_permission: Optional[str] = None
    ) -> ExperimentGroupRegexPermission:
        return self.experiment_group_regex_repo.update(id, group_name, regex, priority, permission, traces_permission=traces_permission)

    def delete_group_experiment_regex_permission(self, group_name: str, id: int) -> None:
        return self.experiment_group_regex_repo.revoke(group_name, id)

    # Registered model regex CRUD
    def create_registered_model_regex_permission(self, regex: str, priority: int, permission: str, username: str):
        return self.registered_model_regex_repo.grant(regex, priority, permission, username)

    def get_registered_model_regex_permission(self, id: int, username: str) -> RegisteredModelRegexPermission:
        return self.registered_model_regex_repo.get(username=username, id=id)

    def list_registered_model_regex_permissions(self, username: str) -> List[RegisteredModelRegexPermission]:
        return self.registered_model_regex_repo.list_regex_for_user(username)

    def update_registered_model_regex_permission(self, id: int, regex: str, priority: int, permission: str, username: str) -> RegisteredModelRegexPermission:
        return self.registered_model_regex_repo.update(regex=regex, priority=priority, permission=permission, username=username, id=id)

    def delete_registered_model_regex_permission(self, id: int, username: str) -> None:
        return self.registered_model_regex_repo.revoke(username=username, id=id)

    # Registered model regex group CRUD
    def create_group_registered_model_regex_permission(
        self, group_name: str, regex: str, priority: int, permission: str
    ) -> RegisteredModelGroupRegexPermission:
        return self.registered_model_group_regex_repo.grant(group_name=group_name, regex=regex, priority=priority, permission=permission)

    def get_group_registered_model_regex_permission(self, group_name: str, id: int) -> RegisteredModelGroupRegexPermission:
        return self.registered_model_group_regex_repo.get(id=id, group_name=group_name)

    def list_group_registered_model_regex_permissions(self, group_name: str) -> List[RegisteredModelGroupRegexPermission]:
        return self.registered_model_group_regex_repo.list_permissions_for_group(group_name)

    def list_group_registered_model_regex_permissions_for_groups(self, group_names: List[str]) -> List[RegisteredModelGroupRegexPermission]:
        return self.registered_model_group_regex_repo.list_permissions_for_groups(group_names)

    def list_group_registered_model_regex_permissions_for_groups_ids(self, group_ids: List[int]) -> List[RegisteredModelGroupRegexPermission]:
        return self.registered_model_group_regex_repo.list_permissions_for_groups_ids(group_ids)

    def update_group_registered_model_regex_permission(
        self, id: int, group_name: str, regex: str, priority: int, permission: str
    ) -> RegisteredModelGroupRegexPermission:
        return self.registered_model_group_regex_repo.update(
            id=id,
            group_name=group_name,
            regex=regex,
            priority=priority,
            permission=permission,
        )

    def delete_group_registered_model_regex_permission(self, group_name: str, id: int) -> None:
        return self.registered_model_group_regex_repo.revoke(group_name=group_name, id=id)

    # Prompt regex CRUD. The prompt repositories only see prompt rows (``permission_kinds.PROMPT.extra_filter``).
    def create_prompt_regex_permission(self, regex: str, priority: int, permission: str, username: str):
        return self.prompt_regex_repo.grant(regex=regex, priority=priority, permission=permission, username=username)

    def get_prompt_regex_permission(self, id: int, username: str) -> RegisteredModelRegexPermission:
        return self.prompt_regex_repo.get(username=username, id=id)

    def list_prompt_regex_permissions(self, username: str) -> List[RegisteredModelRegexPermission]:
        return self.prompt_regex_repo.list_regex_for_user(username=username)

    def update_prompt_regex_permission(self, id: int, regex: str, priority: int, permission: str, username: str) -> RegisteredModelRegexPermission:
        return self.prompt_regex_repo.update(regex=regex, priority=priority, permission=permission, username=username, id=id)

    def delete_prompt_regex_permission(self, id: int, username: str) -> None:
        return self.prompt_regex_repo.revoke(username=username, id=id)

    # Prompt regex group CRUD
    def create_group_prompt_regex_permission(self, regex: str, priority: int, permission: str, group_name: str):
        return self.prompt_group_regex_repo.grant(group_name=group_name, regex=regex, priority=priority, permission=permission)

    def get_group_prompt_regex_permission(self, id: int, group_name: str) -> RegisteredModelGroupRegexPermission:
        return self.prompt_group_regex_repo.get(group_name=group_name, id=id)

    def list_group_prompt_regex_permissions(self, group_name: str) -> List[RegisteredModelGroupRegexPermission]:
        return self.prompt_group_regex_repo.list_permissions_for_group(group_name)

    def list_group_prompt_regex_permissions_for_groups(self, group_names: List[str]) -> List[RegisteredModelGroupRegexPermission]:
        return self.prompt_group_regex_repo.list_permissions_for_groups(group_names)

    def list_group_prompt_regex_permissions_for_groups_ids(self, group_ids: List[int]) -> List[RegisteredModelGroupRegexPermission]:
        return self.prompt_group_regex_repo.list_permissions_for_groups_ids(group_ids)

    def update_group_prompt_regex_permission(self, id: int, regex: str, priority: int, permission: str, group_name: str) -> RegisteredModelGroupRegexPermission:
        return self.prompt_group_regex_repo.update(id=id, group_name=group_name, regex=regex, priority=priority, permission=permission)

    def delete_group_prompt_regex_permission(self, id: int, group_name: str) -> None:
        return self.prompt_group_regex_repo.revoke(group_name=group_name, id=id)

    # gateway_secret_repo
    def create_gateway_secret_permission(self, gateway_name: str, username: str, permission: str):
        return self.gateway_secret_repo.grant_permission(gateway_name, username, permission)

    def get_gateway_secret_permission(self, gateway_name: str, username: str):
        return self.gateway_secret_repo.get_permission(gateway_name, username)

    def list_gateway_secret_permissions(self, username: str):
        return self.gateway_secret_repo.list_permissions_for_user(username)

    def update_gateway_secret_permission(self, gateway_name: str, username: str, permission: str):
        return self.gateway_secret_repo.update_permission(gateway_name, username, permission)

    def delete_gateway_secret_permission(self, gateway_name: str, username: str) -> None:
        return self.gateway_secret_repo.revoke_permission(gateway_name, username)

    def grant_creator_gateway_secret_permission(self, gateway_name: str, username: str):
        """Make ``username`` the only permission holder of a just-created gateway secret.

        Parameters:
            gateway_name: The secret name.
            username: The creator.
        """
        return self._grant_creator_of_new_resource(self.gateway_secret_repo, self.gateway_secret_group_repo, gateway_name, username)

    def wipe_gateway_secret_permissions(self, gateway_name: str) -> None:
        """Delete all user and group permissions for a gateway secret, in one transaction."""
        self._wipe_name_keyed_permissions((self.gateway_secret_repo, self.gateway_secret_group_repo), gateway_name)

    # gateway_secret_group_repo
    def create_group_gateway_secret_permission(self, group_name: str, gateway_name: str, permission: str):
        return self.gateway_secret_group_repo.grant_group_permission(group_name, gateway_name, permission)

    def list_group_gateway_secret_permissions(self, group_name: str):
        return self.gateway_secret_group_repo.list_permissions_for_group(group_name)

    def get_user_groups_gateway_secret_permission(self, gateway_name: str, group_name: str):
        return self.gateway_secret_group_repo.get_group_permission_for_user(gateway_name, group_name)

    def get_user_gateway_secret_group_permission(self, gateway_name: str, username: str):
        """The most permissive grant any of ``username``'s groups holds on the resource.

        For permission resolution. ``get_user_groups_gateway_secret_permission`` takes a group
        name and serves the group permission API.
        """
        return self.gateway_secret_group_repo.get_group_permission_for_user_resource(gateway_name, username)

    def update_group_gateway_secret_permission(self, group_name: str, gateway_name: str, permission: str):
        return self.gateway_secret_group_repo.update_group_permission(group_name, gateway_name, permission)

    def delete_group_gateway_secret_permission(self, group_name: str, gateway_name: str):
        return self.gateway_secret_group_repo.revoke_group_permission(group_name, gateway_name)

    # gateway_secret_regex_repo
    def create_gateway_secret_regex_permission(self, regex: str, priority: int, permission: str, username: str):
        return self.gateway_secret_regex_repo.grant(regex, priority, permission, username)

    def get_gateway_secret_regex_permission(self, id: int, username: str):
        return self.gateway_secret_regex_repo.get(id, username)

    def list_gateway_secret_regex_permissions(self, username: str):
        return self.gateway_secret_regex_repo.list_regex_for_user(username)

    def update_gateway_secret_regex_permission(self, id: int, regex: str, priority: int, permission: str, username: str):
        return self.gateway_secret_regex_repo.update(id, regex, priority, permission, username)

    def delete_gateway_secret_regex_permission(self, id: int, username: str):
        return self.gateway_secret_regex_repo.revoke(id, username)

    # gateway_secret_group_regex_repo
    def create_group_gateway_secret_regex_permission(self, group_name: str, regex: str, priority: int, permission: str):
        return self.gateway_secret_group_regex_repo.grant(group_name, regex, priority, permission)

    def get_group_gateway_secret_regex_permission(self, id: int, group_name: str):
        return self.gateway_secret_group_regex_repo.get(id, group_name)

    def list_group_gateway_secret_regex_permissions(self, group_name: str):
        return self.gateway_secret_group_regex_repo.list_permissions_for_group(group_name)

    def list_group_gateway_secret_regex_permissions_for_groups_ids(self, group_ids: List[int]) -> List[GatewaySecretGroupRegexPermission]:
        return self.gateway_secret_group_regex_repo.list_permissions_for_groups_ids(group_ids)

    def update_group_gateway_secret_regex_permission(self, id: int, group_name: str, regex: str, priority: int, permission: str):
        return self.gateway_secret_group_regex_repo.update(id, group_name, regex, priority, permission)

    def delete_group_gateway_secret_regex_permission(self, id: int, group_name: str):
        return self.gateway_secret_group_regex_repo.revoke(id, group_name)

    # gateway_endpoint_repo
    def create_gateway_endpoint_permission(self, gateway_name: str, username: str, permission: str):
        return self.gateway_endpoint_repo.grant_permission(gateway_name, username, permission)

    def get_gateway_endpoint_permission(self, gateway_name: str, username: str):
        return self.gateway_endpoint_repo.get_permission(gateway_name, username)

    def list_gateway_endpoint_permissions(self, username: str):
        return self.gateway_endpoint_repo.list_permissions_for_user(username)

    def update_gateway_endpoint_permission(self, gateway_name: str, username: str, permission: str):
        return self.gateway_endpoint_repo.update_permission(gateway_name, username, permission)

    def delete_gateway_endpoint_permission(self, gateway_name: str, username: str) -> None:
        return self.gateway_endpoint_repo.revoke_permission(gateway_name, username)

    def _name_keyed_permission_ids(self, repos, name: str) -> list[list[int]]:
        """Ids of the user and group permission rows stored under ``name``, one list per repository.

        Parameters:
            repos: The resource type's user and group permission repositories.
            name: The resource name.

        Returns:
            One list of row ids per repository, in the order of ``repos``.
        """
        with self.ManagedSessionMaker() as session:
            return [repo._ids_in(session, name) for repo in repos]

    def _move_name_keyed_permissions(self, repos, old_name: str, new_name: str, permission_ids=None) -> None:
        """Move the user and group permissions of a renamed resource to its new name, atomically.

        MLflow only renames onto a free name, so rows already on ``new_name`` are left over from an
        earlier resource of that name. They are removed first, in the same transaction: the move
        would otherwise collide with them on the unique key, or hand them to the renamed resource.

        With ``permission_ids`` (recorded before MLflow ran the rename), only those rows move: once
        MLflow has released ``old_name`` a new resource may take it, and its creator's grant must
        stay with it.

        Parameters:
            repos: The resource type's user and group permission repositories.
            old_name: The name before the rename.
            new_name: The name after the rename.
            permission_ids: Optional row ids per repository, as returned by ``_name_keyed_permission_ids``.
        """
        if old_name == new_name:
            return
        with self.ManagedSessionMaker(read_only=False) as session:
            for repo in repos:
                repo._wipe_in(session, new_name)
            for index, repo in enumerate(repos):
                if permission_ids is None:
                    repo._rename_in(session, old_name, new_name)
                else:
                    repo._rename_ids_in(session, permission_ids[index], old_name, new_name)

    def _wipe_name_keyed_permissions(self, repos, name: str) -> None:
        """Delete the user and group permissions stored under ``name`` in one transaction.

        Parameters:
            repos: The resource type's user and group permission repositories.
            name: The resource name.
        """
        with self.ManagedSessionMaker(read_only=False) as session:
            for repo in repos:
                repo._wipe_in(session, name)

    def _grant_creator_of_new_resource(self, user_repo, group_repo, name: str, username: str):
        """Give the creator of a just-created resource MANAGE as its only permission, atomically.

        The resource is new, so any row already stored under its name belongs to an earlier
        resource of that name (or was granted on the name before the resource existed) and is
        removed in the same transaction as the creator's grant is written.

        Parameters:
            user_repo: The resource type's user permission repository.
            group_repo: The resource type's group permission repository.
            name: The new resource's name.
            username: The creator.

        Returns:
            The creator's permission entity.
        """
        from mlflow_oidc_auth.logger import get_logger
        from mlflow_oidc_auth.permissions import MANAGE

        with self.ManagedSessionMaker(read_only=False) as session:
            cleared = user_repo._wipe_in(session, name) + group_repo._wipe_in(session, name)
            if cleared:
                get_logger().info("Cleared %d permission rows stored under the name of a newly created resource", cleared)
            return user_repo._grant_in(session, name, username, MANAGE.name)

    def move_registered_model_permissions(self, old_name: str, new_name: str) -> None:
        """Move all user and group grants of a renamed registered model or prompt, atomically.

        MLflow only renames onto a free name, so grants already stored under ``new_name`` were
        written before anything held it (or are left over from an earlier holder). They are removed
        first, in the same transaction, so they never apply to the renamed model or prompt (#479).

        Parameters:
            old_name: The name before the rename.
            new_name: The name after the rename.
        """
        self._move_name_keyed_permissions((self.registered_model_repo, self.registered_model_group_repo), old_name, new_name)

    def grant_creator_prompt_permission(self, prompt_name: str, username: str):
        """Make ``username`` the only permission holder of a just-created prompt (#479).

        Exact-name grants are shared by prompts and registered models, and a name that does not
        exist yet is judged as a registered model. A grant written on the name before the prompt
        existed would otherwise apply to it under model rules; it is removed with the creator's
        grant written. Registered models keep grants made before they exist.

        Parameters:
            prompt_name: The prompt name.
            username: The creator.

        Returns:
            The creator's permission entity.
        """
        return self._grant_creator_of_new_resource(self.registered_model_repo, self.registered_model_group_repo, prompt_name, username)

    def grant_creator_gateway_endpoint_permission(self, gateway_name: str, username: str):
        """Make ``username`` the only permission holder of a just-created gateway endpoint.

        Parameters:
            gateway_name: The endpoint name.
            username: The creator.
        """
        return self._grant_creator_of_new_resource(self.gateway_endpoint_repo, self.gateway_endpoint_group_repo, gateway_name, username)

    def gateway_endpoint_permission_ids(self, gateway_name: str) -> list[list[int]]:
        """Ids of the user and group permission rows of a gateway endpoint, for a later rename.

        Parameters:
            gateway_name: The endpoint name.
        """
        return self._name_keyed_permission_ids((self.gateway_endpoint_repo, self.gateway_endpoint_group_repo), gateway_name)

    def rename_gateway_endpoint_permissions(self, old_name: str, new_name: str, permission_ids=None) -> None:
        """Move all user and group permissions of a renamed gateway endpoint to its new name.

        Parameters:
            old_name: The endpoint name before the rename.
            new_name: The endpoint name after the rename.
            permission_ids: Optional row ids from ``gateway_endpoint_permission_ids``; only those rows move.
        """
        self._move_name_keyed_permissions((self.gateway_endpoint_repo, self.gateway_endpoint_group_repo), old_name, new_name, permission_ids)

    def wipe_gateway_endpoint_permissions(self, gateway_name: str) -> None:
        """Delete all user and group permissions for a gateway endpoint, in one transaction."""
        self._wipe_name_keyed_permissions((self.gateway_endpoint_repo, self.gateway_endpoint_group_repo), gateway_name)

    # gateway_endpoint_group_repo
    def create_group_gateway_endpoint_permission(self, group_name: str, gateway_name: str, permission: str):
        return self.gateway_endpoint_group_repo.grant_group_permission(group_name, gateway_name, permission)

    def list_group_gateway_endpoint_permissions(self, group_name: str):
        return self.gateway_endpoint_group_repo.list_permissions_for_group(group_name)

    def list_group_gateway_endpoint_regex_permissions_for_groups_ids(self, group_ids: List[int]) -> List[GatewayEndpointGroupRegexPermission]:
        return self.gateway_endpoint_group_regex_repo.list_permissions_for_groups_ids(group_ids)

    def get_user_groups_gateway_endpoint_permission(self, gateway_name: str, group_name: str):
        return self.gateway_endpoint_group_repo.get_group_permission_for_user(gateway_name, group_name)

    def get_user_gateway_endpoint_group_permission(self, gateway_name: str, username: str):
        """The most permissive grant any of ``username``'s groups holds on the resource.

        For permission resolution. ``get_user_groups_gateway_endpoint_permission`` takes a group
        name and serves the group permission API.
        """
        return self.gateway_endpoint_group_repo.get_group_permission_for_user_resource(gateway_name, username)

    def update_group_gateway_endpoint_permission(self, group_name: str, gateway_name: str, permission: str):
        return self.gateway_endpoint_group_repo.update_group_permission(group_name, gateway_name, permission)

    def delete_group_gateway_endpoint_permission(self, group_name: str, gateway_name: str):
        return self.gateway_endpoint_group_repo.revoke_group_permission(group_name, gateway_name)

    # gateway_endpoint_regex_repo
    def create_gateway_endpoint_regex_permission(self, regex: str, priority: int, permission: str, username: str):
        return self.gateway_endpoint_regex_repo.grant(regex, priority, permission, username)

    def get_gateway_endpoint_regex_permission(self, id: int, username: str):
        return self.gateway_endpoint_regex_repo.get(id, username)

    def list_gateway_endpoint_regex_permissions(self, username: str):
        return self.gateway_endpoint_regex_repo.list_regex_for_user(username)

    def update_gateway_endpoint_regex_permission(self, id: int, regex: str, priority: int, permission: str, username: str):
        return self.gateway_endpoint_regex_repo.update(id, regex, priority, permission, username)

    def delete_gateway_endpoint_regex_permission(self, id: int, username: str):
        return self.gateway_endpoint_regex_repo.revoke(id, username)

    # gateway_endpoint_group_regex_repo
    def create_group_gateway_endpoint_regex_permission(self, group_name: str, regex: str, priority: int, permission: str):
        return self.gateway_endpoint_group_regex_repo.grant(group_name, regex, priority, permission)

    def get_group_gateway_endpoint_regex_permission(self, id: int, group_name: str):
        return self.gateway_endpoint_group_regex_repo.get(id, group_name)

    def list_group_gateway_endpoint_regex_permissions(self, group_name: str):
        return self.gateway_endpoint_group_regex_repo.list_permissions_for_group(group_name)

    def update_group_gateway_endpoint_regex_permission(self, id: int, group_name: str, regex: str, priority: int, permission: str):
        return self.gateway_endpoint_group_regex_repo.update(id, group_name, regex, priority, permission)

    def delete_group_gateway_endpoint_regex_permission(self, id: int, group_name: str):
        return self.gateway_endpoint_group_regex_repo.revoke(id, group_name)

    # mcp_server_repo — grants on MLflow's MCP server registry, in the request's grant workspace
    def mcp_server_has_manager(self, name: str) -> bool:
        """Whether a user or a group holds ``MANAGE`` on MCP server ``name`` in the request's workspace."""
        from mlflow_oidc_auth.db.models import SqlMCPServerGroupPermission, SqlMCPServerPermission
        from mlflow_oidc_auth.permissions import MANAGE
        from mlflow_oidc_auth.utils.grant_workspace import grant_workspace_condition

        with self.ManagedSessionMaker() as session:
            return any(
                session.query(model.id).filter(model.name == name, model.permission == MANAGE.name, grant_workspace_condition(model.workspace)).first()
                is not None
                for model in (SqlMCPServerPermission, SqlMCPServerGroupPermission)
            )

    def create_mcp_server_permission(self, name: str, username: str, permission: str):
        return self.mcp_server_repo.grant_permission(name, username, permission)

    def get_mcp_server_permission(self, name: str, username: str):
        return self.mcp_server_repo.get_permission(name, username)

    def list_mcp_server_permissions(self, username: str):
        return self.mcp_server_repo.list_permissions_for_user(username)

    def list_mcp_server_users(self, name: str):
        """``(username, permission, is_service_account)`` for every user grant on ``name``."""
        return self.mcp_server_repo.list_users_for_resource(name)

    def update_mcp_server_permission(self, name: str, username: str, permission: str):
        return self.mcp_server_repo.update_permission(name, username, permission)

    def delete_mcp_server_permission(self, name: str, username: str) -> None:
        return self.mcp_server_repo.revoke_permission(name, username)

    def wipe_mcp_server_permissions(self, name: str) -> None:
        """Delete every user and group grant on ``name`` in the request's grant workspace."""
        self.mcp_server_repo.wipe(name)
        self.mcp_server_group_repo.wipe(name)

    # mcp_server_group_repo
    def create_group_mcp_server_permission(self, group_name: str, name: str, permission: str):
        return self.mcp_server_group_repo.grant_group_permission(group_name, name, permission)

    def get_group_mcp_server_permission(self, group_name: str, name: str):
        return self.mcp_server_group_repo.get_group_permission_for_group(name, group_name)

    def list_group_mcp_server_permissions(self, group_name: str):
        return self.mcp_server_group_repo.list_permissions_for_group(group_name)

    def list_mcp_server_groups(self, name: str):
        """``(group_name, permission)`` for every group grant on ``name``."""
        return self.mcp_server_group_repo.list_groups_for_resource(name)

    def get_user_mcp_server_group_permission(self, name: str, username: str):
        """The most permissive grant any of ``username``'s groups holds on ``name`` (resolution)."""
        return self.mcp_server_group_repo.get_group_permission_for_user_resource(name, username)

    def update_group_mcp_server_permission(self, group_name: str, name: str, permission: str):
        return self.mcp_server_group_repo.update_group_permission(group_name, name, permission)

    def delete_group_mcp_server_permission(self, group_name: str, name: str):
        return self.mcp_server_group_repo.revoke_group_permission(group_name, name)

    # skill_repo — grants on MLflow's skill registry, in the request's grant workspace. ``name`` is
    # the skill key (utils/skill_key.py).
    def create_skill_permission(self, name: str, username: str, permission: str):
        return self.skill_repo.grant_permission(name, username, permission)

    def get_skill_permission(self, name: str, username: str):
        return self.skill_repo.get_permission(name, username)

    def list_skill_permissions(self, username: str):
        return self.skill_repo.list_permissions_for_user(username)

    def list_skill_users(self, name: str):
        """``(username, permission, is_service_account)`` for every user grant on ``name``."""
        return self.skill_repo.list_users_for_resource(name)

    def update_skill_permission(self, name: str, username: str, permission: str):
        return self.skill_repo.update_permission(name, username, permission)

    def delete_skill_permission(self, name: str, username: str) -> None:
        return self.skill_repo.revoke_permission(name, username)

    def wipe_skill_permissions(self, name: str) -> None:
        """Delete every user and group grant on ``name`` in the request's grant workspace, in one transaction."""
        self._wipe_name_keyed_permissions((self.skill_repo, self.skill_group_repo), name)

    def wipe_skill_permissions_except(self, name: str, username: str) -> None:
        """Delete every grant on ``name`` in the request's grant workspace but ``username``'s own, in one transaction.

        The kept row is never deleted, so a failure cannot leave ``username`` without it, and it keeps
        whatever permission it holds when the transaction runs.

        Parameters:
            name: The skill key.
            username: The user whose own grant on ``name`` stays.
        """
        from mlflow.exceptions import MlflowException

        from mlflow_oidc_auth.repository.utils import get_user

        model = self.skill_repo.model_class
        with self.ManagedSessionMaker(read_only=False) as session:
            try:
                kept_user_id = get_user(session, username).id
            except MlflowException:
                kept_user_id = None
            query = session.query(model).filter(self.skill_repo._resource_is(name))
            if kept_user_id is not None:
                query = query.filter(model.user_id != kept_user_id)
            for perm in query.all():
                session.delete(perm)
            session.flush()
            self.skill_group_repo._wipe_in(session, name)

    def reset_skill_permissions(self, names: List[str], username: Optional[str] = None) -> None:
        """Replace every grant on each of ``names`` with ``username``'s MANAGE (none without one), in one transaction.

        For skills just created: any grant already stored under their keys predates them. One
        transaction for the whole batch, so a bulk registration costs a fixed number of commits and
        no key is left wiped but ungranted.

        Parameters:
            names: The skill keys.
            username: The creator to grant MANAGE, or None to only delete (an admin, granted nothing).

        Raises:
            MlflowException: The write failed; nothing was changed.
        """
        from mlflow_oidc_auth.permissions import MANAGE

        with self.ManagedSessionMaker(read_only=False) as session:
            for name in dict.fromkeys(names):
                self.skill_repo._wipe_in(session, name)
                self.skill_group_repo._wipe_in(session, name)
                if username is not None:
                    self.skill_repo._grant_in(session, name, username, MANAGE.name)

    # skill_group_repo
    def create_group_skill_permission(self, group_name: str, name: str, permission: str):
        return self.skill_group_repo.grant_group_permission(group_name, name, permission)

    def get_group_skill_permission(self, group_name: str, name: str):
        return self.skill_group_repo.get_group_permission_for_group(name, group_name)

    def list_group_skill_permissions(self, group_name: str):
        return self.skill_group_repo.list_permissions_for_group(group_name)

    def list_skill_groups(self, name: str):
        """``(group_name, permission)`` for every group grant on ``name``."""
        return self.skill_group_repo.list_groups_for_resource(name)

    def get_user_skill_group_permission(self, name: str, username: str):
        """The most permissive grant any of ``username``'s groups holds on ``name`` (resolution)."""
        return self.skill_group_repo.get_group_permission_for_user_resource(name, username)

    def update_group_skill_permission(self, group_name: str, name: str, permission: str):
        return self.skill_group_repo.update_group_permission(group_name, name, permission)

    def delete_group_skill_permission(self, group_name: str, name: str):
        return self.skill_group_repo.revoke_group_permission(group_name, name)

    # gateway_model_definition_repo
    def create_gateway_model_definition_permission(self, gateway_name: str, username: str, permission: str):
        return self.gateway_model_definition_repo.grant_permission(gateway_name, username, permission)

    def get_gateway_model_definition_permission(self, gateway_name: str, username: str):
        return self.gateway_model_definition_repo.get_permission(gateway_name, username)

    def list_gateway_model_definition_permissions(self, username: str):
        return self.gateway_model_definition_repo.list_permissions_for_user(username)

    def update_gateway_model_definition_permission(self, gateway_name: str, username: str, permission: str):
        return self.gateway_model_definition_repo.update_permission(gateway_name, username, permission)

    def delete_gateway_model_definition_permission(self, gateway_name: str, username: str) -> None:
        return self.gateway_model_definition_repo.revoke_permission(gateway_name, username)

    def grant_creator_gateway_model_definition_permission(self, gateway_name: str, username: str):
        """Make ``username`` the only permission holder of a just-created gateway model definition.

        Parameters:
            gateway_name: The model definition name.
            username: The creator.
        """
        return self._grant_creator_of_new_resource(self.gateway_model_definition_repo, self.gateway_model_definition_group_repo, gateway_name, username)

    def gateway_model_definition_permission_ids(self, gateway_name: str) -> list[list[int]]:
        """Ids of the user and group permission rows of a gateway model definition, for a later rename.

        Parameters:
            gateway_name: The model definition name.
        """
        return self._name_keyed_permission_ids((self.gateway_model_definition_repo, self.gateway_model_definition_group_repo), gateway_name)

    def rename_gateway_model_definition_permissions(self, old_name: str, new_name: str, permission_ids=None) -> None:
        """Move all user and group permissions of a renamed gateway model definition to its new name.

        Parameters:
            old_name: The model definition name before the rename.
            new_name: The model definition name after the rename.
            permission_ids: Optional row ids from ``gateway_model_definition_permission_ids``; only those rows move.
        """
        self._move_name_keyed_permissions((self.gateway_model_definition_repo, self.gateway_model_definition_group_repo), old_name, new_name, permission_ids)

    def wipe_gateway_model_definition_permissions(self, gateway_name: str) -> None:
        """Delete all user and group permissions for a gateway model definition, in one transaction."""
        self._wipe_name_keyed_permissions((self.gateway_model_definition_repo, self.gateway_model_definition_group_repo), gateway_name)

    # gateway_model_definition_group_repo
    def create_group_gateway_model_definition_permission(self, group_name: str, gateway_name: str, permission: str):
        return self.gateway_model_definition_group_repo.grant_group_permission(group_name, gateway_name, permission)

    def list_group_gateway_model_definition_permissions(self, group_name: str):
        return self.gateway_model_definition_group_repo.list_permissions_for_group(group_name)

    def get_user_groups_gateway_model_definition_permission(self, gateway_name: str, group_name: str):
        return self.gateway_model_definition_group_repo.get_group_permission_for_user(gateway_name, group_name)

    def get_user_gateway_model_definition_group_permission(self, gateway_name: str, username: str):
        """The most permissive grant any of ``username``'s groups holds on the resource.

        For permission resolution. ``get_user_groups_gateway_model_definition_permission`` takes a group
        name and serves the group permission API.
        """
        return self.gateway_model_definition_group_repo.get_group_permission_for_user_resource(gateway_name, username)

    def update_group_gateway_model_definition_permission(self, group_name: str, gateway_name: str, permission: str):
        return self.gateway_model_definition_group_repo.update_group_permission(group_name, gateway_name, permission)

    def delete_group_gateway_model_definition_permission(self, group_name: str, gateway_name: str):
        return self.gateway_model_definition_group_repo.revoke_group_permission(group_name, gateway_name)

    # gateway_model_definition_regex_repo
    def create_gateway_model_definition_regex_permission(self, regex: str, priority: int, permission: str, username: str):
        return self.gateway_model_definition_regex_repo.grant(regex, priority, permission, username)

    def get_gateway_model_definition_regex_permission(self, id: int, username: str):
        return self.gateway_model_definition_regex_repo.get(id, username)

    def list_gateway_model_definition_regex_permissions(self, username: str):
        return self.gateway_model_definition_regex_repo.list_regex_for_user(username)

    def update_gateway_model_definition_regex_permission(self, id: int, regex: str, priority: int, permission: str, username: str):
        return self.gateway_model_definition_regex_repo.update(id, regex, priority, permission, username)

    def delete_gateway_model_definition_regex_permission(self, id: int, username: str):
        return self.gateway_model_definition_regex_repo.revoke(id, username)

    # gateway_model_definition_group_regex_repo
    def create_group_gateway_model_definition_regex_permission(self, group_name: str, regex: str, priority: int, permission: str):
        return self.gateway_model_definition_group_regex_repo.grant(group_name, regex, priority, permission)

    def get_group_gateway_model_definition_regex_permission(self, id: int, group_name: str):
        return self.gateway_model_definition_group_regex_repo.get(id, group_name)

    def list_group_gateway_model_definition_regex_permissions(self, group_name: str):
        return self.gateway_model_definition_group_regex_repo.list_permissions_for_group(group_name)

    def list_group_gateway_model_definition_regex_permissions_for_groups_ids(self, group_ids: List[int]) -> List[GatewayModelDefinitionGroupRegexPermission]:
        return self.gateway_model_definition_group_regex_repo.list_permissions_for_groups_ids(group_ids)

    def update_group_gateway_model_definition_regex_permission(self, id: int, group_name: str, regex: str, priority: int, permission: str):
        return self.gateway_model_definition_group_regex_repo.update(id, group_name, regex, priority, permission)

    def delete_group_gateway_model_definition_regex_permission(self, id: int, group_name: str):
        return self.gateway_model_definition_group_regex_repo.revoke(id, group_name)

    # Workspace permission CRUD (user-scoped)
    def get_workspace_permission(self, workspace: str, username: str) -> WorkspacePermission:
        """Get a user's workspace permission by username."""
        from mlflow_oidc_auth.repository.utils import get_user

        with self.ManagedSessionMaker() as session:
            user = get_user(session, username)
            return self.workspace_permission_repo.get(workspace, user.id)

    def create_workspace_permission(self, workspace: str, username: str, permission: str) -> WorkspacePermission:
        """Create a workspace permission for a user by username."""
        from mlflow_oidc_auth.repository.utils import get_user

        with self.ManagedSessionMaker() as session:
            user = get_user(session, username)
            return self.workspace_permission_repo.create(workspace, user.id, permission)

    def update_workspace_permission(self, workspace: str, username: str, permission: str) -> WorkspacePermission:
        """Update a user's workspace permission by username."""
        from mlflow_oidc_auth.repository.utils import get_user

        with self.ManagedSessionMaker() as session:
            user = get_user(session, username)
            return self.workspace_permission_repo.update(workspace, user.id, permission)

    def delete_workspace_permission(self, workspace: str, username: str) -> None:
        """Delete a user's workspace permission by username."""
        from mlflow_oidc_auth.repository.utils import get_user

        with self.ManagedSessionMaker() as session:
            user = get_user(session, username)
            self.workspace_permission_repo.delete(workspace, user.id)

    def list_workspace_permissions(self, workspace: str) -> list[WorkspacePermission]:
        """List all user permissions in a workspace."""
        return self.workspace_permission_repo.list_for_workspace(workspace)

    # Workspace permission (group-scoped, via user lookup)
    def get_user_groups_workspace_permission(self, workspace: str, username: str) -> WorkspaceGroupPermission:
        """Get highest workspace group permission for a user (across all their groups)."""
        from mlflow_oidc_auth.repository.utils import get_user

        with self.ManagedSessionMaker() as session:
            user = get_user(session, username)
            return self.workspace_group_permission_repo.get_highest_for_user(workspace, user.id)

    # Workspace group permission CRUD (group-scoped)
    def get_workspace_group_permission(self, workspace: str, group_name: str) -> WorkspaceGroupPermission:
        """Get a group's workspace permission by group name."""
        from mlflow_oidc_auth.repository.utils import get_group

        with self.ManagedSessionMaker() as session:
            group = get_group(session, group_name)
            return self.workspace_group_permission_repo.get(workspace, group.id)

    def create_workspace_group_permission(self, workspace: str, group_name: str, permission: str) -> WorkspaceGroupPermission:
        """Create a workspace permission for a group by group name."""
        from mlflow_oidc_auth.repository.utils import get_group

        with self.ManagedSessionMaker() as session:
            group = get_group(session, group_name)
            return self.workspace_group_permission_repo.create(workspace, group.id, permission)

    def update_workspace_group_permission(self, workspace: str, group_name: str, permission: str) -> WorkspaceGroupPermission:
        """Update a group's workspace permission by group name."""
        from mlflow_oidc_auth.repository.utils import get_group

        with self.ManagedSessionMaker() as session:
            group = get_group(session, group_name)
            return self.workspace_group_permission_repo.update(workspace, group.id, permission)

    def delete_workspace_group_permission(self, workspace: str, group_name: str) -> None:
        """Delete a group's workspace permission by group name."""
        from mlflow_oidc_auth.repository.utils import get_group

        with self.ManagedSessionMaker() as session:
            group = get_group(session, group_name)
            self.workspace_group_permission_repo.delete(workspace, group.id)

    def list_workspace_group_permissions(self, workspace: str) -> list[WorkspaceGroupPermission]:
        """List all group permissions in a workspace."""
        return self.workspace_group_permission_repo.list_for_workspace(workspace)

    def list_workspaces_granted_to_user(self, username: str) -> list[str]:
        """List the workspaces where a user holds a permission directly or through a group.

        Parameters:
            username: The user.

        Returns:
            The distinct workspace names, sorted.

        Raises:
            MlflowException: If the user does not exist.
        """
        from mlflow_oidc_auth.repository.utils import get_user

        with self.ManagedSessionMaker() as session:
            user_id = get_user(session, username).id
        workspaces = {p.workspace for p in self.workspace_permission_repo.list_for_user(user_id)}
        for group_id in self.get_groups_ids_for_user(username):
            workspaces.update(p.workspace for p in self.workspace_group_permission_repo.list_for_group(group_id))
        return sorted(workspaces)

    def wipe_workspace_permissions(self, workspace: str, deleted_roles: Optional[List[Role]] = None) -> int:
        """Delete every permission recorded for a workspace.

        Used for cascade-delete when a workspace is removed: the user and group workspace grants,
        the grants on the workspace's registered models, prompts, gateway resources, MCP servers and skills, and the
        roles defined in it — which would otherwise come back to life on a same-named resource in a workspace later created
        under the same name.

        Parameters:
            workspace: The workspace name.
            deleted_roles: When given, receives the deleted roles once the deletion is committed, for the audit log.

        Returns:
            Total number of permission rows deleted.
        """
        # One transaction: a failure part way must not leave grants behind that a workspace later
        # created under the same name would bring back to life.
        from mlflow_oidc_auth.permission_kinds import table_owning_kinds
        from mlflow_oidc_auth.utils.grant_workspace import workspace_scoped_grant_tables, workspace_scoped_pattern_tables

        # The grants *on* the workspace (its patterns match workspace names and stay), then every
        # grant and pattern recorded in it — all three lists from the grant-kind registry.
        models = [model for kind in table_owning_kinds() if kind.workspace_level for model in (kind.user_model, kind.group_model)]
        models += [model for model, *_ in workspace_scoped_grant_tables()] + list(workspace_scoped_pattern_tables())
        with self.ManagedSessionMaker(read_only=False) as session:
            deleted, roles = self.role_repo.delete_in_workspace(session, workspace)
            deleted += sum(session.query(model).filter(model.workspace == workspace).delete(synchronize_session=False) for model in models)
        if deleted_roles is not None:
            deleted_roles.extend(roles)
        return deleted

    # -- Named roles (issue #553) --

    def create_role(self, *, name: str, description: Optional[str], workspace: str, created_by: Optional[str]) -> Role:
        """Create a role without grants. See :meth:`RoleRepository.create`."""
        return self.role_repo.create(name=name, description=description, workspace=workspace, created_by=created_by)

    def get_role(self, role_id: int) -> Role:
        """One role with its grants and holders; ``RESOURCE_DOES_NOT_EXIST`` for an unknown id."""
        return self.role_repo.get(role_id)

    def list_roles(self, *, username: Optional[str] = None, group_name: Optional[str] = None) -> List[Role]:
        """Every role, or those given to one user or one group directly."""
        return self.role_repo.list(username=username, group_name=group_name)

    def update_role(self, role_id: int, fields: dict) -> Role:
        """Change a role's name or description, neither of which grants anything."""
        return self.role_repo.update(role_id, fields)

    def delete_role(self, role_id: int) -> Role:
        """Delete a role, its grants and its assignments; returns what it was."""
        return self.role_repo.delete(role_id)

    def create_role_grant(self, role_id: int, **fields) -> RoleGrant:
        """Add a pattern grant to a role. See :meth:`RoleRepository.add_grant`."""
        return self.role_repo.add_grant(role_id, **fields)

    def update_role_grant(self, role_id: int, grant_id: int, fields: dict) -> Tuple[RoleGrant, RoleGrant]:
        """Change a role's grant; returns it as it was and as it is."""
        return self.role_repo.update_grant(role_id, grant_id, fields)

    def delete_role_grant(self, role_id: int, grant_id: int) -> RoleGrant:
        """Remove a grant from a role; returns what it was."""
        return self.role_repo.delete_grant(role_id, grant_id)

    def assign_role(self, role_id: int, *, username: Optional[str] = None, group_name: Optional[str] = None) -> None:
        """Give a role to one user or one group."""
        self.role_repo.assign(role_id, username=username, group_name=group_name)

    def unassign_role(self, role_id: int, *, username: Optional[str] = None, group_name: Optional[str] = None) -> None:
        """Take a role from one user or one group."""
        self.role_repo.unassign(role_id, username=username, group_name=group_name)

    def list_role_patterns(self, resource_type: str, *, username: Optional[str] = None, group_ids: Sequence[int] = ()) -> List[RolePattern]:
        """The role grants on one type held by a user directly and by groups: one statement."""
        return self.role_repo.list_patterns(resource_type, username=username, group_ids=group_ids)

    # -- Workspace group rules (issue #418) --
    # The engine in mlflow_oidc_auth/workspace_rules.py decides; these store and apply. Grants a
    # rule writes go through reconcile / update / delete below, which invalidate both caches for
    # the groups whose grants changed.

    def create_workspace_group_rule(self, **fields) -> WorkspaceGroupRule:
        """Create a rule. See :meth:`WorkspaceGroupRuleRepository.create`."""
        return self.workspace_group_rule_repo.create(**fields)

    def get_workspace_group_rule(self, rule_id: int) -> WorkspaceGroupRule:
        """One rule; ``RESOURCE_DOES_NOT_EXIST`` for an unknown id."""
        return self.workspace_group_rule_repo.get(rule_id)

    def list_workspace_group_rules(self, *, enabled_only: bool = False) -> List[WorkspaceGroupRule]:
        """Every rule, lowest id (highest precedence) first."""
        return self.workspace_group_rule_repo.list(enabled_only=enabled_only)

    def update_workspace_group_rule(self, rule_id: int, fields: dict, *, clear_grants: bool = False) -> Tuple[WorkspaceGroupRule, List[RuleGrantChange]]:
        """Change a rule, optionally deleting its grants in the same transaction."""
        rule, removed = self.workspace_group_rule_repo.update(rule_id, fields, clear_grants=clear_grants)
        _invalidate_rule_changes(removed)
        return rule, removed

    def clear_workspace_group_rule_grants(self, rule_id: int) -> List[RuleGrantChange]:
        """Delete every grant a rule holds; the rule stays. Returns the grants removed."""
        removed = self.workspace_group_rule_repo.clear_grants(rule_id)
        _invalidate_rule_changes(removed)
        return removed

    def delete_workspace_group_rule(self, rule_id: int) -> List[RuleGrantChange]:
        """Delete a rule and its grants in one transaction; returns the grants removed."""
        removed = self.workspace_group_rule_repo.delete(rule_id)
        _invalidate_rule_changes(removed)
        return removed

    def list_rule_eligible_group_names(self, names=None) -> List[str]:
        """Group names a workspace group rule may match. See :meth:`WorkspaceGroupRuleRepository.eligible_group_names`."""
        return self.workspace_group_rule_repo.eligible_group_names(names)

    def reconcile_workspace_group_rule(self, rule_id: int, desired: dict, **kwargs) -> List[RuleGrantChange]:
        """Make a rule's grants match ``desired``. See :meth:`WorkspaceGroupRuleRepository.reconcile`."""
        changes = self.workspace_group_rule_repo.reconcile(rule_id, desired, **kwargs)
        _invalidate_rule_changes(changes)
        return changes

    # -- Workspace regex permissions (user-scoped) --

    def create_workspace_regex_permission(self, regex: str, priority: int, permission: str, username: str) -> WorkspaceRegexPermission:
        """Create a user regex workspace permission."""
        return self.workspace_regex_permission_repo.grant(regex, priority, permission, username)

    def get_workspace_regex_permission(self, username: str, id: int) -> WorkspaceRegexPermission:
        """Get a user regex workspace permission."""
        return self.workspace_regex_permission_repo.get(username, id)

    def list_workspace_regex_permissions(self, username: str) -> list[WorkspaceRegexPermission]:
        """List all regex workspace permissions for a user, ordered by priority."""
        return self.workspace_regex_permission_repo.list_regex_for_user(username)

    def list_all_workspace_regex_permissions(self) -> list[WorkspaceRegexPermission]:
        """List all regex workspace permissions (admin view)."""
        return self.workspace_regex_permission_repo.list()

    def update_workspace_regex_permission(self, regex: str, priority: int, permission: str, username: str, id: int) -> WorkspaceRegexPermission:
        """Update a user regex workspace permission."""
        return self.workspace_regex_permission_repo.update(regex, priority, permission, username, id)

    def delete_workspace_regex_permission(self, username: str, id: int) -> None:
        """Delete a user regex workspace permission."""
        self.workspace_regex_permission_repo.revoke(username, id)

    # -- Workspace group regex permissions (group-scoped) --

    def create_workspace_group_regex_permission(self, group_name: str, regex: str, priority: int, permission: str) -> WorkspaceGroupRegexPermission:
        """Create a group regex workspace permission."""
        return self.workspace_group_regex_permission_repo.grant(group_name, regex, priority, permission)

    def get_workspace_group_regex_permission(self, group_name: str, id: int) -> WorkspaceGroupRegexPermission:
        """Get a group regex workspace permission."""
        return self.workspace_group_regex_permission_repo.get(group_name, id)

    def list_workspace_group_regex_permissions(self, group_name: str) -> list[WorkspaceGroupRegexPermission]:
        """List all regex workspace permissions for a group."""
        return self.workspace_group_regex_permission_repo.list_permissions_for_group(group_name)

    def list_workspace_group_regex_permissions_for_groups_ids(self, group_ids: list[int]) -> list[WorkspaceGroupRegexPermission]:
        """List all regex workspace permissions for a list of group IDs."""
        return self.workspace_group_regex_permission_repo.list_permissions_for_groups_ids(group_ids)

    def list_all_workspace_group_regex_permissions(
        self,
    ) -> list[WorkspaceGroupRegexPermission]:
        """List all group regex workspace permissions (admin view)."""
        with self.ManagedSessionMaker() as session:
            from mlflow_oidc_auth.db.models import SqlGroup
            from mlflow_oidc_auth.db.models.workspace import (
                SqlWorkspaceGroupRegexPermission,
            )

            from mlflow_oidc_auth.permissions import regex_grant_order

            # One joined statement: the grant row only holds the group's internal id, and the admin
            # listing must report the group's name.
            # An outer join, so a grant whose group row is missing still lists (named by its id).
            rows = (
                session.query(SqlWorkspaceGroupRegexPermission, SqlGroup.group_name)
                .outerjoin(SqlGroup, SqlGroup.id == SqlWorkspaceGroupRegexPermission.group_id)
                .order_by(*regex_grant_order(SqlWorkspaceGroupRegexPermission))
                .all()
            )
            entities = []
            for row, group_name in rows:
                entity = row.to_mlflow_entity()
                entity.group_name = group_name if group_name is not None else str(row.group_id)
                entities.append(entity)
            return entities

    def update_workspace_group_regex_permission(self, id: int, group_name: str, regex: str, priority: int, permission: str) -> WorkspaceGroupRegexPermission:
        """Update a group regex workspace permission."""
        return self.workspace_group_regex_permission_repo.update(id, group_name, regex, priority, permission)

    def delete_workspace_group_regex_permission(self, group_name: str, id: int) -> None:
        """Delete a group regex workspace permission."""
        self.workspace_group_regex_permission_repo.revoke(group_name, id)

    # ------------------------------------------------------------------------------------------
    # SCIM (#321, #322, #324) and user/group detail listings for the admin UI (#320)
    # ------------------------------------------------------------------------------------------

    def _scim_token_repo(self):
        """The SCIM token repository, created on first use so ``init_db`` stays untouched."""
        repo = getattr(self, "_scim_token_repository", None)
        if repo is None:
            from mlflow_oidc_auth.repository.scim_token import ScimTokenRepository

            repo = ScimTokenRepository(self.ManagedSessionMaker)
            self._scim_token_repository = repo
        return repo

    def create_scim_token(self, name: str, created_by: Optional[str], expires_at: Optional[datetime] = None):
        """Issue a SCIM token. Returns ``(record, plaintext)``; the plaintext is not stored."""
        return self._scim_token_repo().create(name, created_by, expires_at)

    def list_scim_tokens(self):
        """Every SCIM token, revoked ones included. Records carry no hash."""
        return self._scim_token_repo().list()

    def revoke_scim_token(self, token_id: int):
        """Revoke a SCIM token immediately."""
        return self._scim_token_repo().revoke(token_id)

    def rotate_scim_token(self, token_id: int, overlap_seconds: int):
        """Issue a replacement and let the old token expire after ``overlap_seconds``."""
        return self._scim_token_repo().rotate(token_id, overlap_seconds)

    def authenticate_scim_token(self, plaintext: str):
        """Return the live SCIM token record for ``plaintext``, or None."""
        return self._scim_token_repo().authenticate(plaintext)

    def _scim_activity_repo(self):
        """The SCIM activity repository (#325), created on first use like the token repository."""
        repo = getattr(self, "_scim_activity_repository", None)
        if repo is None:
            from mlflow_oidc_auth.repository.scim_activity import ScimActivityRepository

            repo = ScimActivityRepository(self.ManagedSessionMaker)
            self._scim_activity_repository = repo
        return repo

    def record_scim_activity(self, **fields) -> None:
        """Record one ``/scim/v2`` request. See ``ScimActivityRepository.record``."""
        self._scim_activity_repo().record(**fields)

    def list_scim_activity(self, limit: int = 50, before: Optional[int] = None, outcome: Optional[str] = None, token_id: Optional[int] = None):
        """Recorded SCIM requests, newest first."""
        return self._scim_activity_repo().list(limit=limit, before=before, outcome=outcome, token_id=token_id)

    def scim_provisioning_status(self, healthy_window_seconds: int):
        """Provisioning health, overall and per token."""
        return self._scim_activity_repo().status(healthy_window_seconds)

    def delete_scim_activity_before(self, cutoff: datetime) -> int:
        """Sweep SCIM activity recorded before ``cutoff``. Returns the count."""
        return self._scim_activity_repo().delete_older_than(cutoff)

    def _issue_detection_schedule_repo(self):
        """Recorded issue-detection schedule writers, created on first use like the SCIM repositories."""
        repo = getattr(self, "_issue_detection_schedule_repository", None)
        if repo is None:
            from mlflow_oidc_auth.repository.issue_detection_schedule import IssueDetectionScheduleRepository

            repo = IssueDetectionScheduleRepository(self.ManagedSessionMaker)
            self._issue_detection_schedule_repository = repo
        return repo

    def record_detection_schedule_author(self, experiment_id: str, workspace: Optional[str], author: str, model_fingerprint: str) -> None:
        """Credit an experiment's stored detection schedule to its writer."""
        self._issue_detection_schedule_repo().record_author(experiment_id, workspace, author, model_fingerprint)

    def mark_detection_schedule_guard_paused(self, experiment_id: str, workspace: Optional[str], reason: str) -> None:
        """Record that the schedule guard paused an experiment's detection schedule, and why."""
        self._issue_detection_schedule_repo().mark_guard_paused(experiment_id, workspace, reason)

    def get_detection_schedule_author(self, experiment_id: str):
        """The recorded writer of an experiment's detection schedule, or None."""
        return self._issue_detection_schedule_repo().get(experiment_id)

    def list_detection_schedule_authors(self):
        """Every recorded detection schedule writer."""
        return self._issue_detection_schedule_repo().list()

    def delete_detection_schedule_author(self, experiment_id: str) -> None:
        """Forget an experiment's recorded schedule writer (its schedule tag was deleted)."""
        self._issue_detection_schedule_repo().delete(experiment_id)

    @staticmethod
    def _user_detail(row) -> dict:
        return {
            "username": row.username,
            "display_name": row.display_name,
            "is_admin": bool(row.is_admin),
            "is_service_account": bool(row.is_service_account),
            "active": bool(row.active),
            "managed_by": row.managed_by,
            "service_account_source": row.service_account_source,
            "can_create_workspaces": bool(row.can_create_workspaces),
            "external_id": row.external_id,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def list_user_details(
        self,
        is_service_account: Optional[bool] = None,
        username: Optional[str] = None,
        external_id: Optional[str] = None,
        offset: int = 0,
        limit: Optional[int] = None,
    ) -> tuple:
        """List users as plain dicts, without loading any permission relationship.

        Column-only query: one statement for the page, one for the total.

        Parameters:
            is_service_account: Filter on the flag; None returns both kinds.
            username: Exact (case-folded) username filter.
            external_id: Exact external id filter.
            offset: Rows to skip.
            limit: Maximum rows to return; None for all.

        Returns:
            ``(total, rows)`` where each row has ``username``, ``display_name``, ``is_admin``,
            ``is_service_account``, ``active``, ``managed_by``, ``service_account_source``,
            ``can_create_workspaces``, ``external_id``, ``created_at`` and ``updated_at``.
        """
        from mlflow_oidc_auth.db.models import SqlUser
        from mlflow_oidc_auth.repository.user import normalize_username

        columns = (
            SqlUser.username,
            SqlUser.display_name,
            SqlUser.is_admin,
            SqlUser.is_service_account,
            SqlUser.active,
            SqlUser.managed_by,
            SqlUser.service_account_source,
            SqlUser.can_create_workspaces,
            SqlUser.external_id,
            SqlUser.created_at,
            SqlUser.updated_at,
        )
        with self.ManagedSessionMaker() as session:
            q = session.query(*columns)
            if is_service_account is not None:
                q = q.filter(SqlUser.is_service_account == is_service_account)
            if username is not None:
                q = q.filter(SqlUser.username == normalize_username(username))
            if external_id is not None:
                q = q.filter(SqlUser.external_id == external_id)
            total = q.count()
            q = q.order_by(SqlUser.id).offset(max(0, offset))
            if limit is not None:
                q = q.limit(max(0, limit))
            return total, [self._user_detail(r) for r in q.all()]

    def get_user_detail(self, username: str) -> Optional[dict]:
        """One user as a plain dict (see :meth:`list_user_details`), or None."""
        _, rows = self.list_user_details(username=username, limit=1)
        return rows[0] if rows else None

    def get_username_by_external_id(self, external_id: str) -> Optional[str]:
        """The username whose ``external_id`` is this value, or None."""
        _, rows = self.list_user_details(external_id=external_id, limit=1)
        return rows[0]["username"] if rows else None

    def create_scim_user(self, username: str, display_name: str, external_id: Optional[str], active: bool = True) -> dict:
        """Create a directory-provisioned user in one transaction.

        The row is born ``managed_by='scim'``, never an administrator and never a service
        account: a directory decides who exists, not who is privileged. It holds no access token —
        the user signs in through their IdP, or is issued a token later through the normal
        self-service path.

        Raises:
            MlflowException: ``RESOURCE_ALREADY_EXISTS`` if the username or external id is taken.
        """
        from mlflow.exceptions import MlflowException
        from mlflow.protos.databricks_pb2 import RESOURCE_ALREADY_EXISTS
        from mlflow.utils.validation import _validate_username
        from sqlalchemy.exc import IntegrityError

        from mlflow_oidc_auth.db.models import SqlUser
        from mlflow_oidc_auth.repository.user import normalize_username

        username = normalize_username(username)
        _validate_username(username)
        with self.ManagedSessionMaker(read_only=False) as session:
            row = SqlUser(
                username=username,
                display_name=display_name or username,
                is_admin=False,
                is_service_account=False,
                active=bool(active),
                managed_by="scim",
                external_id=external_id or None,
            )
            session.add(row)
            try:
                session.flush()
            except IntegrityError as e:
                raise MlflowException(f"User '{username}' or external id already exists", RESOURCE_ALREADY_EXISTS) from e
            return self._user_detail(row)

    def update_user_from_directory(
        self,
        username: str,
        *,
        active: Optional[bool] = None,
        display_name: Optional[str] = None,
        external_id=None,
        set_external_id: bool = False,
        claim: bool = False,
        revoke_credential: bool = False,
    ) -> dict:
        """Apply one SCIM change set to a user in a single transaction (#324).

        The ownership guard sees every field at once, as ``written_by='scim'``. Deactivation,
        session revocation, the credential change and the descriptive attributes commit together
        or not at all — an ``externalId`` conflict leaves nothing applied.

        Parameters:
            username: The user.
            active: New active flag, or None to leave it.
            display_name: New display name, or None to leave it.
            external_id: New external id (None clears) — only written when ``set_external_id``.
            set_external_id: Whether ``external_id`` was supplied at all.
            claim: Mark the row ``managed_by='scim'``. Provisioning only: the caller decides.
            revoke_credential: Delete every access token of the user.

        Returns:
            The user as a plain dict (see :meth:`list_user_details`).
        """
        from mlflow_oidc_auth.repository.user import UNSET

        kwargs = {"written_by": "scim", "active": active, "display_name": display_name}
        if set_external_id:
            kwargs["external_id"] = external_id
        else:
            kwargs["external_id"] = UNSET
        if claim:
            kwargs["managed_by"] = "scim"
        if revoke_credential:
            kwargs["revoke_tokens"] = True
        self.user_repo.update(username, **kwargs)
        if active is False:
            from mlflow_oidc_auth.utils.schedule_guard_signal import notify_schedule_guard

            notify_schedule_guard()
        return self.get_user_detail(username)

    def delete_user_with_hook(
        self,
        username: str,
        before_cascade,
        after_cascade=None,
        *,
        written_by: Optional[str] = None,
        admin_override: bool = False,
        actor: Optional[str] = None,
    ) -> None:
        """Hard-delete a user, running ``before_cascade(session, user)`` and ``after_cascade(session)``
        inside the same transaction, before and after the cascade.

        The ownership guard (#360) runs first; see :meth:`UserRepository.delete`. See also
        :func:`mlflow_oidc_auth.orphans.delete_user_reporting_orphans`.
        """
        return self.user_repo.delete(
            username,
            before_cascade=before_cascade,
            after_cascade=after_cascade,
            written_by=written_by,
            admin_override=admin_override,
            actor=actor,
        )

    def set_membership_owner(self, username: str, managed_by: str):
        """Hand every membership of a user to ``managed_by`` (break glass, #360)."""
        return self.group_repo.set_membership_owner(username, managed_by)

    def hand_over_user(self, username: str, managed_by: str, *, memberships: bool = False, actor: Optional[str] = None) -> dict:
        """Hand a user row, and optionally its memberships, to ``managed_by`` in one transaction."""
        return self.user_repo.hand_over(username, managed_by, memberships=memberships, actor=actor)

    # SCIM /Groups (#323). Group-centric writes change many users' membership at once, so the
    # wiring at the bottom of this module flushes both permission caches after each of them.

    def list_group_details_page(self, **kwargs):
        """A page of groups with their members. See :meth:`GroupRepository.list_group_details_page`."""
        return self.group_repo.list_group_details_page(**kwargs)

    def get_group_detail(self, group_name: str, **kwargs) -> Optional[dict]:
        """One group with its members, or None."""
        return self.group_repo.get_group_detail(group_name, **kwargs)

    def create_directory_group(self, group_name: str, external_id: Optional[str], members, *, written_by: str) -> dict:
        """Create a group and its members, owned by ``written_by``, in one transaction."""
        return self.group_repo.create_directory_group(group_name, external_id, members, written_by=written_by)

    def apply_group_changes(self, group_name: str, operations, **kwargs):
        """Apply a directory change set to one group. See :meth:`GroupRepository.apply_group_changes`."""
        return self.group_repo.apply_group_changes(group_name, operations, **kwargs)

    def delete_directory_group(self, group_name: str, **kwargs):
        """Delete a group, its memberships and its grants through the guard."""
        return self.group_repo.delete_directory_group(group_name, **kwargs)

    def list_group_details(self) -> List[dict]:
        """Every group with its external id, member count and whether a directory owns any of it.

        Three column-only statements, none per row. ``directory_managed`` is true when the group's
        own ``managed_by``, or that of any of its memberships, is not ``manual``: exactly what the
        ownership guard looks at, so it says whether deleting the group needs ``admin_override``
        under ``enforce``.
        """
        from sqlalchemy import func

        from mlflow_oidc_auth.db.models import SqlGroup, SqlUserGroup

        with self.ManagedSessionMaker() as session:
            counts = dict(session.query(SqlUserGroup.group_id, func.count(SqlUserGroup.id)).group_by(SqlUserGroup.group_id).all())
            foreign_members = {gid for (gid,) in session.query(SqlUserGroup.group_id).filter(SqlUserGroup.managed_by != "manual").distinct().all()}
            rows = session.query(SqlGroup.id, SqlGroup.group_name, SqlGroup.external_id, SqlGroup.managed_by).order_by(SqlGroup.group_name).all()
            return [
                {
                    "group_name": r.group_name,
                    "external_id": r.external_id,
                    "member_count": int(counts.get(r.id, 0)),
                    "directory_managed": r.managed_by != "manual" or r.id in foreign_members,
                }
                for r in rows
            ]


# ---------------------------------------------------------------------------
# Permission cache invalidation wiring
# ---------------------------------------------------------------------------
# Every permission CUD (create/update/delete/rename/wipe) method listed below
# will flush the permission resolution cache after successful execution.
# This ensures callers (routers, hooks, after_request handlers) never serve
# stale cached permissions.
# Workspace permission methods are excluded — they have their own dedicated
# cache (workspace_cache) with invalidation already handled in the router layer.
# User management methods (create_user, update_user, delete_user) are excluded
# because they don't directly change permission resolution results.
# set_user_groups IS included because group membership changes affect
# group-scoped permission resolution.

_PERMISSION_CUD_METHODS = [
    # Experiment permissions (user-scoped)
    "create_experiment_permission",
    "update_experiment_permission",
    "delete_experiment_permission",
    # Experiment permissions (group-scoped)
    "create_group_experiment_permission",
    "update_group_experiment_permission",
    "delete_group_experiment_permission",
    # Experiment regex permissions (user-scoped)
    "create_experiment_regex_permission",
    "update_experiment_regex_permission",
    "delete_experiment_regex_permission",
    # Experiment regex permissions (group-scoped)
    "create_group_experiment_regex_permission",
    "update_group_experiment_regex_permission",
    "delete_group_experiment_regex_permission",
    # Registered model permissions (user-scoped)
    "create_registered_model_permission",
    "update_registered_model_permission",
    "delete_registered_model_permission",
    "rename_registered_model_permissions",
    "move_registered_model_permissions",
    "wipe_registered_model_permissions",
    # Registered model permissions (group-scoped)
    "create_group_model_permission",
    "update_group_model_permission",
    "delete_group_model_permission",
    "rename_group_model_permissions",
    "wipe_group_model_permissions",
    # Registered model regex permissions (user-scoped)
    "create_registered_model_regex_permission",
    "update_registered_model_regex_permission",
    "delete_registered_model_regex_permission",
    # Registered model regex permissions (group-scoped)
    "create_group_registered_model_regex_permission",
    "update_group_registered_model_regex_permission",
    "delete_group_registered_model_regex_permission",
    # Prompt permissions (group-scoped)
    "create_group_prompt_permission",
    "update_group_prompt_permission",
    "delete_group_prompt_permission",
    # Prompt regex permissions (user-scoped)
    "create_prompt_regex_permission",
    "update_prompt_regex_permission",
    "delete_prompt_regex_permission",
    # Prompt regex permissions (group-scoped)
    "create_group_prompt_regex_permission",
    "update_group_prompt_regex_permission",
    "delete_group_prompt_regex_permission",
    # Scorer permissions (user-scoped)
    "create_scorer_permission",
    "update_scorer_permission",
    "delete_scorer_permission",
    "delete_scorer_permissions_for_scorer",
    "delete_experiment_grant_rows",
    # Scorer permissions (group-scoped)
    "create_group_scorer_permission",
    "update_group_scorer_permission",
    "delete_group_scorer_permission",
    # Scorer regex permissions (user-scoped)
    "create_scorer_regex_permission",
    "update_scorer_regex_permission",
    "delete_scorer_regex_permission",
    # Scorer regex permissions (group-scoped)
    "create_group_scorer_regex_permission",
    "update_group_scorer_regex_permission",
    "delete_group_scorer_regex_permission",
    # Gateway endpoint permissions (user-scoped)
    "create_gateway_endpoint_permission",
    "update_gateway_endpoint_permission",
    "delete_gateway_endpoint_permission",
    "grant_creator_prompt_permission",
    "grant_creator_gateway_endpoint_permission",
    "rename_gateway_endpoint_permissions",
    "wipe_gateway_endpoint_permissions",
    # Gateway endpoint permissions (group-scoped)
    "create_group_gateway_endpoint_permission",
    "update_group_gateway_endpoint_permission",
    "delete_group_gateway_endpoint_permission",
    # Gateway endpoint regex permissions (user-scoped)
    "create_gateway_endpoint_regex_permission",
    "update_gateway_endpoint_regex_permission",
    "delete_gateway_endpoint_regex_permission",
    # Gateway endpoint regex permissions (group-scoped)
    "create_group_gateway_endpoint_regex_permission",
    "update_group_gateway_endpoint_regex_permission",
    "delete_group_gateway_endpoint_regex_permission",
    # Gateway secret permissions (user-scoped)
    "create_gateway_secret_permission",
    "update_gateway_secret_permission",
    "delete_gateway_secret_permission",
    "grant_creator_gateway_secret_permission",
    "wipe_gateway_secret_permissions",
    # Gateway secret permissions (group-scoped)
    "create_group_gateway_secret_permission",
    "update_group_gateway_secret_permission",
    "delete_group_gateway_secret_permission",
    # Gateway secret regex permissions (user-scoped)
    "create_gateway_secret_regex_permission",
    "update_gateway_secret_regex_permission",
    "delete_gateway_secret_regex_permission",
    # Gateway secret regex permissions (group-scoped)
    "create_group_gateway_secret_regex_permission",
    "update_group_gateway_secret_regex_permission",
    "delete_group_gateway_secret_regex_permission",
    # Gateway model definition permissions (user-scoped)
    "create_gateway_model_definition_permission",
    "update_gateway_model_definition_permission",
    "delete_gateway_model_definition_permission",
    "grant_creator_gateway_model_definition_permission",
    "rename_gateway_model_definition_permissions",
    "wipe_gateway_model_definition_permissions",
    # Gateway model definition permissions (group-scoped)
    "create_group_gateway_model_definition_permission",
    "update_group_gateway_model_definition_permission",
    "delete_group_gateway_model_definition_permission",
    # Gateway model definition regex permissions (user-scoped)
    "create_gateway_model_definition_regex_permission",
    "update_gateway_model_definition_regex_permission",
    "delete_gateway_model_definition_regex_permission",
    # Gateway model definition regex permissions (group-scoped)
    "create_group_gateway_model_definition_regex_permission",
    "update_group_gateway_model_definition_regex_permission",
    "delete_group_gateway_model_definition_regex_permission",
    # MCP server permissions (user- and group-scoped)
    "create_mcp_server_permission",
    "update_mcp_server_permission",
    "delete_mcp_server_permission",
    "wipe_mcp_server_permissions",
    "create_group_mcp_server_permission",
    "update_group_mcp_server_permission",
    "delete_group_mcp_server_permission",
    # Skill permissions (user- and group-scoped)
    "create_skill_permission",
    "update_skill_permission",
    "delete_skill_permission",
    "wipe_skill_permissions",
    "wipe_skill_permissions_except",
    "reset_skill_permissions",
    "create_group_skill_permission",
    "update_group_skill_permission",
    "delete_group_skill_permission",
    # Group membership (affects group-scoped permission resolution)
    "set_user_groups",
    "add_user_to_group",
    "remove_user_from_group",
    # Workspace permissions. When workspaces are enabled these feed permission
    # resolution through the workspace fallback, so a workspace change can alter an
    # already-cached resource decision. They were previously excluded on the grounds
    # that workspace_cache had its own cache — but that cache is a *different*
    # namespace, so clearing it left the permission cache serving stale results.
    "create_workspace_permission",
    "update_workspace_permission",
    "delete_workspace_permission",
    "create_workspace_group_permission",
    "update_workspace_group_permission",
    "delete_workspace_group_permission",
    "create_workspace_regex_permission",
    "update_workspace_regex_permission",
    "delete_workspace_regex_permission",
    "create_workspace_group_regex_permission",
    "update_workspace_group_regex_permission",
    "delete_workspace_group_regex_permission",
    # Named roles: their grants are pattern grants of whoever holds them.
    "delete_role",
    "create_role_grant",
    "update_role_grant",
    "delete_role_grant",
    "assign_role",
    "unassign_role",
    # The DeleteWorkspace cascade calls this one (hooks/after_request.py). Without this
    # entry the permission cache kept serving grants whose kind was "workspace" after
    # the wipe.
    "wipe_workspace_permissions",
]

# Wiping a whole workspace can change the permission of EVERY user in it, and the
# entries are keyed username:workspace, so there is no bounded target to invalidate —
# a full workspace-cache flush is the correct choice here. The DeleteWorkspace cascade
# in hooks/after_request.py already flushes, but doing it at the store keeps the
# guarantee for any other caller (the same reason the other invalidation lives here).
_WORKSPACE_WIPE_METHODS = [
    "wipe_workspace_permissions",
]

# Group membership drives the group-scoped branch of workspace resolution, so these
# must additionally drop the mutated user's workspace-cache entries. They take the
# username as their first positional argument. Targeted (not a full flush) because
# OIDC login re-syncs membership on every sign-in — flushing here would wipe the
# whole workspace cache on each login.
_MEMBERSHIP_CUD_METHODS = [
    "set_user_groups",
    "add_user_to_group",
    "remove_user_from_group",
]

# Group-centric membership writes (SCIM /Groups, #323). One call changes the membership of any
# number of users — and a group delete drops the group's grants — so there is no single user to
# target: both the permission cache and the workspace cache are flushed. These are directory
# syncs, not per-login writes, so the full flush is affordable.
_GROUP_CUD_METHODS = [
    "create_directory_group",
    "apply_group_changes",
    "delete_directory_group",
]

# Group-scoped workspace permission CUD. Invalidation lives here rather than only in
# the router so it cannot be bypassed by any other caller of the store. All three take
# (workspace, group_name) as their first two positional arguments.
_WORKSPACE_GROUP_CUD_METHODS = [
    "create_workspace_group_permission",
    "update_workspace_group_permission",
    "delete_workspace_group_permission",
]

# User-scoped workspace permission CUD. The routers already invalidate these, but doing
# it here too makes the guarantee hold for every caller rather than one code path.
# All three take (workspace, username) as their first two positional arguments.
_WORKSPACE_USER_CUD_METHODS = [
    "create_workspace_permission",
    "update_workspace_permission",
    "delete_workspace_permission",
]


_RULE_TARGETED_INVALIDATION_LIMIT = 100


def _invalidate_rule_changes(changes) -> None:
    """Drop cached decisions a rule's grant writes made stale (issue #418).

    The rule writes bypass the ``*_workspace_group_permission`` wrappers below, so they invalidate
    the same two caches here: the permission cache (workspace grants feed resource resolution) and
    each changed group's members' workspace-cache entry. Failures are logged, never raised — the
    write already committed.
    """
    written = {(c.workspace, c.group) for c in changes if c.applied}
    if not written:
        return
    from mlflow_oidc_auth.logger import get_logger

    # Two independent attempts: a failure flushing one cache must not leave the other stale.
    try:
        from mlflow_oidc_auth.utils.permissions import flush_permission_cache

        flush_permission_cache()
    except Exception:
        get_logger().warning("Permission cache flush failed after a workspace group rule write; entries expire via TTL")
    try:
        from mlflow_oidc_auth.utils.workspace_cache import flush_workspace_cache, invalidate_group_workspace_permission

        # Targeted invalidation costs a member lookup per pair; past a backfill's worth, one flush is cheaper.
        if len(written) > _RULE_TARGETED_INVALIDATION_LIMIT:
            flush_workspace_cache()
            return
        try:
            for workspace, group_name in sorted(written):
                invalidate_group_workspace_permission(group_name=group_name, workspace=workspace)
        except Exception:
            flush_workspace_cache()
    except Exception:
        get_logger().warning("Workspace cache invalidation failed after a workspace group rule write; entries expire via TTL")


def _wrap_with_cache_flush(method):
    """Wrap a store method to flush the permission cache after successful execution."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        # Lazy import to avoid circular dependency at module load time
        from mlflow_oidc_auth.utils.permissions import flush_permission_cache

        flush_permission_cache()
        return result

    return wrapper


# Membership syncs that report what they did. Interactive login calls ``set_user_groups`` on
# every sign-in; unconditional invalidation wiped the whole permission cache (fleet-wide with
# Redis) and prefix-deleted the user's workspace entries (two Redis SCANs) even when nothing
# changed (issue #456). These invalidate only when the outcome says the membership actually
# changed. Anything other than a MembershipOutcome invalidates, so an unexpected return can
# never leave a stale grant behind.
_MEMBERSHIP_SYNC_METHODS = frozenset({"set_user_groups"})


def _wrap_with_membership_invalidation(method, *, only_if_changed: bool = False):
    """Wrap a membership method to invalidate what a membership change can make stale.

    Membership drives group-scoped resolution, so a change flushes the permission cache and
    drops the mutated user's workspace-cache entries. The username is the first positional
    argument (or the ``username`` keyword).

    Parameters:
        method: The store method.
        only_if_changed: Skip both invalidations when the method returns a
            ``MembershipOutcome`` reporting no change.

    A failed permission-cache flush raises, as for every other permission write; a failed
    workspace invalidation is logged, never raised — the mutation already succeeded, and the
    entries expire via TTL.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        if only_if_changed:
            from mlflow_oidc_auth.repository.group import MembershipOutcome

            if isinstance(result, MembershipOutcome) and not result.changed:
                return result

        from mlflow_oidc_auth.utils.permissions import flush_permission_cache

        flush_permission_cache()
        username = kwargs.get("username") if "username" in kwargs else (args[0] if args else None)
        if username:
            try:
                from mlflow_oidc_auth.utils.workspace_cache import (
                    invalidate_user_workspace_entries,
                )

                invalidate_user_workspace_entries(username)
            except Exception:
                from mlflow_oidc_auth.logger import get_logger

                get_logger().warning(
                    "Workspace cache invalidation failed after %s; entries expire via TTL",
                    method.__name__,
                )
        return result

    return wrapper


for _method_name in _PERMISSION_CUD_METHODS:
    if _method_name in _MEMBERSHIP_CUD_METHODS:
        continue  # wrapped once, below, by the membership wrapper (it flushes too)
    _original = getattr(SqlAlchemyStore, _method_name)
    setattr(SqlAlchemyStore, _method_name, _wrap_with_cache_flush(_original))


def _wrap_with_workspace_group_invalidation(method):
    """Wrap a group-scoped workspace CUD method to invalidate the group's members.

    Signature is (workspace, group_name, ...). Invalidation failures are logged, never
    raised — the mutation already succeeded.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        workspace = kwargs.get("workspace") if "workspace" in kwargs else (args[0] if len(args) > 0 else None)
        group_name = kwargs.get("group_name") if "group_name" in kwargs else (args[1] if len(args) > 1 else None)
        if workspace and group_name:
            try:
                from mlflow_oidc_auth.utils.workspace_cache import (
                    invalidate_group_workspace_permission,
                )

                invalidate_group_workspace_permission(group_name=group_name, workspace=workspace)
            except Exception:
                from mlflow_oidc_auth.logger import get_logger

                get_logger().warning(
                    "Workspace cache invalidation failed after %s; entries expire via TTL",
                    method.__name__,
                )
        return result

    return wrapper


# Deleting a user drops every grant and membership of theirs. Their cached grant reads and
# decisions must go with them, or an account re-created under the same name within the TTL would
# be served the deleted account's grants (issue #460 review).
_USER_DELETE_METHODS = [
    "delete_user",
    "delete_user_with_hook",
]


def _wrap_with_user_delete_invalidation(method):
    """Wrap a user delete to drop everything cached for the user.

    The permission cache and the grant-context cache are flushed (a failure raises, as for every
    other permission write), and the user's workspace grant and denial entries are invalidated
    through the workspace cache's generation guard — the delete also removes the user's workspace
    grants. A workspace invalidation failure is logged, never raised: the delete already
    committed. The username is the first positional argument (or the ``username`` keyword).
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        from mlflow_oidc_auth.utils.permissions import flush_permission_cache

        flush_permission_cache()
        username = kwargs.get("username") if "username" in kwargs else (args[0] if args else None)
        if username:
            try:
                from mlflow_oidc_auth.utils.workspace_cache import invalidate_user_workspace_entries

                invalidate_user_workspace_entries(username)
            except Exception:
                from mlflow_oidc_auth.logger import get_logger

                get_logger().warning("Workspace cache invalidation failed after %s; entries expire via TTL", method.__name__)
        return result

    return wrapper


for _method_name in _USER_DELETE_METHODS:
    _original = getattr(SqlAlchemyStore, _method_name)
    setattr(SqlAlchemyStore, _method_name, _wrap_with_user_delete_invalidation(_original))

for _method_name in _MEMBERSHIP_CUD_METHODS:
    _original = getattr(SqlAlchemyStore, _method_name)
    setattr(SqlAlchemyStore, _method_name, _wrap_with_membership_invalidation(_original, only_if_changed=_method_name in _MEMBERSHIP_SYNC_METHODS))


def _wrap_with_workspace_user_invalidation(method):
    """Wrap a user-scoped workspace CUD method to invalidate that user's entry.

    Signature is (workspace, username, ...). Invalidation failures are logged, never
    raised — the mutation already succeeded.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        workspace = kwargs.get("workspace") if "workspace" in kwargs else (args[0] if len(args) > 0 else None)
        username = kwargs.get("username") if "username" in kwargs else (args[1] if len(args) > 1 else None)
        if workspace and username:
            try:
                from mlflow_oidc_auth.utils.workspace_cache import (
                    invalidate_workspace_permission,
                )

                invalidate_workspace_permission(username, workspace)
            except Exception:
                from mlflow_oidc_auth.logger import get_logger

                get_logger().warning(
                    "Workspace cache invalidation failed after %s; entries expire via TTL",
                    method.__name__,
                )
        return result

    return wrapper


for _method_name in _WORKSPACE_GROUP_CUD_METHODS:
    _original = getattr(SqlAlchemyStore, _method_name)
    setattr(SqlAlchemyStore, _method_name, _wrap_with_workspace_group_invalidation(_original))

for _method_name in _WORKSPACE_USER_CUD_METHODS:
    _original = getattr(SqlAlchemyStore, _method_name)
    setattr(SqlAlchemyStore, _method_name, _wrap_with_workspace_user_invalidation(_original))


def _wrap_with_workspace_flush(method):
    """Wrap a workspace-wide mutator to flush the whole workspace cache.

    Invalidation failures are logged, never raised — the mutation already succeeded.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        try:
            from mlflow_oidc_auth.utils.workspace_cache import flush_workspace_cache

            flush_workspace_cache()
        except Exception:
            from mlflow_oidc_auth.logger import get_logger

            get_logger().warning(
                "Workspace cache flush failed after %s; entries expire via TTL",
                method.__name__,
            )
        return result

    return wrapper


for _method_name in _WORKSPACE_WIPE_METHODS:
    _original = getattr(SqlAlchemyStore, _method_name)
    setattr(SqlAlchemyStore, _method_name, _wrap_with_workspace_flush(_original))

for _method_name in _GROUP_CUD_METHODS:
    _original = getattr(SqlAlchemyStore, _method_name)
    setattr(SqlAlchemyStore, _method_name, _wrap_with_workspace_flush(_wrap_with_cache_flush(_original)))
