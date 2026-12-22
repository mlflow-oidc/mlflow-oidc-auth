"""An experiment id not spelled as MLflow writes it gets no permission."""

from unittest.mock import patch

import pytest

from mlflow_oidc_auth.models import PermissionResult
from mlflow_oidc_auth.permissions import MANAGE
from mlflow_oidc_auth.utils import permissions


@pytest.fixture(autouse=True)
def everything_else_is_allowed():
    allowed = PermissionResult(MANAGE, "fallback")
    with patch.object(permissions, "resolve_permission", return_value=allowed), patch.object(permissions, "_cached_decision", return_value=allowed):
        yield


@pytest.mark.parametrize("experiment_id", ["012", " 12", "12 ", "+12", "1_2", "\u0661\u0662", "00", "-0", "12.0", 12.0, 1.0, True, "True", "1e1"])
def test_another_spelling_gets_nothing(experiment_id):
    assert not permissions.effective_experiment_permission(experiment_id, "u").permission.can_read
    assert not permissions.effective_scorer_permission(experiment_id, "s", "u").permission.can_read


@pytest.mark.parametrize("experiment_id", ["0", "12", 12, "874512369874512369", "some-experiment", ""])
def test_ids_as_mlflow_writes_them_are_looked_up(experiment_id):
    assert permissions.effective_experiment_permission(experiment_id, "u").permission.can_manage
    assert permissions.effective_scorer_permission(experiment_id, "s", "u").permission.can_manage
