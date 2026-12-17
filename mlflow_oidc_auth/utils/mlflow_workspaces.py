"""Create an MLflow workspace on the plugin's own initiative, with the checks MLflow's create handler runs.

The plugin creates workspaces nobody asked MLflow for — from what a login says the user belongs to,
for example. Those go to MLflow's workspace store, not through ``POST /api/3.0/mlflow/workspaces``, so
this module runs what that handler checks before it writes — the reserved ``default`` name,
``WorkspaceNameValidator`` and an available artifact root — and one check of its own: a name made only
of lowercase letters, digits and hyphens. MLflow's validator ends in ``$`` and so accepts a trailing
newline, which would let ``default\\n`` list like ``default``.

The handler's private helpers it calls are part of MLflow's unstable workspace surface. If one goes
away in an MLflow release, creation fails (``AttributeError``) and the callers grant nothing: the
test that pins them fails first.
"""

import re
from typing import Any, Optional

from mlflow.exceptions import MlflowException

#: The only names the plugin creates.
CREATABLE_WORKSPACE_NAME = re.compile(r"[a-z0-9-]+")

#: MLflow's shared workspace: its create handler refuses the name.
DEFAULT_WORKSPACE_NAME = "default"


class ArtifactRootUnavailable(MlflowException):
    """Neither the server nor the new workspace has an artifact root: MLflow creates no workspace then."""


def is_creatable_workspace_name(name: str) -> bool:
    """Whether ``name`` passes every name check creation makes: this module's and MLflow's validator
    (2 to 63 characters, no leading or trailing hyphen, not a reserved name). A name that fails is
    refused before anything is written."""
    from mlflow.store.workspace.abstract_store import WorkspaceNameValidator

    if name == DEFAULT_WORKSPACE_NAME or not CREATABLE_WORKSPACE_NAME.fullmatch(name):
        return False
    try:
        WorkspaceNameValidator.validate(name)
    except MlflowException:
        return False
    return True


def create_workspace(name: str, description: str, store: Optional[Any] = None) -> None:
    """Create the workspace ``name`` the way MLflow's create handler would.

    Parameters:
        name: The workspace name.
        description: Its description.
        store: MLflow's workspace store; the caller's, so the lookup before and the write go to the
            same one. MLflow's own when omitted.

    Raises:
        ArtifactRootUnavailable: No artifact root is configured (an ``INVALID_PARAMETER_VALUE``).
        MlflowException: ``INVALID_PARAMETER_VALUE`` when the name is refused (by this module or by
            MLflow's validator); ``RESOURCE_ALREADY_EXISTS`` when it already exists; anything else
            the store raises.
        NotImplementedError: The workspace provider cannot create workspaces.
    """
    from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE
    from mlflow.server import handlers
    from mlflow.store.workspace import Workspace

    if not is_creatable_workspace_name(name):
        raise MlflowException.invalid_parameter_value("This workspace name is not created automatically")
    try:
        handlers._ensure_artifact_root_available(None)
    except MlflowException as exc:
        raise ArtifactRootUnavailable("No artifact root is available for a new workspace", INVALID_PARAMETER_VALUE) from exc
    (store if store is not None else handlers._get_workspace_store()).create_workspace(Workspace(name=name, description=description))
