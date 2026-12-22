from flask import Response, jsonify, make_response
from mlflow.protos.databricks_pb2 import INTERNAL_ERROR, INVALID_PARAMETER_VALUE, PERMISSION_DENIED, TEMPORARILY_UNAVAILABLE, UNAUTHENTICATED, ErrorCode


def make_auth_required_response() -> Response:
    return _json_error(401, UNAUTHENTICATED, None, "Authentication required")


def make_forbidden_response(msg=None) -> Response:
    return _json_error(403, PERMISSION_DENIED, msg, "Permission denied")


def make_bad_request_response(msg=None) -> Response:
    return _json_error(400, INVALID_PARAMETER_VALUE, msg, "Bad request")


def make_basic_auth_response() -> Response:
    response = _json_error(401, UNAUTHENTICATED, None, "Authentication required. See https://github.com/mlflow-oidc/mlflow-oidc-auth")
    response.headers["WWW-Authenticate"] = 'Basic realm="mlflow"'
    return response


#: What a caller is told when its bearer token could not be judged (the key fetch is failing, slow or
#: saturated). Retryable, unlike a 401: the token may be perfectly good.
AUTH_UNAVAILABLE_MESSAGE = "Authentication temporarily unavailable. Please retry."
AUTH_UNAVAILABLE_RETRY_AFTER_SECONDS = 5


def auth_unavailable_body() -> dict:
    """The 503 body for a bearer token that could not be judged: MLflow's shape plus FastAPI's ``detail``.

    Returns:
        ``{"error_code": "TEMPORARILY_UNAVAILABLE", "message": ..., "detail": ...}``.
    """
    return {**mlflow_error_body(TEMPORARILY_UNAVAILABLE, AUTH_UNAVAILABLE_MESSAGE), "detail": AUTH_UNAVAILABLE_MESSAGE}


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


def fail_closed_body(message: str) -> dict:
    """The body of a 500 sent in place of a response the plugin could not check.

    MLflow's error shape with ``INTERNAL_ERROR``, plus FastAPI's ``detail`` key for clients that read it.

    Parameters:
        message: What failed; never the exception's text, which can carry resource names.

    Returns:
        ``{"error_code": "INTERNAL_ERROR", "message": message, "detail": message}``.
    """
    return {**mlflow_error_body(INTERNAL_ERROR, message), "detail": message}


def _json_error(status_code: int, error_code: int, msg, default_message: str) -> Response:
    """A JSON error response whose ``error_code`` always matches ``status_code``.

    Parameters:
        status_code: The HTTP status.
        error_code: The ``databricks_pb2`` code for that status. It wins over one in ``msg``, so the
            body never names a different status than the response.
        msg: The caller's body: a dict merged over the default, a string used as the message, any
            other value kept as ``details``, or None for the default alone.
        default_message: The message when ``msg`` carries none.

    Returns:
        The Flask response.
    """
    if msg is None:
        extra = {}
    elif isinstance(msg, dict):
        extra = msg
    elif isinstance(msg, str):
        extra = {"message": msg}
    else:
        extra = {"details": msg}
    body = {**mlflow_error_body(error_code, default_message), **extra}
    body["error_code"] = ErrorCode.Name(error_code)
    response = make_response(jsonify(body))
    response.status_code = status_code
    return response
