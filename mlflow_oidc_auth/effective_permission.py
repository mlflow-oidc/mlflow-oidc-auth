"""What a user may do on a resource, and why (issue #550).

The permission and the kind of source that decided come from the resolvers requests use; nothing here
decides anything. Those resolvers do not say which group or pattern held the grant, so that is looked
up afterwards, for display only: when it no longer agrees with the decision (a grant changed in
between, or the decision came from the cache) it is left out rather than reported wrongly.
"""

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE, RESOURCE_DOES_NOT_EXIST, ErrorCode

from mlflow_oidc_auth import permission_kinds
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.models import PermissionResult
from mlflow_oidc_auth.models.effective_permission import EffectivePermission
from mlflow_oidc_auth.permissions import MANAGE, NO_PERMISSIONS, READ
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.utils.grant_context import (
    EVERY_WORKSPACE,
    EXPERIMENT,
    GATEWAY_ENDPOINT,
    GATEWAY_MODEL_DEFINITION,
    GATEWAY_SECRET,
    MCP_SERVER,
    NON_EXPLICIT_PERMISSION_KINDS,
    PERMISSION_REGISTRY,
    PROMPT,
    REGISTERED_MODEL,
    SCORER,
    SKILL,
    best_matching_regex,
    load_grant_context,
    resolve_workspace_permission,
    group_patterns,
    user_patterns,
)
from mlflow_oidc_auth.utils.grant_workspace import current_grant_workspace
from mlflow_oidc_auth.utils.permissions import (
    effective_experiment_permission,
    effective_gateway_endpoint_permission,
    effective_gateway_model_definition_permission,
    effective_gateway_secret_permission,
    effective_mcp_server_permission,
    effective_scorer_permission,
    effective_skill_permission,
    mcp_server_display_permission,
    resolve_permission,
)
from mlflow_oidc_auth.utils.prompt_kind import effective_registry_permission, is_prompt
from mlflow_oidc_auth.utils.skill_key import parse_skill_key
from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

WORKSPACE = permission_kinds.WORKSPACE.name

#: The resolver a request for each resource type is judged by. Registered models and prompts share
#: one name space, so both are judged by what the name really is, as their requests are.
_RESOLVERS: Dict[str, Callable[[str, str], PermissionResult]] = {
    EXPERIMENT: effective_experiment_permission,
    REGISTERED_MODEL: effective_registry_permission,
    PROMPT: effective_registry_permission,
    GATEWAY_ENDPOINT: effective_gateway_endpoint_permission,
    GATEWAY_SECRET: effective_gateway_secret_permission,
    GATEWAY_MODEL_DEFINITION: effective_gateway_model_definition_permission,
    MCP_SERVER: effective_mcp_server_permission,
    SKILL: effective_skill_permission,
}


def no_traces(resource_type: str) -> Optional[str]:
    """The ``traces_permission`` of an answer that denies access: only an experiment has traces."""
    return NO_PERMISSIONS.name if resource_type == EXPERIMENT else None


def explain(resource_type: str, resource_id: str, username: str, *, scorer_name: Optional[str] = None, is_admin: bool = False) -> EffectivePermission:
    """The user's effective permission on one resource and what decided it.

    Parameters:
        resource_type: One of ``ResourceType``.
        resource_id: The experiment id for experiments and scorers, else the name.
        username: The user asked about.
        scorer_name: The scorer, for ``scorer``.
        is_admin: Whether that user is an administrator, whom no grant restricts.

    Returns:
        The full answer. A caller who is not an administrator gets :func:`for_non_admin` of it.
    """
    answer = EffectivePermission(
        username=username,
        resource_type=resource_type,
        resource_id=resource_id,
        scorer_name=scorer_name,
        permission=NO_PERMISSIONS.name,
        traces_permission=no_traces(resource_type),
    )
    if is_admin:
        answer.permission, answer.source = MANAGE.name, "admin"
        if resource_type == EXPERIMENT:
            answer.traces_permission = MANAGE.name
        return answer
    if resource_type in (EXPERIMENT, SCORER) and not _is_storable_experiment_id(resource_id):
        return answer
    if resource_type == WORKSPACE:
        permission = get_workspace_permission_cached(username, resource_id, warn_when_missing=False)
        if permission is not None:
            answer.permission = permission.name
            answer.source, answer.groups, answer.pattern = _workspace_reason(resource_id, username, permission.name)
        return answer

    grant_type, name = resource_type, scorer_name
    if resource_type == SCORER:
        result = effective_scorer_permission(resource_id, scorer_name, username)
        # Without a grant of its own the scorer follows its experiment, whose source is then reported.
        own = resolve_permission(SCORER, resource_id, username, scorer_name=scorer_name)
        if own.kind in NON_EXPLICIT_PERMISSION_KINDS or own != result:
            answer.inherited_from_experiment = True
            grant_type, name = EXPERIMENT, None
    else:
        result = _RESOLVERS[resource_type](resource_id, username)
        if resource_type in (REGISTERED_MODEL, PROMPT) and result.kind in ("regex", "group-regex"):
            grant_type = PROMPT if is_prompt(resource_id) else REGISTERED_MODEL

    # The grant is looked up by what it holds, which an MCP server's own rules may narrow or widen below.
    held = result.permission.name
    if resource_type == EXPERIMENT:
        answer.traces_permission = result.trace_permission.name
    answer.permission = _mcp_server_permission(resource_id, username) if resource_type == MCP_SERVER else held
    if result.kind == "fallback":
        answer.source = "default"
    elif result.kind in ("workspace", "workspace-deny"):
        answer.source, answer.workspace = "workspace", current_grant_workspace()
        if result.kind == "workspace":
            answer.workspace_source, answer.groups, answer.pattern = _workspace_reason(answer.workspace, username, held)
    elif result.kind in ("user", "group", "regex", "group-regex"):
        answer.source = result.kind
        if result.kind == "group":
            # Prompts are registered models: their direct grants are the registered-model grants.
            kind = PERMISSION_REGISTRY[REGISTERED_MODEL if grant_type == PROMPT else grant_type].kind
            answer.groups = store.list_user_groups_holding(kind, (resource_id, name)[: len(kind.key_columns)], username, held)
        elif result.kind != "user":
            answer.groups, answer.pattern, answer.role = _deciding_pattern(grant_type, resource_id, name, username, result.kind, held)
    return answer


def _mcp_server_permission(name: str, username: str) -> str:
    """The permission MCP server requests are judged by: the resolved one under the registry's own rules.

    A server nobody manages cannot be changed through a workspace permission or the default, and with
    workspaces disabled a server without a grant is readable by everyone.
    """
    from mlflow_oidc_auth.middleware.mcp_server_registry import may_read_mcp_server

    permission = mcp_server_display_permission(name, username)
    return READ.name if not permission.can_read and may_read_mcp_server(name, username) else permission.name


def _is_storable_experiment_id(experiment_id: str) -> bool:
    """Whether MLflow could hold an experiment with this id: a plainly written 64-bit integer."""
    return re.fullmatch(r"0|-?[1-9][0-9]{0,18}", experiment_id) is not None and abs(int(experiment_id)) < 2**63


def _exists(resource_type: str, resource_id: str, scorer_name: Optional[str]) -> bool:
    """Whether MLflow has the resource, in the workspace it serves the request from.

    Raises:
        MlflowException: Any failure other than "does not exist" or "no such name is possible".
    """
    from mlflow.server import handlers

    if resource_type == SKILL:
        try:
            organization, name = parse_skill_key(resource_id)
        except ValueError:
            return False
    try:
        if resource_type == WORKSPACE:
            handlers._get_workspace_store().get_workspace(resource_id)
        elif resource_type in (REGISTERED_MODEL, PROMPT):
            handlers._get_model_registry_store().get_registered_model(resource_id)
        else:
            tracking = handlers._get_tracking_store()
            if resource_type == EXPERIMENT:
                tracking.get_experiment(resource_id)
            elif resource_type == SCORER:
                tracking.get_scorer(resource_id, scorer_name)
            elif resource_type == GATEWAY_ENDPOINT:
                tracking.get_gateway_endpoint(name=resource_id)
            elif resource_type == GATEWAY_SECRET:
                tracking.get_secret_info(secret_name=resource_id)
            elif resource_type == GATEWAY_MODEL_DEFINITION:
                tracking.get_gateway_model_definition(name=resource_id)
            elif resource_type == MCP_SERVER:
                tracking.get_mcp_server(resource_id)
            elif resource_type == SKILL:
                tracking.get_skill(name=name, organization=organization)
            else:
                raise KeyError(resource_type)
    except MlflowException as exc:
        # An invalid parameter is a name MLflow could not hold, or a scorer of a deleted experiment, which it does not serve.
        if exc.error_code in (ErrorCode.Name(RESOURCE_DOES_NOT_EXIST), ErrorCode.Name(INVALID_PARAMETER_VALUE)):
            return False
        raise
    return True


def for_non_admin(answer: EffectivePermission) -> EffectivePermission:
    """The answer for a caller who is not an administrator.

    A resource the caller cannot read gets one answer, whether it does not exist, was never granted
    or was explicitly denied, so that ids and names cannot be probed. A name nothing uses would
    otherwise stand out wherever a pattern, a workspace or the default grants access to it.

    A group's pattern is left out: it is written for every member's resources, and its text may name
    other tenants. So are the name and the pattern of a role, for the same reason. The user's own
    patterns are theirs to see.
    """
    if answer.permission != NO_PERMISSIONS.name and _exists(answer.resource_type, answer.resource_id, answer.scorer_name):
        if answer.role is not None or "group-regex" in (answer.source, answer.workspace_source):
            answer.pattern = answer.role = None
        return answer
    return EffectivePermission(
        username=answer.username,
        resource_type=answer.resource_type,
        resource_id=answer.resource_id,
        scorer_name=answer.scorer_name,
        permission=NO_PERMISSIONS.name,
        traces_permission=no_traces(answer.resource_type),
    )


def _group_patterns(read: Callable[[List[int]], List[Any]], username: str) -> Tuple[List[Any], Callable[[Any], List[str]]]:
    """The patterns of the user's groups, and which group a pattern belongs to."""
    ids = store.get_groups_ids_for_user(username)
    rules = read(ids) if ids else []

    def owner(rule: Any) -> List[str]:
        names = store.get_group_names_by_ids([rule.group_id])
        return [names[rule.group_id]] if rule.group_id in names else []

    return rules, owner


def _deciding_pattern(
    grant_type: str, resource_id: str, name: Optional[str], username: str, kind: str, permission: str
) -> Tuple[List[str], Optional[str], Optional[str]]:
    """``(groups, pattern, role)`` of the pattern that decided a resource's permission; ``role`` when a role holds it."""
    spec = PERMISSION_REGISTRY[grant_type]
    owner: Callable[[Any], List[str]] = lambda rule: []  # noqa: E731
    if kind == "regex":
        rules = user_patterns(store, spec, username)
    else:
        rules, owner = _group_patterns(lambda ids: group_patterns(store, spec, ids), username)
    if spec.kind.regex_key_index is None:
        try:
            target = load_grant_context(username).experiment_name(resource_id)
        except MlflowException:  # deleted since the decision
            return [], None, None
    else:
        target = (resource_id, name)[spec.kind.regex_key_index]
    rule = best_matching_regex(rules, target, spec.label)
    if rule is None or rule.permission != permission:
        return [], None, None
    return owner(rule), rule.regex, getattr(rule, "role_name", None)


def _workspace_reason(workspace: str, username: str, permission: str) -> Tuple[Optional[str], List[str], Optional[str]]:
    """``(source, groups, pattern)`` behind a user's permission on a workspace."""
    source = None
    for candidate in config.PERMISSION_SOURCE_ORDER:
        held, errored = resolve_workspace_permission(username, workspace, [candidate], warn_when_missing=False)
        if errored:
            return None, [], None
        if held is not None:
            source = candidate if held.name == permission else None
            break
    if source == "group":
        return source, store.list_user_groups_holding(permission_kinds.WORKSPACE, (workspace,), username, permission), None
    if source in ("regex", "group-regex"):
        owner: Callable[[Any], List[str]] = lambda rule: []  # noqa: E731
        if source == "regex":
            rules = store.list_workspace_regex_permissions(username)
        else:
            rules, owner = _group_patterns(store.list_workspace_group_regex_permissions_for_groups_ids, username)
        rule = best_matching_regex(rules, workspace, "workspace", EVERY_WORKSPACE)
        return (source, owner(rule), rule.regex) if rule is not None and rule.permission == permission else (source, [], None)
    return source, [], None
