"""Batch permission resolution for the FastAPI routers.

Thin wrappers over :mod:`mlflow_oidc_auth.utils.grant_context` (issue #460), the one resolver the
single-resource checks and the MLflow list filters use too. A batch loads the user's grants once
per resource type — a fixed number of statements however many resources it resolves — and decides
each resource in memory, with the same source order, ``NO_PERMISSIONS`` handling and workspace
fallback as every other path. That includes the experiment-in-request-workspace check, from the
experiment entity's own ``workspace`` where the caller passes entities.

The workspace fallback applies in the workspace the request names (``X-MLFLOW-WORKSPACE``, or
``MLFLOW_WORKSPACE`` when MLflow serves the request from it), exactly as the single checks decide it
(issue #480). A header-less request gets no workspace fallback, whatever workspace MLflow serves it
from. Instead, the lists of such a request (experiments, models, prompts and the gateway resources) are:

* held to what MLflow's own search of the workspace it serves them from allows, for what only
  ``DEFAULT_MLFLOW_PERMISSION`` decides: hidden without ``READ`` on that workspace, else capped at
  the caller's permission there (the lower of the two), so they are never wider than before. A caller's explicit grant (user, group, pattern) is
  not touched: resource grants are decided before the workspace fallback, and the single check
  allows them. With a raised default these lists are therefore intentionally narrower than the
  single check, which a direct action would allow. For rows of the served workspace they show no
  more than the header-less single check allows;
* for an experiment entity of another workspace, gated on ``READ`` of that workspace too and
  judged there as before: by its grants (that workspace's patterns) and the caller's permission on
  it. The header-less single check cannot reach such an entity (MLflow serves the default
  workspace); its follow-up action succeeds when sent with that workspace's header.
"""

from typing import Any, Callable, Dict, List, Optional, Tuple

from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.models import PermissionResult
from mlflow_oidc_auth.permissions import NO_PERMISSIONS, intersect_permissions
from mlflow_oidc_auth.utils.grant_context import (
    EXPERIMENT,
    GATEWAY_ENDPOINT,
    GATEWAY_MODEL_DEFINITION,
    GATEWAY_SECRET,
    PROMPT,
    REGISTERED_MODEL,
    GrantContext,
    experiment_in_request_workspace,
    grants_read,
    is_not_found,
    load_grant_context,
    resolve,
)

logger = get_logger()

#: What a list of a header-less request gets for every experiment, model and prompt when the caller
#: cannot read the workspace MLflow serves it from (see ``GrantContext.served_scope_denied``).
_SCOPE_DENIED = PermissionResult(NO_PERMISSIONS, "workspace-deny")


def gate_header_less(ctx: GrantContext, result: PermissionResult, in_served_workspace: Optional[Callable[[], bool]] = None) -> PermissionResult:
    """``result`` of a header-less list, held to what MLflow's search of the served workspace allows.

    Only a ``fallback`` result (the global default decided) is touched; an explicit grant of the
    caller stands, as the single check allows it. The resource is hidden when the caller cannot
    read the served workspace (``GrantContext.served_scope_denied``) or, for an experiment whose
    entity names no workspace, when MLflow does not find it there. Otherwise the caller gets the
    lower of the global default and their permission on that workspace: never wider than before.
    A list of a header-less request resolves many resources the caller did not name, so its
    fallbacks do not count toward the default-permission fallback counters and warnings (single
    checks do). With workspaces off, or a request naming a workspace, lists count as before.

    Parameters:
        ctx: The caller's grant context.
        result: The resolved permission of one listed resource.
        in_served_workspace: For an experiment whose entity names no workspace, asks whether MLflow
            finds it in the served workspace.

    Returns:
        ``result``, a capped copy of it, or a ``workspace-deny`` result.
    """
    if result.kind != "fallback" or not ctx.names_no_workspace:
        return result
    if not result.permission.can_read:
        return result  # a default that denies stays denied: no lookup needed
    if ctx.served_scope_denied() or (in_served_workspace is not None and not in_served_workspace()):
        return _SCOPE_DENIED
    served = ctx.served_workspace_permission()
    # The weaker by capability (``priority`` is a resolution order, not a capability order).
    capped = intersect_permissions([result.permission, served])
    if capped.name != result.permission.name:
        return PermissionResult(capped, "workspace")
    return result


def build_user_permission_context(username: str) -> GrantContext:
    """A bulk grant context for ``username`` for one batch.

    Grants are read lazily, once per resource type, so on databases whose ``=`` compares names
    exactly a batch costs a fixed number of statements regardless of the number of resources.
    Elsewhere direct grants are looked up per resource in SQL (see ``grant_context``).

    The workspace fallback applies in the workspace the request names, exactly as the single-resource
    checks decide it (``load_grant_context``'s default): a header-less request gets no workspace
    fallback, and so the global default, not the provider's default workspace.

    Parameters:
        username: The username to build context for.

    Returns:
        The grant context.
    """
    return load_grant_context(username, bulk=True)


def resolve_experiment_permission_from_context(
    ctx: GrantContext,
    experiment_id: str,
    experiment_name: Optional[str] = None,
    experiment_workspace: Optional[str] = None,
) -> PermissionResult:
    """Resolve experiment permission against a grant context.

    Parameters:
        ctx: The user's grant context.
        experiment_id: The experiment ID to resolve permission for.
        experiment_name: The experiment name for pattern matching; looked up when omitted.
        experiment_workspace: The experiment's workspace, from its entity. Omitted, the workspace
            fallback asks MLflow whether the experiment is in the request's workspace.

    Returns:
        PermissionResult with the resolved permission.
    """
    result = resolve(ctx, EXPERIMENT, experiment_id, name=experiment_name, resource_workspace=experiment_workspace, record_fallback=not ctx.names_no_workspace)
    if experiment_workspace is not None or not ctx.names_no_workspace:
        return gate_header_less(ctx, result)
    # No entity to say where the experiment lives: ask MLflow (once per id), as the workspace fallback always did.
    return gate_header_less(ctx, result, lambda: ctx.experiment_in_served_workspace(experiment_id, experiment_in_request_workspace))


def resolve_model_permission_from_context(ctx: GrantContext, model_name: str) -> PermissionResult:
    """Resolve registered model permission against a grant context.

    Parameters:
        ctx: The user's grant context.
        model_name: The model name to resolve permission for.

    Returns:
        PermissionResult with the resolved permission.
    """
    return gate_header_less(ctx, resolve(ctx, REGISTERED_MODEL, model_name, record_fallback=not ctx.names_no_workspace))


def resolve_prompt_permission_from_context(ctx: GrantContext, prompt_name: str) -> PermissionResult:
    """Resolve prompt permission against a grant context.

    Prompts use the registered-model direct grants but their own patterns.

    Parameters:
        ctx: The user's grant context.
        prompt_name: The prompt name to resolve permission for.

    Returns:
        PermissionResult with the resolved permission.
    """
    return gate_header_less(ctx, resolve(ctx, PROMPT, prompt_name, record_fallback=not ctx.names_no_workspace))


def batch_resolve_experiment_permissions(username: str, experiments: List) -> Dict[str, PermissionResult]:
    """Resolve permissions for multiple experiments in batch.

    Each experiment's own ``name`` and ``workspace`` are used, so no experiment is looked up
    again and none outside the request's workspace can inherit the workspace permission. A
    header-less request gets no workspace fallback in the workspace it is served from: what only the
    global default allows is hidden unless the caller can read that workspace. An experiment of
    another workspace is judged in its own, as before: only if the caller can read it, then by its
    grants and the caller's permission there.

    Parameters:
        username: The user to resolve permissions for.
        experiments: Experiment objects with ``.experiment_id``, ``.name`` and, from MLflow,
            ``.workspace``.

    Returns:
        Dict mapping experiment_id to PermissionResult.
    """
    ctx = build_user_permission_context(username)
    return {
        exp.experiment_id: resolve_experiment_permission_from_context(ctx, exp.experiment_id, exp.name, getattr(exp, "workspace", None) or None)
        for exp in experiments
    }


def batch_resolve_model_permissions(username: str, models: List) -> Dict[str, PermissionResult]:
    """Resolve permissions for multiple registered models in batch.

    A registry listing returns prompts too (they are registered models). Each row is judged by its
    own kind, read from its tags, so a prompt is never resolved with model patterns (#479).

    Parameters:
        username: The user to resolve permissions for.
        models: List of model objects with .name (and, from the registry, .tags) attributes.

    Returns:
        Dict mapping model_name to PermissionResult.
    """
    from mlflow_oidc_auth.utils.prompt_kind import is_prompt_row

    ctx = build_user_permission_context(username)
    return {
        model.name: (resolve_prompt_permission_from_context if is_prompt_row(model) else resolve_model_permission_from_context)(ctx, model.name)
        for model in models
    }


def batch_resolve_prompt_permissions(username: str, prompts: List) -> Dict[str, PermissionResult]:
    """Resolve permissions for multiple prompts in batch.

    Parameters:
        username: The user to resolve permissions for.
        prompts: List of prompt objects with .name attribute.

    Returns:
        Dict mapping prompt_name to PermissionResult.
    """
    ctx = build_user_permission_context(username)
    return {prompt.name: resolve_prompt_permission_from_context(ctx, prompt.name) for prompt in prompts}


def filter_manageable_experiments(username: str, experiments: List) -> List:
    """Filter experiments to only those the user can manage.

    Parameters:
        username: The user to check permissions for.
        experiments: List of experiment objects with .experiment_id and .name attributes.

    Returns:
        List of experiments the user can manage.
    """
    permissions = batch_resolve_experiment_permissions(username, experiments)
    return [exp for exp in experiments if permissions[exp.experiment_id].permission.can_manage]


def filter_manageable_models(username: str, models: List) -> List:
    """Filter models to only those the user can manage.

    Parameters:
        username: The user to check permissions for.
        models: List of model objects with .name attribute.

    Returns:
        List of models the user can manage.
    """
    permissions = batch_resolve_model_permissions(username, models)
    return [model for model in models if permissions[model.name].permission.can_manage]


def filter_manageable_prompts(username: str, prompts: List) -> List:
    """Filter prompts to only those the user can manage.

    Parameters:
        username: The user to check permissions for.
        prompts: List of prompt objects with .name attribute.

    Returns:
        List of prompts the user can manage.
    """
    permissions = batch_resolve_prompt_permissions(username, prompts)
    return [prompt for prompt in prompts if permissions[prompt.name].permission.can_manage]


def resolve_named_rows(
    username: str, resource_type: str, items: List, name_of: Callable[[Any], str], *, strict: bool = False
) -> List[Tuple[Any, str, PermissionResult]]:
    """The listed items of a name-keyed resource with ``username``'s gated permission, one bulk context.

    The workspace fallback applies in the workspace the request names, as the single-resource
    gateway checks (``can_manage_gateway_*``) decide it: a header-less request gets the global
    default, held to the served workspace (``gate_header_less``). An item without a name is skipped.
    A row whose resolution fails is skipped too (fail closed: it is neither manageable nor listed),
    and one log per request counts the failed rows by exception type, never by name (for a gateway
    secret the name is the secret's name): at debug when all of them are not-found, else a warning.
    With ``strict`` only a not-found row is skipped and any other error propagates, so a listing view
    answers with a server error rather than a silently shorter list.

    Parameters:
        username: The user whose permission is resolved.
        resource_type: A ``grant_context`` resource type.
        items: The listed resources.
        name_of: The name of one item ("" to skip it).
        strict: Re-raise any error that is not a not-found (listing views); else skip the row (filters).

    Returns:
        ``(item, name, result)`` for each row that resolved.
    """
    ctx = load_grant_context(username, bulk=True)
    rows = []
    failures: set = set()
    failed_rows = 0
    all_not_found = True
    for item in items:
        name = name_of(item)
        if not name:
            continue
        try:
            rows.append((item, name, gate_header_less(ctx, resolve(ctx, resource_type, name, record_fallback=not ctx.names_no_workspace))))
        except Exception as error:
            if strict and not is_not_found(error):
                raise
            failed_rows += 1
            failures.add(type(error).__name__)
            all_not_found = all_not_found and is_not_found(error)
    if failed_rows:
        level = logger.debug if all_not_found else logger.warning
        level("Gateway permission check failed for %d item(s) (%s); treating them as not manageable", failed_rows, ", ".join(sorted(failures)))
    return rows


def _filter_manageable_by_name(username: str, resource_type: str, items: List, name_of: Callable[[Any], str]) -> List:
    """The items of a gateway listing ``username`` can manage (see :func:`resolve_named_rows`).

    The header-less served-workspace gate and cap apply to these lists too. That is deliberate: with a
    raised ``DEFAULT_MLFLOW_PERMISSION`` and no ``READ`` on the served workspace the single check may
    allow what the list omits, but the list is never wider than before.

    Parameters:
        username: The user to check permissions for.
        resource_type: A ``grant_context`` resource type.
        items: The listed resources.
        name_of: The name of one item.

    Returns:
        The items the user can manage.
    """
    return [item for item, _, result in resolve_named_rows(username, resource_type, items, name_of) if result.permission.can_manage]


def filter_manageable_gateway_endpoints(username: str, endpoints: List) -> List:
    """Filter gateway endpoints to only those the user can manage.

    Parameters:
        username: The user to check permissions for.
        endpoints: List of gateway endpoint dictionaries with 'name' key.

    Returns:
        List of endpoint dictionaries the user can manage.
    """
    return _filter_manageable_by_name(username, GATEWAY_ENDPOINT, endpoints, lambda endpoint: endpoint.get("name", ""))


def filter_manageable_gateway_secrets(username: str, secrets: List) -> List:
    """Filter gateway secrets to only those the user can manage.

    Parameters:
        username: The user to check permissions for.
        secrets: List of gateway secret dictionaries with 'secret_name', 'name', or 'key' key.

    Returns:
        List of secret dictionaries the user can manage.
    """
    # MLflow GatewaySecretInfo uses 'secret_name'; fall back to 'name'/'key' for compatibility
    return _filter_manageable_by_name(
        username, GATEWAY_SECRET, secrets, lambda secret: secret.get("secret_name") or secret.get("name") or secret.get("key", "")
    )


def filter_manageable_gateway_model_definitions(username: str, models: List) -> List:
    """Filter gateway model definitions to only those the user can manage.

    Parameters:
        username: The user to check permissions for.
        models: List of gateway model definition dictionaries with 'name' key.

    Returns:
        List of model definition dictionaries the user can manage.
    """
    return _filter_manageable_by_name(username, GATEWAY_MODEL_DEFINITION, models, lambda model: model.get("name", ""))
