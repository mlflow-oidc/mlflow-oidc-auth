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
    AFTER_REQUEST_HANDLERS,
    GATEWAY_PROXY_PATH,
    _filter_gateway_proxy_listing,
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


def test_handler_is_bound_to_the_route_mlflow_registers():
    assert GATEWAY_PROXY_PATH == "/ajax-api/2.0/mlflow/gateway-proxy"
    assert GATEWAY_PROXY_PATH in {str(rule) for rule in mlflow_app.url_map.iter_rules()}
    assert AFTER_REQUEST_HANDLERS[(GATEWAY_PROXY_PATH, "GET")] is _filter_gateway_proxy_listing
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


def test_an_error_response_is_left_alone(scoped_grants_store):
    error = {"error_code": "INVALID_PARAMETER_VALUE", "message": "bad"}
    assert _run_hook(error, status=400).get_json() == error
