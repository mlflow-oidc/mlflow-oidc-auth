"""The plugin's own workspace creation runs MLflow's create-handler checks (``utils/mlflow_workspaces.py``)."""

from types import SimpleNamespace

import pytest
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE, ErrorCode

from mlflow_oidc_auth.utils.mlflow_workspaces import ArtifactRootUnavailable, create_workspace, is_creatable_workspace_name


class _Store:
    def __init__(self):
        self.created = []

    def create_workspace(self, workspace):
        self.created.append((workspace.name, workspace.description))
        return SimpleNamespace(name=workspace.name)


@pytest.fixture
def ws_store(monkeypatch):
    from mlflow.server import handlers

    created = _Store()
    monkeypatch.setattr(handlers, "_get_workspace_store", lambda *a, **k: created)
    monkeypatch.setattr(handlers, "_ensure_artifact_root_available", lambda root: None)
    return created


def test_mlflow_still_has_the_helpers_this_relies_on():
    """They are private and MLflow's workspace surface is unstable: an upgrade that drops one fails here first."""
    from mlflow.server import handlers

    assert callable(handlers._ensure_artifact_root_available)
    assert callable(handlers._get_workspace_store)


def test_a_plain_name_is_created(ws_store):
    create_workspace("newco", "made here")

    assert ws_store.created == [("newco", "made here")]


@pytest.mark.parametrize("name", ["default", "default\n", "acme\n", "NewCo", "new_co", "new co", "néwco", "x", "-newco", "a" * 64, "api"])
def test_a_name_mlflow_or_this_refuses_is_never_created(ws_store, name):
    with pytest.raises(MlflowException) as raised:
        create_workspace(name, "")

    assert raised.value.error_code == ErrorCode.Name(INVALID_PARAMETER_VALUE)
    assert ws_store.created == []


def test_no_artifact_root_creates_nothing(ws_store, monkeypatch):
    from mlflow.server import handlers

    def no_root(root):
        raise MlflowException.invalid_parameter_value("Cannot create or update workspace without an artifact root.")

    monkeypatch.setattr(handlers, "_ensure_artifact_root_available", no_root)

    with pytest.raises(ArtifactRootUnavailable) as raised:
        create_workspace("newco", "")

    assert raised.value.error_code == ErrorCode.Name(INVALID_PARAMETER_VALUE)
    assert ws_store.created == []


def test_the_callers_store_is_the_one_written_to(ws_store):
    own = _Store()

    create_workspace("newco", "", store=own)

    assert own.created == [("newco", "")] and ws_store.created == []


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("newco", True),
        ("a" * 63, True),
        ("a" * 64, False),
        ("default", False),
        ("new\n", False),
        ("x", False),
        ("-ab", False),
        ("ab-", False),
        ("api", False),
        ("workspaces", False),
    ],
)
def test_is_creatable_workspace_name(name, ok):
    assert is_creatable_workspace_name(name) is ok
