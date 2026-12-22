"""Experiment group permission repository."""

from typing import List

from mlflow_oidc_auth import permission_kinds
from mlflow_oidc_auth.db.models import SqlExperimentGroupPermission, SqlGroup
from mlflow_oidc_auth.entities import ExperimentPermission
from mlflow_oidc_auth.permissions import strongest_permission
from mlflow_oidc_auth.repository._base import BaseGroupPermissionRepository


class ExperimentPermissionGroupRepository(BaseGroupPermissionRepository[SqlExperimentGroupPermission, ExperimentPermission]):
    grant_kind = permission_kinds.EXPERIMENT
    resource_id_attr = "experiment_id"

    # -- Backward-compatible alias for the private helper ---------------------
    _get_experiment_group_permission = BaseGroupPermissionRepository._get_group_permission_or_none

    def _folded(self, strongest: SqlExperimentGroupPermission, candidates: List[SqlExperimentGroupPermission]) -> ExperimentPermission:
        """The deciding grant, with the trace level of all the groups' grants folded like the permission."""
        entity = strongest.to_mlflow_entity()
        entity.folded_trace_level = strongest_permission(grant.to_mlflow_entity().trace_level for grant in candidates)
        return entity

    # -- Alias matching original method name ----------------------------------

    def get_group_permission_for_user_experiment(self, experiment_id: str, username: str) -> ExperimentPermission:
        """Get the highest group permission for a user on an experiment."""
        return self.get_group_permission_for_user_resource(experiment_id, username)

    def list_groups_for_experiment(self, experiment_id: str) -> List[tuple[str, str, str]]:
        """List groups that have explicit permissions for an experiment.

        Parameters:
            experiment_id: The experiment.

        Returns:
            ``(group_name, permission, traces_permission)`` of each grant.
        """
        with self._Session() as session:
            rows = (
                session.query(SqlGroup.group_name, self.model_class.permission, self.model_class.traces_permission)
                .join(self.model_class, self.model_class.group_id == SqlGroup.id)
                .filter(self._resource_is(experiment_id))
                .all()
            )
            return [(str(name), str(permission), str(traces)) for name, permission, traces in rows]
