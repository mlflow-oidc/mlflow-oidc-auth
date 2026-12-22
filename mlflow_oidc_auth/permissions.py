from typing import Iterable
from dataclasses import dataclass

from mlflow import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE


@dataclass
class Permission:
    name: str
    priority: int
    can_read: bool
    can_use: bool
    can_update: bool
    can_delete: bool
    can_manage: bool


READ = Permission(
    name="READ",
    priority=1,
    can_read=True,
    can_use=False,
    can_update=False,
    can_delete=False,
    can_manage=False,
)

USE = Permission(
    name="USE",
    priority=2,
    can_read=True,
    can_use=True,
    can_update=False,
    can_delete=False,
    can_manage=False,
)

EDIT = Permission(
    name="EDIT",
    priority=3,
    can_read=True,
    can_use=True,
    can_update=True,
    can_delete=False,
    can_manage=False,
)

MANAGE = Permission(
    name="MANAGE",
    priority=4,
    can_read=True,
    can_use=True,
    can_update=True,
    can_delete=True,
    can_manage=True,
)

NO_PERMISSIONS = Permission(
    name="NO_PERMISSIONS",
    priority=100,
    can_read=False,
    can_use=False,
    can_update=False,
    can_delete=False,
    can_manage=False,
)

ALL_PERMISSIONS = {
    READ.name: READ,
    USE.name: USE,
    EDIT.name: EDIT,
    MANAGE.name: MANAGE,
    NO_PERMISSIONS.name: NO_PERMISSIONS,
}


def get_permission(permission: str) -> Permission:
    return ALL_PERMISSIONS[permission]


def _validate_permission(permission: str) -> None:
    if permission not in ALL_PERMISSIONS:
        raise MlflowException(
            f"Invalid permission '{permission}'. Valid permissions are: {tuple(ALL_PERMISSIONS)}",
            INVALID_PARAMETER_VALUE,
        )


def compare_permissions(permission1: str, permission2: str) -> bool:
    """
    Compare the priority of two permissions.

    Args:
        permission1 (str): The name of the first permission.
        permission2 (str): The name of the second permission.

    Returns:
        bool: True if the priority of permission1 is less than or equal to the priority of permission2, False otherwise.
    """
    _validate_permission(permission1)
    _validate_permission(permission2)
    return ALL_PERMISSIONS[permission1].priority <= ALL_PERMISSIONS[permission2].priority


#: ``traces_permission`` of an experiment grant whose traces follow the experiment (issue #553).
TRACES_INHERIT = "INHERIT"

#: Every ``traces_permission`` an experiment grant may hold. Traces can only be limited, never widened.
TRACES_VALUES = (TRACES_INHERIT, READ.name, NO_PERMISSIONS.name)


def grant_trace_level(permission: str, traces: object) -> str:
    """The permission one experiment grant gives on the experiment's traces.

    Parameters:
        permission: The grant's permission on the experiment.
        traces: Its stored ``traces_permission``.

    Returns:
        ``permission`` for ``INHERIT``, else what both allow. ``NO_PERMISSIONS`` for a missing value
        or one this version does not know: only the stored word ``INHERIT`` means "no limit".
        ``MANAGE`` is never limited, since a manager could remove the limit.
    """
    if traces == TRACES_INHERIT or permission == MANAGE.name:
        return permission
    if traces not in TRACES_VALUES or permission not in ALL_PERMISSIONS:
        return NO_PERMISSIONS.name
    return intersect_permissions([ALL_PERMISSIONS[permission], ALL_PERMISSIONS[str(traces)]]).name


def _validate_traces_permission(permission: str, traces: str) -> None:
    """Refuse a ``traces_permission`` an experiment grant may not be given.

    Parameters:
        permission: The grant's permission on the experiment.
        traces: The value to store.

    Raises:
        MlflowException: ``INVALID_PARAMETER_VALUE`` for an unknown value, and for a limit on a ``MANAGE`` grant.
    """
    if traces not in TRACES_VALUES:
        raise MlflowException(f"Invalid traces permission '{traces}'. Valid values are: {TRACES_VALUES}", INVALID_PARAMETER_VALUE)
    if permission == MANAGE.name and traces != TRACES_INHERIT:
        raise MlflowException("The traces of a MANAGE grant cannot be limited: a manager could remove the limit", INVALID_PARAMETER_VALUE)


def strongest_permission(names: Iterable[str]) -> str:
    """The permission that decides among several grants of one source: the ``compare_permissions`` fold.

    Parameters:
        names: Permission names, at least one.

    Returns:
        The highest ranked; ``NO_PERMISSIONS`` outranks all others.

    Raises:
        MlflowException: ``INVALID_PARAMETER_VALUE`` for a name that is not a permission.
    """
    names = list(names)
    for name in names:
        _validate_permission(name)
    return max(names, key=lambda name: ALL_PERMISSIONS[name].priority)


_CAPABILITIES = ("can_read", "can_use", "can_update", "can_delete", "can_manage")


def workspace_creation_requirement(threshold: object) -> Permission:
    """The workspace permission a workspace-gated create needs under ``OIDC_WORKSPACE_CREATION_PERMISSION``.

    The one place the rule lives: ``EDIT`` (in any case, with any surrounding whitespace) needs ``EDIT``;
    anything else, including an unrecognised value, needs ``MANAGE``. A threshold that is not ``EDIT``
    therefore never lowers the gate.

    Parameters:
        threshold: The configured creation threshold.

    Returns:
        ``EDIT`` or ``MANAGE``.
    """
    return EDIT if isinstance(threshold, str) and threshold.strip().upper() == EDIT.name else MANAGE


def meets_workspace_creation_threshold(permission: Permission | None, threshold: object) -> bool:
    """Whether a workspace permission may create resources under ``OIDC_WORKSPACE_CREATION_PERMISSION``.

    Judged by capability, never by priority (``NO_PERMISSIONS`` ranks highest): ``EDIT`` needs a grant that
    can update, ``MANAGE`` one that can manage (:func:`workspace_creation_requirement`).

    Parameters:
        permission: The caller's resolved workspace permission, or ``None`` when there is none.
        threshold: The configured creation threshold.

    Returns:
        True when the permission meets the threshold.
    """
    if permission is None:
        return False
    if workspace_creation_requirement(threshold) is EDIT:
        return permission.can_update
    return permission.can_manage


def intersect_permissions(permissions: Iterable[Permission]) -> Permission:
    """The capabilities held on EVERY one of ``permissions``, as a real permission level.

    Used when a request names more than one resource for a single field — the same id
    spelled in two request sources with different values (issues #285, #288). The
    caller may do only what it may do on all of them. An empty input yields
    ``NO_PERMISSIONS``: resolving nothing must never mean allow.

    The result is always one of ``ALL_PERMISSIONS``, so its ``name`` is a valid key for
    ``get_permission`` / ``compare_permissions`` and its ``priority`` is that level's
    own. It is the most capable level whose flags are all contained in the logical AND
    of the inputs' flags. The built-in levels are totally ordered by their flags, so for
    them this is exactly the weakest input; anything else rounds DOWN, never up.

    ``priority`` is deliberately not used to pick the weakest: it is a resolution
    order, not a capability order (``NO_PERMISSIONS`` has the highest priority and no
    capabilities), so neither ``min`` nor ``max`` of it yields the weakest member.

    Parameters:
        permissions: The permissions resolved for each referenced resource.

    Returns:
        The single input when there is one, otherwise the ``ALL_PERMISSIONS`` level
        described above.
    """
    resolved = list(permissions)
    if not resolved:
        return NO_PERMISSIONS
    if len(resolved) == 1:
        return resolved[0]
    held = {flag: all(getattr(p, flag) for p in resolved) for flag in _CAPABILITIES}
    contained = [level for level in ALL_PERMISSIONS.values() if all(held[flag] or not getattr(level, flag) for flag in _CAPABILITIES)]
    # NO_PERMISSIONS has no flags, so it is always contained and the list is never empty.
    return max(contained, key=lambda level: sum(getattr(level, flag) for flag in _CAPABILITIES))


def regex_grant_order(rule) -> tuple:
    """The order regex (pattern) grants are tried in: priority, then id.

    The single definition of that order. Lower priority numbers first, then lower id. Which of
    several equal-priority matches decides is a separate rule (permission rank, in the matchers);
    the id only makes the order, and so which equally ranked match is reported, deterministic.
    It works on a grant entity or row, where it is a sort key, and
    on a regex permission model class, where it gives the columns to order by:
    ``query.order_by(*regex_grant_order(SqlExperimentRegexPermission))``.

    Parameters:
        rule: A regex grant (entity or ORM row), or a regex permission model class.

    Returns:
        ``(priority, id)``.
    """
    return (rule.priority, rule.id)


def in_regex_grant_order(rules: list) -> list:
    """``rules`` in :func:`regex_grant_order`, sorting only when they are not already in it.

    Repositories return grants already ordered, so the usual cost is one linear check rather
    than a sort. Anything that is not in order (a query missing the tie-break, a hand-built
    list) is sorted, so a matcher's result never depends on the order a caller passed.

    Parameters:
        rules: Regex grants with ``priority`` and ``id``.

    Returns:
        ``rules`` itself when already ordered, otherwise a sorted copy.
    """
    previous = None
    for rule in rules:
        key = regex_grant_order(rule)
        if previous is not None and key < previous:
            return sorted(rules, key=regex_grant_order)
        previous = key
    return rules
