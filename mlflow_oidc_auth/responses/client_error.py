from flask import Response, jsonify, make_response
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE, PERMISSION_DENIED, UNAUTHENTICATED, ErrorCode


def make_auth_required_response() -> Response:
    return _json_error(401, UNAUTHENTICATED, {"message": "Authentication required"})


def make_forbidden_response(msg=None) -> Response:
    return _json_error(403, PERMISSION_DENIED, {"message": "Permission denied"} if msg is None else msg)


def make_bad_request_response(msg=None) -> Response:
    return _json_error(400, INVALID_PARAMETER_VALUE, {"message": "Bad request"} if msg is None else msg)


def make_basic_auth_response() -> Response:
    response = make_response("You are not authenticated. Please see documentation for details" "https://github.com/mlflow-oidc/mlflow-oidc-auth")
    response.status_code = 401
    response.headers["WWW-Authenticate"] = 'Basic realm="mlflow"'
    return response


def _json_error(status_code: int, error_code: int, msg) -> Response:
    # The MLflow client reads ``error_code`` from a JSON error body and falls back to INTERNAL_ERROR (HTTP 500) without one.
    body = {"error_code": ErrorCode.Name(error_code), **msg} if isinstance(msg, dict) else msg
    response = make_response(jsonify(body))
    response.status_code = status_code
    return response
