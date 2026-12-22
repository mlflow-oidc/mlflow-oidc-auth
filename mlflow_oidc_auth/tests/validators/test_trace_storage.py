"""A trace's files are read only from its own folder, and requests cannot change which folder that is."""

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST
from mlflow.server import otel_api
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from mlflow_oidc_auth.middleware.fastapi_permission_middleware import _otlp_tags_permitted
from mlflow_oidc_auth.models import PermissionResult
from mlflow_oidc_auth.permissions import EDIT
from mlflow_oidc_auth.validators import registered_model, trace
from mlflow_oidc_auth.validators._experiment_scope import trace_ids_permission
from mlflow_oidc_auth.validators._trace_storage import (
    ARCHIVE_LOCATION,
    ARTIFACT_LOCATION,
    SPANS_LOCATION,
    names_storage_tag,
    stored_in_own_folder,
    trace_experiment_id,
)

OWN, OTHER = "mlflow-artifacts:/2/traces/tr-b/artifacts", "mlflow-artifacts:/1/traces/tr-a/artifacts"
_app = Flask(__name__)


class _Store:
    def __init__(self, tags):
        self.tags = tags

    def get_trace_info(self, trace_id):
        return SimpleNamespace(experiment_id="2", tags=self.tags)


@pytest.fixture
def allowed():
    """Every experiment permission is EDIT, so only the storage checks can refuse."""
    allow = lambda *_: PermissionResult(EDIT, "user")  # noqa: E731
    with (
        patch.object(trace, "effective_experiment_permission", allow),
        patch.object(registered_model, "effective_experiment_permission", allow),
        patch("mlflow_oidc_auth.validators._experiment_scope.effective_experiment_permission", allow),
    ):
        yield


@pytest.fixture
def store():
    current = _Store({ARTIFACT_LOCATION: OWN})
    with (
        patch.object(trace, "_get_tracking_store", lambda: current),
        patch.object(registered_model, "_get_tracking_store", lambda: current),
        patch("mlflow_oidc_auth.validators._experiment_scope._get_tracking_store", lambda: current),
    ):
        yield current


@pytest.mark.parametrize(
    "uri",
    [
        OWN,
        "s3://bucket/x/2/traces/tr-b/artifacts",
        "/data/2/traces/tr-b/artifacts",
        "s3://bucket/2/traces/tr-b/artifacts?region=x",
        "file:///C:/m/traces/tr-b/artifacts",
        "http://host/api/2.0/mlflow-artifacts/artifacts/2/traces/tr-b/artifacts",
    ],
)
def test_own_folder(uri):
    assert stored_in_own_folder(SimpleNamespace(tags={ARTIFACT_LOCATION: uri, ARCHIVE_LOCATION: uri}), "tr-b")


@pytest.mark.parametrize(
    "uri",
    [
        OTHER,
        "",
        "mlflow-artifacts:/1/traces/tr-a/artifacts?/traces/tr-b/artifacts",
        "mlflow-artifacts:/1/traces/tr-a/artifacts#/traces/tr-b/artifacts",
        "mlflow-artifacts:/2/traces/tr-b/artifacts/../../tr-a/artifacts",
        "mlflow-artifacts:/1/x/%2e%2e/traces/tr-b/artifacts",
        "mlflow-artifacts:/2/traces/tr-b/artifacts/attachments",
        "http://x/api/2.0/mlflow-artifacts/artifacts/1/traces/tr-a/artifacts/api/2.0/mlflow-artifacts/artifacts/traces/tr-b/artifacts",
    ],
)
@pytest.mark.parametrize("tag", [ARTIFACT_LOCATION, ARCHIVE_LOCATION])
def test_not_own_folder(uri, tag):
    assert not stored_in_own_folder(SimpleNamespace(tags={tag: uri}), "tr-b")


def test_trace_id_cannot_spell_another_folder():
    assert not stored_in_own_folder(SimpleNamespace(tags={ARTIFACT_LOCATION: OTHER}), "x/traces/tr-a")
    assert not stored_in_own_folder(SimpleNamespace(tags={ARTIFACT_LOCATION: "/1/traces/../artifacts"}), "..")


def test_every_lookup_refuses_a_foreign_folder(store, allowed):
    with _app.test_request_context("/?request_id=tr-b&trace_ids=tr-b"):
        reads = (trace.validate_can_read_trace, trace.validate_can_read_traces_from_trace_ids, registered_model.validate_can_read_trace_artifact)
        assert all(read("u") for read in reads)
        assert trace_ids_permission(["tr-b"], "u").can_read
        store.tags = {ARTIFACT_LOCATION: OTHER}
        assert not trace.validate_can_read_trace("u")
        assert not trace.validate_can_read_traces_from_trace_ids("u")
        assert not trace_ids_permission(["tr-b"], "u").can_read
        with pytest.raises(MlflowException) as refused:
            registered_model.validate_can_read_trace_artifact("u")
        assert refused.value.get_http_status_code() == 403
    with pytest.raises(MlflowException):
        trace_experiment_id(store, "tr-b")


@pytest.mark.parametrize(
    "key",
    [
        ARTIFACT_LOCATION,
        ARCHIVE_LOCATION,
        SPANS_LOCATION,
        "MLFLOW.artifactLocation",
        " mlflow.artifactLocation ",
        "mlflów.artifactLocation",
        "mlfløw.artifactLocation",
        "młflow.artifactłocation",
        "mlflow.tr\u0363ce.archiveLocation",
        "mlflow.artifactLocation\u0640",
        "\u0640" * 40 + "mlflow.artifactLocation",
        "ｍｌｆｌｏｗ.artifactLocation",
        "mlflow.αrtifactLocation",
        "mlflow.artifact\x00Location",
        "mlflow.artifact\u200bLocation",
    ],
)
@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_storage_tag_cannot_be_written(store, allowed, key, method):
    with _app.test_request_context("/?request_id=tr-b", method=method, json={"key": key, "value": OWN}):
        assert not trace.validate_can_change_trace_tag("u")


def test_ordinary_tag_can_be_written(store, allowed):
    for key in (
        "team",
        "größe",
        "モデルのバージョン番号",
        "模型.v2",
        "mlflow.note",
        "mlfløw.note",
        "данные.источник",
        "проект.версиямодели",
        "ユーザー.アプリケーション",
        "é.é",
    ):
        with _app.test_request_context("/?request_id=tr-b", method="PATCH", json={"key": key, "value": "x"}):
            assert trace.validate_can_change_trace_tag("u"), key


@pytest.mark.parametrize(
    "tags, expected",
    [
        ({}, True),
        ({"team": "x"}, True),
        ({"team": "x", ARTIFACT_LOCATION: OWN}, True),  # older clients send every tag back
        ({ARTIFACT_LOCATION: OTHER}, None),  # refused unless MLflow drops them
        ({"MLFLOW.artifactLocation": OWN}, False),
        ({ARCHIVE_LOCATION: OTHER}, None),
        ({SPANS_LOCATION: "ARCHIVE_REPO"}, None),  # stale by the time an old client sends it back
    ],
)
@pytest.mark.parametrize("mlflow_drops", [True, False])
def test_end_trace(monkeypatch, store, allowed, tags, expected, mlflow_drops):
    from mlflow.server import handlers

    monkeypatch.delattr(handlers, "_drop_blocked_trace_tags", raising=False)
    if mlflow_drops:
        monkeypatch.setattr(handlers, "_drop_blocked_trace_tags", lambda tags: tags, raising=False)
    expected = mlflow_drops if expected is None else expected
    with _app.test_request_context("/?request_id=tr-b", method="PATCH", json={"tags": [{"key": k, "value": v} for k, v in tags.items()]}):
        assert trace.validate_can_end_trace("u") is expected


@pytest.mark.parametrize("mlflow_drops", [True, False])
@pytest.mark.parametrize(
    "tags, expected",
    [
        ({"team": "x"}, True),
        ({ARTIFACT_LOCATION: OTHER}, True),  # MLflow writes its own over it
        ({SPANS_LOCATION: "TRACKING_STORE"}, True),
        ({ARCHIVE_LOCATION: OTHER, SPANS_LOCATION: "ARCHIVE_REPO"}, None),  # refused unless MLflow drops them
        ({"MLFLOW.trace.archiveLocation": OTHER}, False),
    ],
)
def test_start_trace(monkeypatch, allowed, tags, expected, mlflow_drops):
    from mlflow.server import handlers

    expected = mlflow_drops if expected is None else expected

    class _NoTrace:
        def get_trace_info(self, trace_id):
            raise MlflowException("no such trace", error_code=RESOURCE_DOES_NOT_EXIST)

    info = {"trace_id": "tr-new", "trace_location": {"mlflow_experiment": {"experiment_id": "2"}}, "tags": tags}
    monkeypatch.delattr(handlers, "_drop_blocked_trace_tags", raising=False)
    if mlflow_drops:
        monkeypatch.setattr(handlers, "_drop_blocked_trace_tags", lambda tags: tags, raising=False)
    with patch.object(trace, "_get_tracking_store", _NoTrace):
        with _app.test_request_context("/", method="POST", json={"trace": {"trace_info": info}}):
            assert trace.validate_can_start_trace_v3("u") is expected
        with _app.test_request_context("/", method="POST", json={"experiment_id": "2", "tags": [{"key": k, "value": v} for k, v in tags.items()]}):
            assert trace.validate_can_update_trace_from_experiment_id("u") is expected


@pytest.mark.parametrize("mlflow_drops", [True, False])
def test_otlp_export(monkeypatch, mlflow_drops):
    def export(span_key=None, resource_key=None):
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        span = resource.scope_spans.add().spans.add()
        for holder, key in ((span, span_key), (resource.resource, resource_key)):
            if key:
                holder.attributes.add(key=key).value.string_value = OTHER
        return request

    monkeypatch.delattr(otel_api, "_HANDLER_BLOCKED_TRACE_TAGS", raising=False)
    if mlflow_drops:
        monkeypatch.setattr(otel_api, "_HANDLER_BLOCKED_TRACE_TAGS", (), raising=False)
    assert _otlp_tags_permitted(export("mlflow.traceTag.team", "service.name"))
    assert _otlp_tags_permitted(export("mlflow.traceTag." + ARTIFACT_LOCATION)) is mlflow_drops
    assert not _otlp_tags_permitted(export("mlflow.traceTag.MLFLOW.artifactLocation"))
    assert _otlp_tags_permitted(export(None, ARTIFACT_LOCATION))  # MLflow skips mlflow.* here
    assert not _otlp_tags_permitted(export(None, "MLFLOW.artifactLocation"))


def test_a_long_key_is_judged_quickly():
    started = time.perf_counter()
    for key in ("ø" * 100_000, "ø" * 28 + "!", "\u0640" * 100_000 + "!"):
        assert not names_storage_tag(key)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("char", ["\u180a", "\u1cf2", "\ufc5e", "\ufe73", "\ufe7e", "\u00ad", "\u0301", "\u0342", "\U000e0061"])
def test_characters_a_collation_ignores(char):
    assert names_storage_tag(f"mlflow.art{char}ifactLocation")


@pytest.mark.parametrize("key", ["m\u0140flow.artifactLocation", "mlf\u013flow.artifactLocation"])
def test_l_with_middle_dot(key):
    assert names_storage_tag(key) is key.startswith("m\u0140")


def test_the_stored_id_decides():
    info = SimpleNamespace(trace_id="tr-b", tags={ARTIFACT_LOCATION: OWN})
    assert stored_in_own_folder(info, "TR-B")


@pytest.mark.parametrize("tags", [None, "x"])
def test_unreadable_tags_are_refused(tags):
    assert not stored_in_own_folder(SimpleNamespace(tags=tags), "tr-b")


def test_a_refusal_is_logged_without_the_location():
    with patch("mlflow_oidc_auth.validators._trace_storage.logger") as logger:
        assert not stored_in_own_folder(SimpleNamespace(tags={ARTIFACT_LOCATION: OTHER}), "tr-b")
    message = logger.warning.call_args.args
    assert ARTIFACT_LOCATION in message and OTHER not in str(message)


@pytest.mark.parametrize("trace_id", ["../1/traces/tr-a", "a\\b", "..", ""])
def test_a_trace_id_is_one_segment(allowed, trace_id):
    info = {"trace_id": trace_id, "trace_location": {"mlflow_experiment": {"experiment_id": "2"}}}
    with _app.test_request_context("/", method="POST", json={"trace": {"trace_info": info}}):
        assert not trace.validate_can_start_trace_v3("u")
