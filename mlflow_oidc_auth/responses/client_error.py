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


def mlflow_error_body(error_code: int, message: str) -> dict:
    """An error body in MLflow's REST shape, which its client turns into the matching HTTP status.

    The MLflow client reads ``error_code`` from a JSON error body and falls back to
    ``INTERNAL_ERROR`` (HTTP 500) without one, so a refusal without it looks like a server failure.

    Parameters:
        error_code: An ``mlflow.protos.databricks_pb2`` error code, such as ``PERMISSION_DENIED``.
        message: The human-readable message.

    Returns:
        ``{"error_code": <name>, "message": message}``.
    """
    return {"error_code": ErrorCode.Name(error_code), "message": message}


def _json_error(status_code: int, error_code: int, msg) -> Response:
    # A non-dict message is wrapped, so the body always carries error_code.
    body = msg if isinstance(msg, dict) else {"message": str(msg)}
    response = make_response(jsonify({"error_code": ErrorCode.Name(error_code), **body}))
    response.status_code = status_code
    return response
