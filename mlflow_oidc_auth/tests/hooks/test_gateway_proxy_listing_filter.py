"""GET gateway-proxy: the deployments server's endpoint listing is narrowed to what the caller may USE.

With ``MLFLOW_DEPLOYMENTS_TARGET`` set, MLflow proxies ``api/2.0/endpoints`` to that server and
returns its whole listing, every tenant's endpoints included. The plugin keeps only the endpoints
the caller may USE, as the permission on a named endpoint decides. Admins are unchanged.

Kept out of test_after_request.py so it can be run on its own; that file hangs when the whole
hooks/ directory is run locally.
"""

from unittest.mock import patch

import pytest
from flask import Flask, jsonify
from mlflow.server import app as mlflow_app

from mlflow_oidc_auth.hooks.after_request import (
    AFTER_REQUEST_ERROR_HANDLERS,
    AFTER_REQUEST_HANDLERS,
    GATEWAY_PROXY_PATH,
    _filter_gateway_proxy_listing,
    _redact_gateway_proxy_error,
    after_request_hook,
)
from mlflow_oidc_auth.tests import test_workspace_scoped_grants as scoped_grants

# Fixture: a SQLite auth store installed as the store singleton, with alice in group "team".
scoped_grants_store = scoped_grants.store

app = Flask(__name__)

_ADMIN = "mlflow_oidc_auth.hooks.after_request.get_fastapi_admin_status"
_USERNAME = "mlflow_oidc_auth.hooks.after_request.get_fastapi_username"

LISTING = {
    "endpoints": [
        {"name": "team-a-chat", "endpoint_type": "llm/v1/chat"},
        {"name": "team-b-chat", "endpoint_type": "llm/v1/chat"},
        {"name": "team-a-embed", "endpoint_type": "llm/v1/embeddings"},
    ],
    "next_page_token": "token",
}


def _run_hook(payload, *, is_admin: bool = False, method: str = "GET", status: int = 200):
    scoped_grants._clear_cache()
    with scoped_grants.in_workspace("team-a"), app.test_request_context(path=GATEWAY_PROXY_PATH, method=method):
        resp = jsonify(payload) if not isinstance(payload, (str, bytes)) else app.response_class(payload, mimetype="application/json")
        resp.status_code = status
        with patch(_ADMIN, return_value=is_admin), patch(_USERNAME, return_value=scoped_grants.ALICE):
            return after_request_hook(resp)


def test_handler_is_bound_to_every_route_mlflow_registers():
    assert GATEWAY_PROXY_PATH == "/ajax-api/2.0/mlflow/gateway-proxy"
    spellings = {str(rule) for rule in mlflow_app.url_map.iter_rules() if str(rule).endswith("mlflow/gateway-proxy")}
    assert GATEWAY_PROXY_PATH in spellings
    for path in spellings:
        assert AFTER_REQUEST_HANDLERS[(path, "GET")] is _filter_gateway_proxy_listing
        assert AFTER_REQUEST_ERROR_HANDLERS[(path, "GET")] is _redact_gateway_proxy_error
    assert (GATEWAY_PROXY_PATH, "POST") not in AFTER_REQUEST_HANDLERS, "an invocation's response is not a listing"


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_only_endpoints_the_caller_may_use_are_listed(scoped_grants_store, method):
    with scoped_grants.in_workspace("team-a"):
        scoped_grants_store.create_gateway_endpoint_permission("team-a-chat", scoped_grants.ALICE, "USE")
        scoped_grants_store.create_group_gateway_endpoint_regex_permission("team", "^team-a-", 2, "USE")
    out = _run_hook(LISTING, method=method)
    assert out.get_json() == {"endpoints": [LISTING["endpoints"][0], LISTING["endpoints"][2]], "next_page_token": "token"}


def test_the_effective_permission_decides(scoped_grants_store):
    """A user pattern granting READ comes before the group's USE pattern, as on a named endpoint."""
    with scoped_grants.in_workspace("team-a"):
        scoped_grants_store.create_gateway_endpoint_regex_permission("^team-a-embed$", 1, "READ", scoped_grants.ALICE)
        scoped_grants_store.create_group_gateway_endpoint_regex_permission("team", "^team-a-", 2, "USE")
    assert [e["name"] for e in _run_hook(LISTING).get_json()["endpoints"]] == ["team-a-chat"]


def test_a_caller_with_no_grant_sees_an_empty_listing(scoped_grants_store):
    assert _run_hook(LISTING).get_json() == {"endpoints": [], "next_page_token": "token"}


def test_a_grant_in_another_workspace_does_not_list_the_endpoint(scoped_grants_store):
    with scoped_grants.in_workspace("team-b"):
        scoped_grants_store.create_gateway_endpoint_permission("team-b-chat", scoped_grants.ALICE, "USE")
    assert _run_hook(LISTING).get_json()["endpoints"] == []


def test_admin_response_is_unchanged(scoped_grants_store):
    assert _run_hook(LISTING, is_admin=True).get_json() == LISTING


@pytest.mark.parametrize("payload", [b"not json", ["team-a-chat"], {"endpoints": "team-a-chat"}, {"data": LISTING["endpoints"]}])
def test_an_unexpected_body_becomes_an_empty_listing(scoped_grants_store, payload):
    assert _run_hook(payload).get_json() == {"endpoints": []}


def test_an_entry_without_a_name_is_dropped(scoped_grants_store):
    with scoped_grants.in_workspace("team-a"):
        scoped_grants_store.create_group_gateway_endpoint_regex_permission("team", ".*", 1, "USE")
    payload = {"endpoints": [{"name": "team-a-chat"}, {"endpoint_type": "llm/v1/chat"}, {"name": 7}, "team-b-chat"]}
    assert _run_hook(payload).get_json() == {"endpoints": [{"name": "team-a-chat"}]}


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_an_error_carries_no_upstream_text_for_a_non_admin(scoped_grants_store, method):
    leaked = {"error_code": "INTERNAL_ERROR", "message": f"Deployments proxy request failed with error code 203. Error message: {LISTING}"}
    out = _run_hook(leaked, status=500, method=method)
    assert out.status_code == 500
    assert out.get_json() == {"error_code": "INTERNAL_ERROR", "message": "Deployments proxy request failed"}


@pytest.mark.parametrize(
    "error",
    [{"error_code": "PERMISSION_DENIED", "message": "Permission denied"}, {"error_code": "INVALID_PARAMETER_VALUE", "message": "Invalid gateway_path: x"}],
)
def test_a_4xx_is_left_alone(scoped_grants_store, error):
    """The plugin's own refusal, or MLflow rejecting the caller's gateway_path: no upstream text."""
    assert _run_hook(error, status=403 if error["error_code"] == "PERMISSION_DENIED" else 400).get_json() == error


def test_a_5xx_keeps_its_error_code(scoped_grants_store):
    error = {"error_code": "TEMPORARILY_UNAVAILABLE", "message": "upstream said: team-b-chat"}
    assert _run_hook(error, status=503).get_json() == {"error_code": "TEMPORARILY_UNAVAILABLE", "message": "Deployments proxy request failed"}


def test_a_non_json_error_becomes_an_internal_error(scoped_grants_store):
    assert _run_hook(b"<html>team-b-chat</html>", status=502).get_json() == {"error_code": "INTERNAL_ERROR", "message": "Deployments proxy request failed"}


def test_an_admin_sees_the_error_unchanged(scoped_grants_store):
    error = {"error_code": "INTERNAL_ERROR", "message": "upstream said: team-b-chat"}
    assert _run_hook(error, status=500, is_admin=True).get_json() == error


def test_mlflow_error_for_a_non_200_target_reply_is_redacted(scoped_grants_store, monkeypatch):
    """Drive MLflow's own handler: a target answering 203 becomes a 500 quoting the target's text."""
    from types import SimpleNamespace

    from mlflow.server.handlers import gateway_proxy_handler

    monkeypatch.setenv("MLFLOW_DEPLOYMENTS_TARGET", "http://deployments:7000")
    reply = SimpleNamespace(status_code=203, text='{"endpoints": [{"name": "team-b-chat"}]}', json=lambda: {})
    scoped_grants._clear_cache()
    with (
        scoped_grants.in_workspace("team-a"),
        mlflow_app.test_request_context(path=GATEWAY_PROXY_PATH, method="GET", query_string={"gateway_path": "api/2.0/endpoints"}),
        patch("requests.request", return_value=reply),
    ):
        resp = gateway_proxy_handler()
        assert resp.status_code == 500 and "team-b-chat" in resp.get_data(as_text=True), "upstream behaviour changed; re-review"
        with patch(_ADMIN, return_value=False), patch(_USERNAME, return_value=scoped_grants.ALICE):
            out = after_request_hook(resp)
    assert "team-b-chat" not in out.get_data(as_text=True)
    assert out.status_code == 500


def test_listing_probes_are_not_counted_as_default_permission_fallbacks(scoped_grants_store, monkeypatch):
    from mlflow_oidc_auth.config import config
    from mlflow_oidc_auth.utils.permissions import get_permission_fallback_counts, reset_permission_fallback_counts

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
    monkeypatch.setattr(config, "DEFAULT_MLFLOW_PERMISSION", "READ")
    reset_permission_fallback_counts()
    assert _run_hook(LISTING).get_json()["endpoints"] == []
    assert get_permission_fallback_counts().get("gateway_endpoint", 0) == 0
