from __future__ import annotations

import re
from typing import Sequence

from flask import request
from mlflow.environment_variables import MLFLOW_DEPLOYMENTS_TARGET
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE
from mlflow.server.handlers import _get_tracking_store

from mlflow_oidc_auth.utils import all_source_values, effective_experiment_permission, get_request_param_values, get_run_experiment_id


def validate_can_read_metric_history_bulk(username: str, run_ids: Sequence[str] | None = None) -> bool:
    """Validate READ permission for the legacy bulk metric-history endpoint.

    The endpoint accepts one or more run ids (query param repeated as `run_id`).
    Run permissions inherit from their parent experiment, so this checks
    READ permission on each run's experiment.

    Args:
        username: Authenticated username.
        run_ids: Optional explicit run ids (primarily for unit tests). When not provided,
            extracts `run_id` query params from the Flask request.

    Returns:
        True if the user has READ permission for all referenced runs.
    """

    if run_ids is None:
        run_ids = request.args.to_dict(flat=False).get("run_id", [])

    if not run_ids:
        raise MlflowException(
            "GetMetricHistoryBulk request must specify at least one run_id.",
            INVALID_PARAMETER_VALUE,
        )

    tracking_store = _get_tracking_store()
    for run_id in run_ids:
        experiment_id = get_run_experiment_id(tracking_store, run_id)
        if not effective_experiment_permission(experiment_id, username).permission.can_read:
            return False
    return True


def validate_can_search_datasets(username: str) -> bool:
    """Validate READ permission for dataset search.

    This endpoint expects `experiment_ids` (POST json or query params).

    Args:
        username: Authenticated username.

    Returns:
        True if the user has READ permission for all requested experiments.
    """

    # Every id in the query string AND the body, under either proto spelling — MLflow
    # proto-parses the body of this POST, and the union means a query string cannot
    # carry an id the check skips (issue #285).
    experiment_ids = all_source_values("experiment_ids")

    if not experiment_ids:
        raise MlflowException(
            "SearchDatasets request must specify at least one experiment_id.",
            INVALID_PARAMETER_VALUE,
        )

    for experiment_id in experiment_ids:
        if not effective_experiment_permission(experiment_id, username).permission.can_read:
            return False
    return True


def validate_can_create_promptlab_run(username: str) -> bool:
    """Validate UPDATE permission for promptlab run creation.

    The request must include `experiment_id`.

    Args:
        username: Authenticated username.

    Returns:
        True if the user can UPDATE the target experiment.
    """

    try:
        experiment_ids = get_request_param_values("experiment_id")
    except MlflowException as e:
        # Normalize the error message to keep this validator stable.
        raise MlflowException(
            "CreatePromptlabRun request must specify experiment_id.",
            INVALID_PARAMETER_VALUE,
        ) from e

    return all(effective_experiment_permission(e, username).permission.can_update for e in experiment_ids)


def validate_can_create_gateway(username: str) -> bool:
    """Validate gateway create requests.

    Gateway creation is allowed for any authenticated (non-admin) user. This
    mirrors the UX for other resource creation endpoints where creators are
    granted MANAGE post-creation in an after-request handler.
    """

    # We intentionally allow authenticated users to create gateways. The
    # after-request hook will grant MANAGE permissions to the creator.
    return True


def _endpoint_from_gateway_path(gateway_path) -> str | None:
    """The endpoint name in ``gateway/{name}/invocations``, or None for any other shape."""
    if not gateway_path:
        return None
    match = re.fullmatch(r"gateway/([^/]+)/invocations", str(gateway_path).strip("/"))
    return match.group(1) if match else None


def _may_use_any_gateway_endpoint(username: str, *, include_granted_names: bool) -> bool:
    """Whether the caller may USE at least one gateway endpoint (issue #496).

    The permission counted is the effective one, as on a named endpoint: user, group, regex and
    group-regex grants, the workspace permission and the default permission. The candidates are
    the endpoints in the tracking store, those the caller holds a grant on first. Probes are not
    counted as default-permission fallbacks: the caller named none of these endpoints.

    Parameters:
        username: The caller.
        include_granted_names: Also count endpoint names the caller or one of the caller's groups
            holds a grant on that are not in the tracking store. Only for the gateway-proxy listing
            with a deployments target set, whose endpoints live on that server; a grant left behind
            by a deleted endpoint then counts too.

    Returns:
        True when one of the candidates allows USE.
    """
    from mlflow_oidc_auth.utils.grant_context import GATEWAY_ENDPOINT, load_grant_context, resolve

    ctx = load_grant_context(username, bulk=True)
    direct = ctx.direct(GATEWAY_ENDPOINT)
    granted = dict.fromkeys(str(name) for name in (*direct.user, *direct.group))

    def can_use(name: str) -> bool:
        return resolve(ctx, GATEWAY_ENDPOINT, name, record_fallback=False).permission.can_use

    # Granted names are resolved in memory, so they are tried before the tracking store is read.
    if include_granted_names and any(can_use(name) for name in granted):
        return True
    existing = dict.fromkeys(str(endpoint.name) for endpoint in _get_tracking_store().list_gateway_endpoints())
    return any(can_use(name) for name in sorted(existing, key=lambda name: name not in granted))


def validate_can_use_any_gateway_endpoint(username: str) -> bool:
    """Allow a caller who may USE at least one of the tracking store's gateway endpoints.

    Gates the gateway discovery routes (supported providers and models). They name no endpoint:
    MLflow's handlers read only ``provider``, never ``gateway_path``, so there is no named
    endpoint to authorize instead. See :func:`_may_use_any_gateway_endpoint`.

    Parameters:
        username: The caller.

    Returns:
        True when the caller may USE an existing gateway endpoint.
    """
    return _may_use_any_gateway_endpoint(username, include_granted_names=False)


def validate_gateway_proxy(username: str) -> bool:
    """Validate gateway proxy requests.

    Extracts the endpoint MLflow proxies to and requires USE on it for a GET and UPDATE
    for a POST. A GET that names no endpoint (the listing) needs USE on any endpoint; a
    POST that names none is refused.
    A GET is allowed without any check when no deployments target is set: MLflow then
    answers every request itself with an empty endpoint list, before it reads
    ``gateway_path`` or proxies anything (issue #496). A POST is still checked.
    """

    from mlflow_oidc_auth.utils.permissions import can_use_gateway_endpoint, can_update_gateway_endpoint

    def _extract_gateway_name():
        """The endpoint MLflow will actually proxy to, or None.

        Mirrors ``gateway_proxy_handler`` exactly (issue #288). MLflow reads::

            args = request.args if request.method == "GET" else request.json
            gateway_path = args.get("gateway_path")

        so ``gateway_path`` is the ONLY field it consults, and the query string is
        ignored on a POST. The previous scan searched gateway_name/gateway/name/target
        before gateway_path, across query args *then* body, and diverged from that in
        two independent ways: a POST carrying ``?name=<own>`` authorized the caller's
        own endpoint while MLflow proxied to the body's ``gateway_path``; and a body
        carrying both ``gateway_name`` and ``gateway_path`` authorized the former while
        MLflow used the latter. Either one is a cross-tenant invocation of another
        tenant's model endpoint.

        MLflow then enforces the shape via ``_validate_gateway_path``: a POST path must
        be ``gateway/{name}/invocations``, and a GET path must be exactly
        ``api/2.0/endpoints`` (a list, which names no endpoint). So the endpoint name is
        the middle segment on POST and absent by construction on GET.
        """
        if request.method == "GET":
            args = request.args
        else:
            # A truthy non-dict body (a JSON array, string or number) would make .get
            # raise AttributeError, and catch_mlflow_exception only catches
            # MlflowException — so the hook would 500 instead of denying.
            body = request.get_json(silent=True)
            args = body if isinstance(body, dict) else {}
        return _endpoint_from_gateway_path(args.get("gateway_path"))

    if request.method == "GET" and not MLFLOW_DEPLOYMENTS_TARGET.get():
        # Without a deployments target MLflow's gateway_proxy_handler returns
        # {"endpoints": []} before it validates gateway_path or proxies anything, so no
        # value in the request reaches an endpoint (issue #496). The MLflow UI requests the
        # listing on every runs page. tests/validators/test_stuff.py pins that handler
        # behaviour, so an MLflow release that changes it fails the suite.
        return True

    gateway_name = _extract_gateway_name()
    check = can_use_gateway_endpoint if request.method == "GET" else can_update_gateway_endpoint

    # Map HTTP method to required capability
    if request.method == "GET":
        # USE. A GET is the endpoint listing: _validate_gateway_path requires the path to
        # be exactly "api/2.0/endpoints", so it names no single endpoint and the
        # any-endpoint check below is the gate. Note the proxied listing itself is NOT
        # filtered per-tenant — gateway-proxy is a plain Flask route, so it has no
        # AFTER_REQUEST_HANDLERS entry (that map is built from proto endpoints only).
        # That exposure is pre-existing and tracked separately.
        if gateway_name:
            allowed = check(str(gateway_name), username)
        else:
            # The target's endpoints are not in the tracking store, so granted names count too.
            allowed = _may_use_any_gateway_endpoint(username, include_granted_names=True)
    elif gateway_name:
        # POST -> UPDATE required
        allowed = check(str(gateway_name), username)
    else:
        # No resolvable endpoint on a mutating proxy call. Previously this fell through
        # to "does the user hold UPDATE on ANY endpoint", which let a caller with one
        # endpoint of their own invoke a path naming somebody else's. MLflow rejects a
        # missing or malformed gateway_path with 400 anyway, so refuse instead.
        #
        # This branch is reachable ONLY for gateway-proxy itself. Every other route that
        # used to share this validator now has its own — see validate_can_invoke_scorer and
        # validate_can_use_any_gateway_endpoint.
        return False
    if not allowed:
        return False

    # Union rule (issues #285, #288): any gateway_path the request carries in a source
    # MLflow ignores — the query string of a POST, a body on a GET, a repeated query
    # parameter — must also be authorized. Mirroring the handler picks the endpoint
    # MLflow proxies to; the union means a wrong guess about which one cannot allow.
    other_names = dict.fromkeys(
        name for name in (_endpoint_from_gateway_path(path) for path in all_source_values("gateway_path")) if name and name != gateway_name
    )
    return all(check(str(name), username) for name in other_names)


def validate_can_invoke_scorer(username: str) -> bool:
    """Authorize POST /mlflow/scorer/invoke on the experiment MLflow will act on.

    This route was previously gated by ``validate_gateway_proxy``, which is wrong on its
    face: MLflow's ``_invoke_scorer_handler`` reads ``experiment_id``,
    ``serialized_scorer``, ``trace_ids`` and ``log_assessments`` from the JSON body and
    never touches a gateway endpoint at all. Sharing the gateway validator meant the
    check was "does the caller hold UPDATE on some unrelated gateway endpoint" — and
    when that validator was tightened for #288 it began denying the route outright,
    because a scorer body has no ``gateway_path`` to resolve.

    The permission required mirrors what MLflow will actually do: the handler writes
    assessments into the experiment only when ``log_assessments`` is set, so that flag
    selects UPDATE versus READ. The flag is caller-controlled, which is fine — it
    controls MLflow's behaviour identically, so the two stay in step, which is the whole
    point of this PR.
    """
    body = request.get_json(silent=True)
    args = body if isinstance(body, dict) else {}
    experiment_id = args.get("experiment_id")
    if not experiment_id:
        # MLflow raises INVALID_PARAMETER_VALUE for a missing experiment_id, and an
        # unresolvable resource must never mean allow.
        return False
    # The body's experiment is the one MLflow acts on; any other experiment_id the
    # request carries (query string, the camelCase spelling) is authorized too.
    experiment_ids = list(dict.fromkeys([str(experiment_id), *(str(e) for e in all_source_values("experiment_id"))]))
    needs_update = bool(args.get("log_assessments", False))
    for eid in experiment_ids:
        permission = effective_experiment_permission(eid, username).permission
        if not (permission.can_update if needs_update else permission.can_read):
            return False
    return True
