"""Every route that reaches an experiment's traces obeys a limit on them (issue #553).

The requests go through MLflow's real routing table and the plugin's own validator lookup. The user has
EDIT on the experiment throughout; only what is allowed on its traces changes.
"""

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import request
from mlflow.server import app as mlflow_app

from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.hooks.before_request import _find_validator, _get_proxy_artifact_validator, _is_proxy_artifact_path
from mlflow_oidc_auth.middleware.fastapi_permission_middleware import _get_otel_validator
from mlflow_oidc_auth.models.permission import PermissionResult
from mlflow_oidc_auth.permissions import EDIT, NO_PERMISSIONS, READ
from mlflow_oidc_auth.validators.gateway import _can_update_usage_experiments
from mlflow_oidc_auth.validators.job_submission import can_submit_job
from mlflow_oidc_auth.validators.model_version import _classify_sources

EXPERIMENT, TRACE, RUN = "7", "tr-1", "a" * 32
FOLDER = f"{EXPERIMENT}/traces/{TRACE}/artifacts"
SCORER = {"experiment_id": EXPERIMENT, "name": "s"}
V2, V3, AJAX2, AJAX3 = "/api/2.0/mlflow/", "/api/3.0/mlflow/", "/ajax-api/2.0/mlflow/", "/ajax-api/3.0/mlflow/"
PROXY = "/api/2.0/mlflow-artifacts/"


def _info(experiment_id=EXPERIMENT):
    return {"trace": {"trace_info": {"trace_id": "tr-new", "trace_location": {"mlflow_experiment": {"experiment_id": experiment_id}}}}}


# (method, path, body): allowed while the traces can be read
READS = [
    ("GET", f"{V2}traces?experiment_ids={EXPERIMENT}", None),
    ("GET", f"{V2}traces/{TRACE}/info", None),
    ("GET", f"{V3}traces/{TRACE}", None),
    ("GET", f"{V3}traces/get?trace_id={TRACE}", None),
    ("GET", f"{V3}traces/batchGet?trace_ids={TRACE}", None),
    ("GET", f"{V3}traces/{TRACE}/assessments/a-1", None),
    ("POST", f"{V3}traces/batchGetInfos", {"trace_ids": [TRACE]}),
    ("POST", f"{V3}traces/search", {"locations": [{"mlflow_experiment": {"experiment_id": EXPERIMENT}}]}),
    ("POST", f"{V3}traces/metrics", {"experiment_ids": [EXPERIMENT]}),
    ("POST", f"{V3}traces/calculate-filter-correlation", {"experiment_ids": [EXPERIMENT]}),
    ("GET", f"{AJAX2}get-trace-artifact?request_id={TRACE}", None),
    ("GET", f"{PROXY}artifacts/{FOLDER}/traces.json", None),
    ("GET", f"{PROXY}artifacts?path={FOLDER}", None),
    ("GET", f"{PROXY}artifacts?path={EXPERIMENT}/traces", None),
    ("GET", f"{PROXY}artifacts/workspaces/w/{FOLDER}/traces.json", None),
    ("GET", f"{PROXY}artifacts?path=workspaces/artifacts/{EXPERIMENT}/traces", None),
    ("GET", f"{PROXY}artifacts/{EXPERIMENT}/deeper/traces/{TRACE}/artifacts/traces.json", None),
    ("GET", f"{PROXY}artifacts/{EXPERIMENT}/x/artifacts/traces/{TRACE}/artifacts/traces.json", None),
    ("GET", f"{PROXY}artifacts/{EXPERIMENT}/TRACES/{TRACE}/artifacts/traces.json", None),
    ("GET", f"{PROXY}artifacts/{EXPERIMENT}/%2574races/{TRACE}/artifacts/traces.json", None),
    ("GET", f"{PROXY}artifacts/{EXPERIMENT}/./traces/{TRACE}/artifacts/traces.json", None),
    ("GET", f"{PROXY}artifacts/{EXPERIMENT}/traces./{TRACE}/artifacts/traces.json", None),
    ("POST", f"{AJAX3}scorer/invoke", {"experiment_id": EXPERIMENT, "serialized_scorer": "{}", "trace_ids": [TRACE]}),
    ("GET", f"{AJAX3}jobs/j-1", None),
]
# allowed only while the traces can be changed
WRITES = [
    ("POST", f"{V2}traces", {"experiment_id": EXPERIMENT}),
    ("PATCH", f"{V2}traces/{TRACE}", {"status": "OK"}),
    ("PATCH", f"{V2}traces/{TRACE}/tags", {"key": "k", "value": "v"}),
    ("DELETE", f"{V2}traces/{TRACE}/tags?key=k", None),
    ("PATCH", f"{V3}traces/{TRACE}/tags", {"key": "k", "value": "v"}),
    ("DELETE", f"{V3}traces/{TRACE}/tags?key=k", None),
    ("POST", f"{V2}traces/link-to-run", {"run_id": RUN, "trace_ids": [TRACE]}),
    ("POST", f"{V2}traces/link-prompts", {"trace_id": TRACE}),
    ("POST", f"{V3}traces", _info()),
    ("POST", f"{V3}traces/{TRACE}/assessments", {"assessment": {}}),
    ("PATCH", f"{V3}traces/{TRACE}/assessments/a-1", {"assessment": {}}),
    ("DELETE", f"{V3}traces/{TRACE}/assessments/a-1", None),
    ("PUT", f"{PROXY}artifacts/{FOLDER}/traces.json", None),
    ("POST", f"{PROXY}mpu/create/{FOLDER}", {"path": "traces.json"}),
    ("POST", f"{AJAX3}scorer/invoke", {"experiment_id": EXPERIMENT, "serialized_scorer": "{}", "trace_ids": [TRACE], "log_assessments": True}),
    ("POST", f"{AJAX3}genai/evaluate/invoke", {"experiment_id": EXPERIMENT, "trace_ids": [TRACE]}),
    ("PUT", f"{AJAX3}scorers/online-config", SCORER),
    ("POST", f"{V3}scorers/register", {**SCORER, "serialized_scorer": "{}"}),
    ("POST", f"{V2}experiments/delete-experiment-tag", {"experiment_id": EXPERIMENT, "key": "mlflow.latestOnlineScoring.trace.checkpoint"}),
    ("POST", f"{V2}experiments/set-experiment-tag", {"experiment_id": EXPERIMENT, "key": "mlflow.latestOnlineScoring.trace.checkpoint", "value": "{}"}),
    ("POST", f"{PROXY}mpu/complete/{FOLDER}", {"path": "traces.json"}),
    ("POST", f"{PROXY}mpu/abort/{FOLDER}", {"path": "traces.json"}),
    ("POST", f"{V2}experiments/set-experiment-tag", {"experiment_id": EXPERIMENT, "key": "mlflow.trace.archiveNow", "value": "1"}),
    ("POST", f"{V2}experiments/set-experiment-tag", {"experiment_id": EXPERIMENT, "key": "mlfl\u00f8w.trace.archiveNow", "value": "1"}),
    ("POST", f"{V2}experiments/set-experiment-tag", {"experiment_id": EXPERIMENT, "key": "MLFLOW.trace.archivalRetention", "value": "1d"}),
]
_served = {rule.rule for rule in mlflow_app.url_map.iter_rules()}
if f"{AJAX3}issues/detect" in _served:  # MLflow 3.19
    WRITES += [
        ("POST", f"{AJAX3}issues/detect", {"experiment_id": EXPERIMENT, "trace_ids": [TRACE], "model": "openai:/m"}),
        ("POST", f"{AJAX3}issues/detect", {"experiment_id": EXPERIMENT, "filter_string": "x", "model": "openai:/m"}),
        ("POST", f"{AJAX3}issues/schedule/state", {"experiment_id": EXPERIMENT}),
    ]
else:
    WRITES.append(("POST", f"{AJAX3}issues/invoke", {"experiment_id": EXPERIMENT, "trace_ids": [TRACE]}))
# experiment routes a trace limit leaves alone
UNAFFECTED = [
    ("GET", f"{V2}experiments/get?experiment_id={EXPERIMENT}", None),
    ("POST", f"{V2}runs/create", {"experiment_id": EXPERIMENT}),
    ("POST", f"{V2}experiments/set-experiment-tag", {"experiment_id": EXPERIMENT, "key": "team", "value": "v"}),
    ("GET", f"{PROXY}artifacts?path={EXPERIMENT}", None),
    ("GET", f"{PROXY}artifacts/{EXPERIMENT}/{RUN}/artifacts/model.pkl", None),
    ("PUT", f"{PROXY}artifacts/{EXPERIMENT}/{RUN}/artifacts/traces/plot.png", None),
]
#: Routes with "trace" in their path that no non-admin reaches, so no level is checked.
ADMIN_ONLY = {"/api/2.0/mlflow/get-online-trace-details", "/api/2.0/mlflow/unified-traces"}
#: DeleteTraces needs DELETE, which only MANAGE has, and MANAGE is never limited.
DELETES = {"/api/2.0/mlflow/traces/delete-traces", "/api/3.0/mlflow/traces/delete-traces"}


@pytest.fixture
def allowed(monkeypatch):
    """``allowed(call, traces)``: whether the route lets a user with EDIT and that trace level through."""
    level = {}

    def resolve(*args, **kwargs):
        return PermissionResult(EDIT, "user", level["traces"])

    store = MagicMock()
    store.get_trace_info.side_effect = lambda trace_id: SimpleNamespace(
        trace_id=trace_id, experiment_id=EXPERIMENT, tags={"mlflow.artifactLocation": f"mlflow-artifacts:/{EXPERIMENT}/traces/{trace_id}/artifacts"}
    )
    store.batch_get_trace_infos.side_effect = lambda ids: [store.get_trace_info(t) for t in ids if t == TRACE]
    store.get_run.return_value = SimpleNamespace(info=SimpleNamespace(experiment_id=EXPERIMENT))
    store.get_experiment.return_value = SimpleNamespace(experiment_id=EXPERIMENT)
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

    existing = store.get_trace_info.side_effect

    def get_trace_info(trace_id):
        if trace_id == "tr-new":
            raise MlflowException("no such trace", RESOURCE_DOES_NOT_EXIST)
        return existing(trace_id)

    store.get_trace_info.side_effect = get_trace_info
    monkeypatch.setattr("mlflow.server.handlers._get_tracking_store", lambda: store)
    for name, module in list(sys.modules.items()):
        if name.startswith("mlflow_oidc_auth") and ".tests" not in name:
            for attr, value in (
                ("effective_experiment_permission", resolve),
                ("effective_scorer_permission", lambda **_: PermissionResult(EDIT, "user")),
                ("_get_tracking_store", lambda: store),
            ):
                if attr in vars(module):
                    monkeypatch.setattr(module, attr, value)
    monkeypatch.setattr(
        "mlflow_oidc_auth.validators.job.get_job", lambda job_id: SimpleNamespace(job_name="invoke_scorer", params=json.dumps({"experiment_id": EXPERIMENT}))
    )

    monkeypatch.setattr(config, "ISSUE_DETECTION_SERVER_CREDENTIALS_ADMIN_ONLY", False)

    def check(call, traces):
        level["traces"] = traces
        method, path, body = call
        with mlflow_app.test_request_context(path, method=method, json=body):
            assert request.url_rule is not None, f"MLflow does not serve {method} {path}"
            proxied = _is_proxy_artifact_path(request.path)
            validator = _get_proxy_artifact_validator(method, request.view_args, request.path) if proxied else _find_validator(request)
            assert validator is not None, f"no validator for {method} {path}"
            return bool(validator("alice@example.com"))

    check.level = level
    return check


def _id(call):
    return f"{call[0]} {call[1]}" if isinstance(call, tuple) else None


@pytest.mark.parametrize("call", READS, ids=_id)
def test_reading_traces_needs_read_on_them(allowed, call):
    assert allowed(call, None)
    assert allowed(call, READ)
    assert not allowed(call, NO_PERMISSIONS)


@pytest.mark.parametrize("call", WRITES, ids=_id)
def test_changing_traces_needs_update_on_them(allowed, call):
    assert allowed(call, None)
    assert not allowed(call, READ)
    assert not allowed(call, NO_PERMISSIONS)


@pytest.mark.parametrize("call", UNAFFECTED, ids=_id)
def test_the_rest_of_the_experiment_is_unaffected(allowed, call):
    assert allowed(call, NO_PERMISSIONS)


def test_every_trace_route_of_mlflow_is_covered_here():
    """An MLflow upgrade that adds a trace route fails this until the route is added above."""
    covered = set()
    for method, path, body in READS + WRITES:
        with mlflow_app.test_request_context(path, method=method, json=body):
            covered.add((method, request.url_rule.rule))
    served = {
        (method, rule.rule)
        for rule in mlflow_app.url_map.iter_rules()
        if "trace" in rule.rule.lower() and rule.rule.startswith("/api/")
        for method in rule.methods - {"HEAD", "OPTIONS"}
    }
    missing = {(m, r) for m, r in served - covered if r not in ADMIN_ONLY | DELETES}
    assert not missing


JOBS = [
    ("invoke_scorer", {"experiment_id": EXPERIMENT, "trace_ids": [TRACE]}),
    ("run_online_trace_scorer", {"experiment_id": EXPERIMENT, "online_scorers": []}),
    ("run_online_session_scorer", {"experiment_id": EXPERIMENT, "online_scorers": []}),
    ("invoke_issue_detection", {"experiment_id": EXPERIMENT, "trace_ids": [], "run_id": RUN}),
    ("invoke_issue_detection", {"experiment_id": EXPERIMENT, "filter_string": "x", "run_id": RUN}),
    ("optimize_prompts", {"experiment_id": EXPERIMENT, "run_id": RUN, "prompt_uri": "prompts:/p/1"}),
    ("invoke_genai_evaluate", {"run_id": RUN, "trace_ids": [TRACE]}),
    ("invoke_genai_evaluate", {"run_id": RUN, "trace_ids": [], "experiment_id": EXPERIMENT}),
]


@pytest.mark.parametrize("name, params", JOBS)
def test_jobs_on_traces_need_update_on_them(allowed, monkeypatch, name, params):
    monkeypatch.setattr("mlflow_oidc_auth.validators.job_submission.can_update_prompt_uri", lambda uri, username: True)
    submitted = []
    for traces in (None, READ, NO_PERMISSIONS):
        allowed.level["traces"] = traces
        submitted.append(can_submit_job({"job_name": name, "params": params}, "alice@example.com"))
    assert submitted == [True, False, False]


def test_the_result_of_a_prompt_optimization_job_is_not_about_traces(allowed, monkeypatch):
    job = SimpleNamespace(job_name="optimize_prompts", params=json.dumps({"experiment_id": EXPERIMENT}))
    monkeypatch.setattr("mlflow_oidc_auth.validators.job.get_job", lambda job_id: job)
    assert allowed(("GET", f"{AJAX3}jobs/j-1", None), NO_PERMISSIONS)


def _ingest(more_headers=()):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    from starlette.requests import Request

    export = ExportTraceServiceRequest()
    export.resource_spans.add().scope_spans.add().spans.add(trace_id=b"\x01" * 16, span_id=b"\x01" * 8, name="s")

    async def receive():
        return {"type": "http.request", "body": export.SerializeToString(), "more_body": False}

    headers = [(b"x-mlflow-experiment-id", EXPERIMENT.encode()), (b"content-type", b"application/x-protobuf"), *more_headers]
    scope = {"type": "http", "method": "POST", "path": "/v1/traces", "query_string": b"", "headers": headers}
    return asyncio.run(_get_otel_validator("/v1/traces")("alice@example.com", Request(scope, receive)))


@pytest.mark.parametrize("traces, expected", [(None, True), (READ, False), (NO_PERMISSIONS, False)])
def test_ingestion_needs_update_on_the_traces(allowed, traces, expected):
    allowed.level["traces"] = traces
    assert _ingest() is expected


@pytest.mark.parametrize("traces, expected", [(None, True), (READ, False), (NO_PERMISSIONS, False)])
def test_a_gateway_endpoint_may_not_log_usage_to_limited_traces(allowed, traces, expected):
    allowed.level["traces"] = traces
    with mlflow_app.test_request_context("/api/3.0/mlflow/gateway/endpoints/create", method="POST", json={"experiment_id": EXPERIMENT}):
        assert _can_update_usage_experiments("alice@example.com") is expected


@pytest.mark.parametrize("traces, expected", [(None, True), (READ, True), (NO_PERMISSIONS, False)])
def test_a_model_version_may_not_be_made_from_hidden_trace_files(allowed, traces, expected):
    allowed.level["traces"] = traces
    containing = [FOLDER, EXPERIMENT, f"{EXPERIMENT}/", f"{EXPERIMENT}/deeper", f"{EXPERIMENT}/x/artifacts", f"workspaces/w/{EXPERIMENT}"]
    containing += [f"{EXPERIMENT}/{RUN}", f"{EXPERIMENT}/%2e", f"{EXPERIMENT}/{RUN}/artifacts/traces/{TRACE}/artifacts"]
    harmless = [
        f"{EXPERIMENT}/{RUN}/artifacts/m",
        f"{EXPERIMENT}/{RUN}/artifacts",
        f"{EXPERIMENT}/models/m-{RUN}/artifacts",
        f"workspaces/w/{EXPERIMENT}/{RUN}/artifacts/m",
    ]
    with mlflow_app.test_request_context("/"):
        for path in containing:
            assert (_classify_sources([f"mlflow-artifacts:/{path}"], "alice@example.com", False) is not None) is expected, path
        for path in harmless:
            assert _classify_sources([f"mlflow-artifacts:/{path}"], "alice@example.com", False) is not None, path


def test_a_link_to_more_traces_than_mlflow_takes_is_refused_unread(allowed):
    assert not allowed(("POST", f"{V2}traces/link-to-run", {"run_id": RUN, "trace_ids": [f"tr-{i}" for i in range(101)]}), None)


@pytest.mark.parametrize("own, other, expected", [(None, None, True), (None, READ, False), (READ, None, False)])
def test_ingestion_checks_the_experiment_of_the_run_it_links_to(allowed, monkeypatch, own, other, expected):
    levels = {EXPERIMENT: own, "8": other}
    for module in ("mlflow_oidc_auth.utils", "mlflow_oidc_auth.validators._referenced"):
        monkeypatch.setattr(f"{module}.effective_experiment_permission", lambda e, u: PermissionResult(EDIT, "user", levels[str(e)]))
    monkeypatch.setattr("mlflow_oidc_auth.validators._referenced.get_run_experiment_id", lambda store, run_id: "8")
    assert _ingest([(b"x-mlflow-run-id", RUN.encode())]) is expected


@pytest.mark.parametrize(
    "name, traces, expected",
    [
        ("invoke_scorer", None, 1),
        ("invoke_scorer", READ, 1),
        ("a_job_mlflow_adds_later", NO_PERMISSIONS, 0),
        ("invoke_scorer", NO_PERMISSIONS, 0),
        ("optimize_prompts", NO_PERMISSIONS, 1),
    ],
)
def test_a_job_creator_loses_results_about_hidden_traces(allowed, monkeypatch, name, traces, expected):
    from mlflow_oidc_auth.middleware import fastapi_permission_middleware as middleware

    allowed.level["traces"] = traces
    params = {"experiment_id": EXPERIMENT}
    job = SimpleNamespace(creator="alice@example.com", job_name=name, params=json.dumps(params))
    monkeypatch.setattr("mlflow.server.jobs.get_job", lambda job_id: job)
    request = SimpleNamespace(method="GET")
    assert asyncio.run(middleware._get_job_validator("/ajax-api/3.0/jobs/j-1")("alice@example.com", request)) is bool(expected)
    cancel = SimpleNamespace(method="PATCH")
    assert asyncio.run(middleware._get_job_validator("/ajax-api/3.0/jobs/cancel/j-1")("alice@example.com", cancel)) is True
    body = json.dumps({"jobs": [{"job_id": "j-1", "creator": "alice@example.com", "job_name": name, "params": params}]}).encode()
    assert len(json.loads(middleware._filter_job_search_response("alice@example.com", body))["jobs"]) == expected


def test_a_malformed_trace_id_is_refused(allowed):
    assert not allowed(("POST", f"{V2}traces/link-to-run", {"run_id": RUN, "trace_ids": [["x"]]}), None)


def test_a_trace_that_does_not_exist_can_be_linked(allowed):
    call = ("POST", f"{V2}traces/link-to-run", {"run_id": RUN, "trace_ids": ["tr-new"]})
    assert allowed(call, None)
    assert not allowed(call, READ)
