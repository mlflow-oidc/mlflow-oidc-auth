"""Spans sent to a trace that already exists need UPDATE on that trace's experiment.

Runs MLflow's own OTLP route and SQL store behind the permission middleware.
"""

import gzip
import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from google.protobuf.json_format import MessageToDict
from mlflow.server.otel_api import otel_router
from mlflow.store.tracking.sqlalchemy_store import SqlAlchemyStore
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from mlflow_oidc_auth.entities.auth_context import AUTH_CONTEXT_KEY, AuthContext
from mlflow_oidc_auth.middleware.fastapi_permission_middleware import add_fastapi_permission_middleware
from mlflow_oidc_auth.models import PermissionResult
from mlflow_oidc_auth.permissions import EDIT, READ

EXISTING, NEW = bytes(15) + b"\x01", bytes(15) + b"\x02"


@pytest.fixture
def store(tmp_path):
    tracking = SqlAlchemyStore(f"sqlite:///{tmp_path}/tracking.db", str(tmp_path / "artifacts"))
    with patch("mlflow.server.otel_api._get_tracking_store", return_value=tracking), patch("mlflow.server.handlers._get_tracking_store", return_value=tracking):
        yield tracking
    tracking.engine.dispose()


@pytest.fixture
def experiments(store):
    return store.create_experiment("own"), store.create_experiment("readable")


@pytest.fixture
def client(experiments):
    own, _ = experiments
    app = FastAPI()
    app.include_router(otel_router)
    add_fastapi_permission_middleware(app)

    @app.middleware("http")
    async def inject_auth_context(request: Request, call_next):
        admin = request.headers.get("x-test-admin") == "1"
        request.state.username, request.state.is_admin = "user@example.com", admin
        request.scope[AUTH_CONTEXT_KEY] = AuthContext(username="user@example.com", is_admin=admin, workspace=None)
        return await call_next(request)

    def permission(experiment_id, username):
        return PermissionResult(EDIT if experiment_id == own else READ, "user")

    with patch("mlflow_oidc_auth.utils.effective_experiment_permission", side_effect=permission):
        yield TestClient(app)


def _export(*trace_ids: bytes, name: str = "span") -> ExportTraceServiceRequest:
    export = ExportTraceServiceRequest()
    spans = export.resource_spans.add().scope_spans.add().spans
    for trace_id in trace_ids:
        spans.add(trace_id=trace_id, span_id=bytes(7) + b"\x01", name=name, start_time_unix_nano=10**18, end_time_unix_nano=10**18 + 1)
    return export


def _json(export: ExportTraceServiceRequest) -> bytes:
    data = MessageToDict(export)
    for span in data["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        import base64

        for field in ("traceId", "spanId"):
            span[field] = base64.b64decode(span[field]).hex()
    return json.dumps(data).encode()


ENCODINGS = {
    "protobuf": lambda e: (e.SerializeToString(), {"content-type": "application/x-protobuf"}),
    "protobuf, gzip": lambda e: (gzip.compress(e.SerializeToString()), {"content-type": "application/x-protobuf", "content-encoding": "GZIP"}),
    "json": lambda e: (_json(e), {"content-type": "application/json; charset=utf-8"}),
}


def _send(client, experiment_id, export, encoding="protobuf", **headers):
    body, content_headers = ENCODINGS[encoding](export)
    return client.post("/v1/traces", content=body, headers={"x-mlflow-experiment-id": experiment_id, **content_headers, **headers})


@pytest.mark.parametrize("encoding", ENCODINGS)
def test_a_trace_of_an_experiment_the_caller_only_reads_is_not_written(client, experiments, encoding):
    own, readable = experiments
    assert _send(client, readable, _export(EXISTING), **{"x-test-admin": "1"}).status_code == 200
    assert _send(client, own, _export(EXISTING, name="changed"), encoding).status_code == 403
    assert _send(client, own, _export(NEW, EXISTING), encoding).status_code == 403


@pytest.mark.parametrize("encoding", ENCODINGS)
def test_new_traces_and_the_callers_own_are_written(client, experiments, store, encoding):
    own, _ = experiments
    assert _send(client, own, _export(NEW), encoding).status_code == 200
    assert _send(client, own, _export(NEW), encoding).status_code == 200
    assert store.get_trace_info("tr-" + NEW.hex()).experiment_id == own


def test_an_export_that_cannot_be_read_is_not_passed_on(client, experiments):
    headers = {"x-mlflow-experiment-id": experiments[0], "content-type": "application/json"}
    assert client.post("/v1/traces", content=b"{", headers=headers).status_code == 403


def test_a_failed_lookup_refuses_the_export(client, experiments, store):
    with patch.object(store, "batch_get_trace_infos", side_effect=RuntimeError("database is locked")):
        assert _send(client, experiments[0], _export(NEW)).status_code == 403


def test_an_export_over_mlflows_span_limit_is_refused_before_any_lookup(client, experiments, store, monkeypatch):
    from mlflow import environment_variables

    if not hasattr(environment_variables, "MLFLOW_OTLP_MAX_SPANS_PER_REQUEST"):
        pytest.skip("this MLflow has no span limit")
    monkeypatch.setenv("MLFLOW_OTLP_MAX_SPANS_PER_REQUEST", "1")
    with patch.object(store, "batch_get_trace_infos") as lookup:
        assert _send(client, experiments[0], _export(NEW, EXISTING)).status_code == 403
    lookup.assert_not_called()
