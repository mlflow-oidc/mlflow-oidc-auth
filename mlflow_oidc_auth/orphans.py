"""Resources a departing user leaves without a manager (issues #324, #375).

When a directory deactivates or deletes someone, anything *only they* could manage becomes
unmanageable by anyone short of an administrator. That is not a reason to block the
deprovisioning — access removal must never wait on housekeeping — but it is something an
operator needs to hear about. This module finds those resources and reports them as
``resource.orphaned`` audit events, and, when ``ORPHAN_FALLBACK_PRINCIPAL`` is configured, hands
them to that principal as part of the hard delete that cascades the departing user's grants away.

Not to be confused with :mod:`mlflow_oidc_auth.ownership`, which is the ``managed_by`` write guard
on user rows.

**Which resources are the departing user's.** Those they hold ``MANAGE`` on *directly*, or
through a *group* holding ``MANAGE`` on it (``via`` is ``"direct"`` or ``"group:<name>"`` on the
event). A user whose only path to a resource was a regex grant is not enumerated: a pattern
matches resources in the tracking store, including ones not created yet, and walking the store on
every deprovisioning is out of proportion to a report.

**What counts as another holder.** Another *active* user whose permission on the resource resolves
to ``MANAGE``, replaying ``PERMISSION_SOURCE_ORDER`` over their direct grant, their groups' grants
(the most permissive group wins), their own patterns and their groups' patterns — the first source
with an answer decides, as at request time. So a colleague with a direct ``READ`` grant is not a
holder under the default order even if a group of theirs holds ``MANAGE``, and a group in which the
departing user was the last active member keeps nothing managed.

Patterns are matched exactly as the request-time resolvers match them (best priority; a tie there by
permission rank, ``NO_PERMISSIONS`` first; for workspaces the most permissive of the best-priority
matches), against the same subject: the
experiment's *name*, the model or prompt name, the scorer name, the gateway key, the workspace name.
Where the subject lives in MLflow (an experiment's name, whether a registered model is a prompt) it
is looked up in every workspace when workspaces are enabled, with at most
:data:`_EXTERNAL_LOOKUP_LIMIT` store calls per resource type. A resource whose answer depends on a
lookup that fails is reported with ``via: "unresolved"`` and a warning, and is **never** handed over.

Admins are not counted as holders — an admin can always recover a resource, which is precisely why
an orphan is a report and never a refusal.
"""

import dataclasses
import re
from collections import defaultdict
from typing import Any, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set, Tuple

from sqlalchemy import true

from mlflow_oidc_auth import permission_kinds

from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.permission_kinds import GrantKind
from mlflow_oidc_auth.permissions import regex_grant_order

logger = get_logger()

MANAGE = "MANAGE"

#: Upper bound on MLflow store lookups (experiment names, prompt flags) per resource type and run.
_EXTERNAL_LOOKUP_LIMIT = 1000

VIA_DIRECT = "direct"
VIA_GROUP_PREFIX = "group:"
#: Whether anyone else still manages the resource could not be established: reported, never handed over.
VIA_UNRESOLVED = "unresolved"


def _effective(spec: GrantKind) -> GrantKind:
    """``spec`` as this run sees it: a workspace-scoped kind is keyed by ``(workspace, name)`` when
    workspaces are enabled, so two workspaces' resources of one name are judged separately.

    The report walks ``permission_kinds.table_owning_kinds()``; prompts share the registered model
    tables and are judged with them, under ``registered_model``."""
    from mlflow_oidc_auth.config import config

    if not spec.workspace_scoped or not getattr(config, "MLFLOW_ENABLE_WORKSPACES", False):
        return spec
    return dataclasses.replace(spec, key_columns=("workspace",) + spec.key_columns, regex_key_index=spec.regex_key_index + 1)


def _counts(spec: GrantKind, model):
    """A condition limiting ``model``'s grant rows to the ones that count in this run.

    Only workspace-scoped kinds are limited. With workspaces enabled, a grant with no workspace or
    one the backfill marked unresolved matches nothing, so it is neither a holder nor an orphan.
    With them disabled, only the default workspace's grants and unassigned ones count — a grant
    recorded for another workspace on a deployment that had workspaces enabled before must not
    become a ``MANAGE`` on ``default``'s same-named resource.
    """
    from sqlalchemy import and_

    from mlflow_oidc_auth.config import config
    from mlflow_oidc_auth.utils.grant_workspace import UNRESOLVED_WORKSPACE, disabled_workspace_condition

    if not spec.workspace_scoped:
        return true()
    if getattr(config, "MLFLOW_ENABLE_WORKSPACES", False):
        return and_(model.workspace.isnot(None), model.workspace != UNRESOLVED_WORKSPACE)
    return disabled_workspace_condition(model.workspace)


def _resource_id(keys: Tuple[str, ...]) -> str:
    # A grant from before workspaces were recorded has no workspace: rendered as an empty segment,
    # and turned back into NULL by the hand-over (see _transfer_in_session).
    return "/".join("" if k is None else str(k) for k in keys)


def _key_columns(model, names):
    return [getattr(model, n) for n in names if hasattr(model, n)]


# ---------------------------------------------------------------------------
# Regex holders
# ---------------------------------------------------------------------------

#: A principal's regex rules in the order the resolver evaluates them (priority, then id).
RuleList = List[Any]


def _regex_permission(rules: RuleList, subject: str, workspace: bool = False, resource_workspace: Optional[str] = None) -> Optional[str]:
    """The permission ``rules`` resolve to for ``subject``, exactly as the request-time resolver does.

    ``resource_workspace`` is the workspace of the resource ``subject`` names, so that only the
    patterns that apply there count; when it is not known, every pattern may apply.
    ``None`` when nothing matches — or when a pattern is malformed, which holds nothing either.
    """
    from mlflow_oidc_auth.utils.grant_workspace import EVERY_WORKSPACE

    from mlflow.exceptions import MlflowException

    try:
        if workspace:
            from mlflow_oidc_auth.utils.grant_context import match_workspace_pattern

            permission = match_workspace_pattern(rules, subject)
            return permission.name if permission is not None else None
        from mlflow_oidc_auth.utils.permissions import _match_regex_permission

        return _match_regex_permission(rules, subject, "resource", workspace=resource_workspace or EVERY_WORKSPACE)
    except (MlflowException, re.error):
        return None


def _manages_by_rules(rules: RuleList, subject: str) -> bool:
    """Whether ``rules`` resolve to ``MANAGE`` for ``subject``, as the request-time matcher resolves them."""
    return _regex_permission(rules, subject) == MANAGE


def _manages_workspace_by_rules(rules: RuleList, subject: str) -> bool:
    """Workspace variant: ties at the best priority resolve to the most permissive match."""
    return _regex_permission(rules, subject, workspace=True) == MANAGE


class _Context:
    """Per-run state shared across resource types, each part loaded once and only when needed."""

    def __init__(self, session, user_id: int):
        self.session = session
        self.user_id = user_id
        self._memberships: Optional[Dict[int, FrozenSet[int]]] = None

    def other_active_memberships(self) -> Dict[int, FrozenSet[int]]:
        """``{user_id: group_ids}`` for every active user other than the departing one."""
        if self._memberships is None:
            from mlflow_oidc_auth.db.models import SqlUser, SqlUserGroup

            groups: Dict[int, Set[int]] = defaultdict(set)
            rows = (
                self.session.query(SqlUserGroup.user_id, SqlUserGroup.group_id)
                .join(SqlUser, SqlUser.id == SqlUserGroup.user_id)
                .filter(SqlUser.active == true(), SqlUser.id != self.user_id)
                .all()
            )
            for member, group in rows:
                groups[member].add(group)
            self._memberships = {member: frozenset(ids) for member, ids in groups.items()}
        return self._memberships

    def managed_groups(self) -> Set[int]:
        """Groups with at least one active member who is not the departing user."""
        return {group for ids in self.other_active_memberships().values() for group in ids}


def _sort_rules(rules: Iterable[Any]) -> RuleList:
    return sorted(rules, key=regex_grant_order)


def _rule_columns(model):
    columns = [model.id, model.regex, model.priority, model.permission]
    if hasattr(model, "prompt"):
        columns.append(model.prompt)
    if hasattr(model, "workspace"):
        # The workspace a resource pattern applies in: without it every pattern would replay as
        # applying everywhere, holding resources in workspaces it does not reach.
        columns.append(model.workspace)
    return columns


def _prompt_flag(row) -> bool:
    return bool(getattr(row, "prompt", False))


# ---------------------------------------------------------------------------
# MLflow-side subjects: experiment names and model-or-prompt, per workspace
# ---------------------------------------------------------------------------


class _Budget:
    """Caps MLflow store calls per resource type and run; a resource past the cap is unresolved."""

    def __init__(self, what: str, limit: Optional[int] = None):
        self.what = what
        self.limit = _EXTERNAL_LOOKUP_LIMIT if limit is None else limit
        self.left = self.limit
        self.warned = False

    def take(self) -> bool:
        if self.left <= 0:
            if not self.warned:
                logger.warning(
                    "Orphan check: more than %d MLflow lookups needed for %s; the rest were not looked up (unresolved, or left for a resumed sweep)",
                    self.limit,
                    self.what,
                )
                self.warned = True
            return False
        self.left -= 1
        return True


def read_replica_configured() -> bool:
    """True when MLflow's tracking store reads from a read replica.

    MLflow's ``get_experiment`` reads through the replica, which can lag and answer "does not exist" for an
    experiment that was just created, so such an answer proves nothing. Both the server-internal variable
    MLflow builds its store from and the public setting it is derived from are consulted, so a replica
    configured either way is seen.
    """
    import os

    # The names MLflow 3.16-3.18 use, so a future MLflow that moves or renames the constants below still
    # counts as "replica configured" for these: a missing import must never make the sweep fail open.
    names = {"_MLFLOW_SERVER_READ_REPLICA_BACKEND_STORE", "MLFLOW_READ_REPLICA_BACKEND_STORE_URI"}
    try:
        from mlflow.server.constants import READ_REPLICA_BACKEND_STORE_URI_ENV_VAR

        names.add(READ_REPLICA_BACKEND_STORE_URI_ENV_VAR)
    except ImportError:
        # Older or newer MLflow without this constant: the fallback names above still apply.
        logger.debug("mlflow.server.constants has no READ_REPLICA_BACKEND_STORE_URI_ENV_VAR; using the known names")
    try:
        from mlflow.environment_variables import MLFLOW_READ_REPLICA_BACKEND_STORE_URI

        names.add(MLFLOW_READ_REPLICA_BACKEND_STORE_URI.name)
    except ImportError:
        # Same as above: the fallback names still apply.
        logger.debug("mlflow.environment_variables has no MLFLOW_READ_REPLICA_BACKEND_STORE_URI; using the known names")
    return any(os.environ.get(name) for name in names)


def workspace_listing_is_authoritative() -> bool:
    """True when the workspace listing can be trusted to name every workspace an experiment may live in.

    Workspaces disabled: there is nothing to list, so yes. Enabled: only MLflow's built-in SQL workspace store
    is known to list every workspace; a third-party provider may filter its listing by the request context, and
    an experiment in a hidden workspace would then look missing. Anything that cannot be established is "no".
    """
    from mlflow_oidc_auth.config import config

    if not getattr(config, "MLFLOW_ENABLE_WORKSPACES", False):
        return True
    try:
        from mlflow.server.handlers import _get_workspace_store
        from mlflow.store.workspace.sqlalchemy_store import SqlAlchemyStore as BuiltinWorkspaceStore

        return type(_get_workspace_store()) is BuiltinWorkspaceStore
    except Exception:
        logger.warning("Orphan sweep: the workspace store could not be identified", exc_info=True)
        return False


def _lookup_workspaces() -> Optional[List[Optional[str]]]:
    """The workspaces an MLflow lookup has to be tried in.

    ``[None]`` (no workspace context) when workspaces are disabled. With workspaces enabled, the
    workspace-aware stores only see the active workspace, so every workspace is tried; ``None`` when
    they cannot be listed, which leaves every lookup unresolved.
    """
    from mlflow_oidc_auth.config import config

    if not getattr(config, "MLFLOW_ENABLE_WORKSPACES", False):
        return [None]
    try:
        from mlflow.server.handlers import _get_workspace_store

        return sorted(w.name for w in _get_workspace_store().list_workspaces())
    except Exception:
        logger.warning("Orphan check: MLflow workspaces could not be listed; regex grants needing an MLflow lookup are unresolved", exc_info=True)
        return None


def _in_workspace(workspace: Optional[str]):
    from contextlib import nullcontext

    if workspace is None:
        return nullcontext()
    from mlflow.utils.workspace_context import ServerWorkspaceContext

    return ServerWorkspaceContext(workspace)


def _experiment_names(experiment_ids: List[str]) -> Dict[str, str]:
    """``{experiment_id: name}`` from the tracking store, trying each workspace. Unresolved ids are left out."""
    return {experiment_id: name for experiment_id, (name, _) in _experiment_locations(experiment_ids).items()}


def locate_experiments(experiment_ids: List[str]) -> Dict[str, Tuple[str, str]]:
    """Find the experiments' names and workspaces, trying each workspace.

    The public entry point to the experiment-to-workspace lookup, for code outside this module.
    Experiment ids are unique across workspaces, so the first workspace that knows an id is its own.
    With workspaces disabled only the default context is tried.

    Parameters:
        experiment_ids: The experiment ids to locate.

    Returns:
        ``{experiment_id: (name, workspace)}``; an id no workspace holds, or whose lookup failed, is
        left out. An empty dict when the workspaces cannot be listed or the tracking store is unavailable.
    """
    return _experiment_locations(experiment_ids)


def _experiment_locations(experiment_ids: List[str]) -> Dict[str, Tuple[str, str]]:
    """``{experiment_id: (name, workspace)}`` from the tracking store, trying each workspace.

    Experiment ids are unique across workspaces, so the first workspace that knows an id is the one
    it lives in. Unresolved ids are left out.
    """
    workspaces = _lookup_workspaces()
    if not workspaces:
        return {}
    try:
        from mlflow.server.handlers import _get_tracking_store

        tracking_store = _get_tracking_store()
    except Exception:
        logger.warning("Orphan check: tracking store unavailable; experiment regex grants are unresolved")
        return {}
    budget = _Budget("experiments")
    names: Dict[str, Tuple[str, str]] = {}
    for experiment_id in experiment_ids:
        for workspace in workspaces:
            if not budget.take():
                return names
            try:
                with _in_workspace(workspace):
                    names[experiment_id] = (tracking_store.get_experiment(experiment_id).name, workspace)
                break
            except Exception:
                continue
    return names


class SweepWorkspaces(NamedTuple):
    """The workspaces one sweep pass asks about.

    Attributes:
        listed: What MLflow's workspace store listed (``(None,)`` when workspaces are disabled).
        checked: ``listed`` plus every workspace the plugin itself records grants or rules for, so an
            experiment in a workspace the listing left out (created since, or filtered from it) is still looked for there.
    """

    listed: Tuple[Optional[str], ...]
    checked: Tuple[Optional[str], ...]


class SweepLookup(NamedTuple):
    """The outcome of :func:`experiments_definitively_missing`.

    Attributes:
        missing: Ids every checked workspace reported as not existing.
        unresolved: Ids that could not be settled (an error, an unavailable store or workspace set).
        truncated: True when the lookup budget ran out before the last id.
        next_after: When truncated, the last id fully decided (pass it as the next call's ``after``); else None.
        checked: How many ids were decided in this call (missing, existing or unresolved).
    """

    missing: Set[str]
    unresolved: Set[str]
    truncated: bool
    next_after: Optional[str]
    checked: int


def order_experiment_ids(experiment_ids: Iterable[str], after: Optional[str] = None) -> List[str]:
    """The one stable order a sweep walks experiment ids in, from strictly after the cursor.

    Ids are ordered numerically when every id (and the cursor) is all digits, as MLflow's SQL stores
    assign them, and lexicographically otherwise.

    Parameters:
        experiment_ids: Experiment ids; duplicates are dropped.
        after: The cursor: only ids that sort strictly after it are returned. None returns all.

    Returns:
        The ids after the cursor, in order.
    """
    ids = {str(i) for i in experiment_ids if i}
    numeric = all(i.isdigit() for i in ids) and (after is None or after.isdigit())
    key = (lambda i: (int(i), i)) if numeric else (lambda i: (0, i))
    ordered = sorted(ids, key=key)
    if after is None:
        return ordered
    return [i for i in ordered if key(i) > key(after)]


def recorded_workspaces(store=None) -> Set[str]:
    """Every workspace name the plugin itself records: workspace permissions and workspace-keyed grants and patterns.

    Parameters:
        store: The store to read; defaults to the singleton.

    Returns:
        Real workspace names; the unresolved and every-workspace markers are left out.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: When a table cannot be read.
    """
    from mlflow_oidc_auth.db.models import SqlRole
    from mlflow_oidc_auth.utils.grant_workspace import EVERY_WORKSPACE, UNRESOLVED_WORKSPACE

    columns = [getattr(model, "workspace") for kind in permission_kinds.table_owning_kinds() for model in kind.models if hasattr(model, "workspace")]
    columns.append(SqlRole.workspace)
    names: Set[str] = set()
    with _store_or_singleton(store).ManagedSessionMaker() as session:
        for column in columns:
            names.update(row[0] for row in session.query(column).distinct().all())
    return {n for n in names if n and n not in (UNRESOLVED_WORKSPACE, EVERY_WORKSPACE)}


def sweep_workspaces(store=None) -> Optional[SweepWorkspaces]:
    """The workspaces a sweep pass must all ask: MLflow's listing united with the ones the plugin records.

    Parameters:
        store: The auth store to read recorded workspaces from; defaults to the singleton.

    Returns:
        The workspaces, or None when they cannot be established (listing or recorded names unreadable):
        a caller must then treat every id as unresolved.
    """
    listed = _lookup_workspaces()
    if not listed:
        return None
    if listed == [None]:
        return SweepWorkspaces((None,), (None,))
    try:
        recorded = recorded_workspaces(store)
    except Exception:
        logger.warning("Orphan sweep: recorded workspaces could not be read; nothing is reported missing", exc_info=True)
        return None
    return SweepWorkspaces(tuple(listed), tuple(sorted(set(listed) | recorded)))


def experiments_definitively_missing(experiment_ids: List[str], workspaces: Optional[SweepWorkspaces], limit: Optional[int] = None) -> SweepLookup:
    """Split ``experiment_ids`` (taken in the order given) into those the tracking store definitively lacks and those it could not settle.

    Stricter than :func:`_experiment_locations`, which treats every failure as "unresolved": an id is
    *missing* only when every workspace in ``workspaces.checked`` answered ``RESOURCE_DOES_NOT_EXIST``
    for it. Any other error, an unavailable tracking store or an unknown workspace set makes it
    *unresolved*. A caller that deletes on this result must delete only the missing ids - never on
    uncertainty, and only when the same ids are missing again on a second pass over the same workspaces.
    A trashed (soft-deleted) experiment still exists, so it is in neither set; neither is any other id that exists.

    At most ``limit`` (default :data:`_EXTERNAL_LOOKUP_LIMIT`) store calls are made. When the budget runs
    out the walk stops: ids not reached are neither missing nor unresolved, and ``next_after`` names the
    last id decided so the sweep can resume strictly after it.

    Parameters:
        experiment_ids: Experiment ids to check, already in :func:`order_experiment_ids` order.
        workspaces: The workspaces to ask, from :func:`sweep_workspaces`; None marks every id unresolved.
        limit: The lookup budget; defaults to :data:`_EXTERNAL_LOOKUP_LIMIT`.

    Returns:
        A :class:`SweepLookup`.
    """
    from mlflow.exceptions import MlflowException
    from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST, ErrorCode

    if workspaces is None:
        return SweepLookup(set(), set(experiment_ids), False, None, len(experiment_ids))
    try:
        from mlflow.server.handlers import _get_tracking_store

        tracking_store = _get_tracking_store()
    except Exception:
        logger.warning("Orphan sweep: tracking store unavailable; nothing is reported missing")
        return SweepLookup(set(), set(experiment_ids), False, None, len(experiment_ids))
    budget = _Budget("experiments", limit)
    missing: Set[str] = set()
    unresolved: Set[str] = set()
    decided = 0
    last_decided: Optional[str] = None
    for experiment_id in experiment_ids:
        outcome = "missing"
        for workspace in workspaces.checked:
            if not budget.take():
                outcome = "cut"
                break
            try:
                with _in_workspace(workspace):
                    tracking_store.get_experiment(experiment_id)
                outcome = "exists"
                break
            except MlflowException as exc:
                if exc.error_code != ErrorCode.Name(RESOURCE_DOES_NOT_EXIST):
                    outcome = "unresolved"
                    break
            except Exception:
                outcome = "unresolved"
                break
        if outcome == "cut":
            return SweepLookup(missing, unresolved, True, last_decided, decided)
        if outcome == "missing":
            missing.add(experiment_id)
        elif outcome == "unresolved":
            unresolved.add(experiment_id)
        decided += 1
        last_decided = experiment_id
    return SweepLookup(missing, unresolved, False, None, decided)


def _prompt_kinds(names: List[str]) -> Dict[str, Set[bool]]:
    """``{name: {is_prompt, ...}}`` from the model registry, across workspaces. Unresolved names are left out.

    Registered model names are unique only within a workspace, while grants are keyed by name alone,
    so one name can be a model in one workspace and a prompt in another: every kind found is returned.
    """
    workspaces = _lookup_workspaces()
    if not workspaces:
        return {}
    try:
        from mlflow.prompt.constants import IS_PROMPT_TAG_KEY
        from mlflow.server.handlers import _get_model_registry_store

        registry_store = _get_model_registry_store()
    except Exception:
        logger.warning("Orphan check: model registry unavailable; registered model regex grants are unresolved")
        return {}
    budget = _Budget("registered models")
    kinds: Dict[str, Set[bool]] = {}
    for name in names:
        for workspace in workspaces:
            if not budget.take():
                return kinds
            try:
                with _in_workspace(workspace):
                    model = registry_store.get_registered_model(name)
            except Exception:
                continue
            # ``RegisteredModel.tags`` hides the prompt marker; the raw tags carry it.
            tags = getattr(model, "_tags", None) or {}
            kinds.setdefault(name, set()).add(str(tags.get(IS_PROMPT_TAG_KEY, "")).lower() == "true")
    return kinds


# ---------------------------------------------------------------------------
# Holders: every other active user whose resolved permission could be MANAGE
# ---------------------------------------------------------------------------


class _Holder(NamedTuple):
    """One other active user's grants on a resource type, as their resolver would see them."""

    direct: Dict[Tuple[str, ...], str]
    group: Dict[Tuple[str, ...], str]
    #: ``{prompt_flag: rules}`` for the user's own patterns and for their groups' patterns.
    regex: Dict[bool, RuleList]
    group_regex: Dict[bool, RuleList]


def _more_permissive(a: Optional[str], b: str) -> str:
    from mlflow_oidc_auth.permissions import get_permission

    if a is None:
        return b
    return b if get_permission(b).priority > get_permission(a).priority else a


def _role_patterns(ctx: _Context, spec: GrantKind) -> List[Tuple[bool, Any]]:
    """``[(is a prompt pattern, pattern), ...]`` of every role held by a group or another active user."""
    from sqlalchemy import and_, or_, select

    from mlflow_oidc_auth.db.models import SqlRoleAssignment, SqlUser
    from mlflow_oidc_auth.repository.role import ROLE_RESOURCE_TYPES, RoleRepository

    others = select(SqlUser.id).where(and_(SqlUser.active == true(), SqlUser.id != ctx.user_id))
    holders = or_(SqlRoleAssignment.group_id.isnot(None), SqlRoleAssignment.user_id.in_(others))
    kinds = [kind for kind in permission_kinds.resource_kinds() if kind.name in ROLE_RESOURCE_TYPES and spec.name in (kind.name, kind.shares_tables_of)]
    return [
        (kind.name == permission_kinds.PROMPT.name, pattern)
        for kind in kinds
        for pattern in RoleRepository.patterns_in_session(ctx.session, kind.name, holders)
    ]


def _holders(ctx: _Context, spec: GrantKind, mine: Set[Tuple[str, ...]]) -> List[_Holder]:
    """Other active users who might resolve to ``MANAGE`` on something in ``mine``, with every grant
    that could decide their permission. Seven statements plus the shared membership read; eight for
    registered models, whose prompts are a type of their own in a role.

    Candidates hold a direct ``MANAGE`` grant on one of ``mine``, belong to a group that does, or
    have a ``MANAGE`` pattern of their own or through a group. Anyone else cannot reach ``MANAGE``
    through any source, whatever the order.
    """
    from mlflow_oidc_auth.db.models import SqlUser

    memberships = ctx.other_active_memberships()
    managed = ctx.managed_groups()
    key_names = spec.key_columns
    user_keys = _key_columns(spec.user_model, key_names)
    group_keys = _key_columns(spec.group_model, key_names)

    candidates: Set[int] = set()
    rows = (
        ctx.session.query(spec.user_model.user_id, *user_keys)
        .join(SqlUser, SqlUser.id == spec.user_model.user_id)
        .filter(spec.user_model.permission == MANAGE, SqlUser.active == true(), SqlUser.id != ctx.user_id, _counts(spec, spec.user_model))
        .all()
    )
    candidates |= {row[0] for row in rows if tuple(row[1:]) in mine}
    manage_groups = {
        row[0]
        for row in ctx.session.query(spec.group_model.group_id, *group_keys)
        .filter(spec.group_model.permission == MANAGE, _counts(spec, spec.group_model))
        .all()
        if tuple(row[1:]) in mine
    } & managed

    own: Dict[int, Dict[bool, List[Any]]] = defaultdict(lambda: defaultdict(list))
    rows = (
        ctx.session.query(spec.user_regex_model.user_id, *_rule_columns(spec.user_regex_model))
        .join(SqlUser, SqlUser.id == spec.user_regex_model.user_id)
        .filter(SqlUser.active == true(), SqlUser.id != ctx.user_id)
        .all()
        if spec.user_regex_model is not None
        else []
    )
    for row in rows:
        own[row.user_id][_prompt_flag(row)].append(row)
    per_group: Dict[int, Dict[bool, List[Any]]] = defaultdict(lambda: defaultdict(list))
    if managed and spec.group_regex_model is not None:
        for row in ctx.session.query(spec.group_regex_model.group_id, *_rule_columns(spec.group_regex_model)).all():
            if row.group_id in managed:
                per_group[row.group_id][_prompt_flag(row)].append(row)

    for prompt, pattern in _role_patterns(ctx, spec):
        if pattern.user_id is not None:
            own[pattern.user_id][prompt].append(pattern)
        elif pattern.group_id in managed:
            per_group[pattern.group_id][prompt].append(pattern)

    def has_manage(rules_by_flag) -> bool:
        return any(r.permission == MANAGE for rules in rules_by_flag.values() for r in rules)

    regex_groups = {g for g, rules in per_group.items() if has_manage(rules)}
    candidates |= {u for u, rules in own.items() if has_manage(rules)}
    candidates |= {u for u, groups in memberships.items() if groups & (manage_groups | regex_groups)}
    if not candidates:
        return []

    direct: Dict[int, Dict[Tuple[str, ...], str]] = defaultdict(dict)
    for row in (
        ctx.session.query(spec.user_model.user_id, spec.user_model.permission, *user_keys)
        .filter(spec.user_model.user_id.in_(candidates), _counts(spec, spec.user_model))
        .all()
    ):
        direct[row[0]][tuple(row[2:])] = row[1]
    group_grants: Dict[int, Dict[Tuple[str, ...], str]] = defaultdict(dict)
    candidate_groups = {g for u in candidates for g in memberships.get(u, ())}
    if candidate_groups:
        rows = (
            ctx.session.query(spec.group_model.group_id, spec.group_model.permission, *group_keys)
            .filter(spec.group_model.group_id.in_(candidate_groups), _counts(spec, spec.group_model))
            .all()
        )
        for row in rows:
            group_grants[row[0]][tuple(row[2:])] = row[1]

    holders = []
    for u in sorted(candidates):
        groups = memberships.get(u, frozenset())
        via_groups: Dict[Tuple[str, ...], str] = {}
        for g in groups:
            for keys, permission in group_grants.get(g, {}).items():
                via_groups[keys] = _more_permissive(via_groups.get(keys), permission)
        holders.append(
            _Holder(
                direct=direct.get(u, {}),
                group=via_groups,
                regex={flag: _sort_rules(own[u][flag]) if u in own else [] for flag in (False, True)},
                group_regex={flag: _sort_rules([r for g in groups if g in per_group for r in per_group[g][flag]]) for flag in (False, True)},
            )
        )
    return holders


#: Outcomes of replaying one holder, or of judging one resource.
HELD, NOT_HELD, UNKNOWN = "held", "not_held", "unknown"


def _replay(holder: _Holder, keys: Tuple[str, ...], subject: Optional[str], prompt: bool, workspace: bool, resource_workspace: Optional[str] = None) -> str:
    """Replay ``PERMISSION_SOURCE_ORDER`` for one holder: the first source with an answer decides.

    ``subject`` is ``None`` while the regex subject is not known yet: a regex source that has
    patterns then cannot answer, and the outcome is :data:`UNKNOWN`. The configured default is
    never a holder.
    """
    from mlflow_oidc_auth.config import config

    for source in config.PERMISSION_SOURCE_ORDER:
        if source == "user":
            answer = holder.direct.get(keys)
        elif source == "group":
            answer = holder.group.get(keys)
        elif source in ("regex", "group-regex"):
            rules = (holder.regex if source == "regex" else holder.group_regex)[prompt]
            if not rules:
                continue
            if subject is None:
                return UNKNOWN
            answer = _regex_permission(rules, subject, workspace, resource_workspace)
        else:
            continue
        if answer is not None:
            return HELD if answer == MANAGE else NOT_HELD
    return NOT_HELD


def _judge(holders: List[_Holder], keys, subject: Optional[str], prompt: bool, workspace: bool, resource_workspace: Optional[str] = None) -> str:
    outcomes = {_replay(h, keys, subject, prompt, workspace, resource_workspace) for h in holders}
    if HELD in outcomes:
        return HELD
    return UNKNOWN if UNKNOWN in outcomes else NOT_HELD


def _judge_all(ctx: _Context, spec: GrantKind, mine: Set[Tuple[str, ...]]) -> Dict[Tuple[str, ...], str]:
    """``{keys: HELD | NOT_HELD | UNKNOWN}`` for each resource in ``mine``.

    ``UNKNOWN`` means the answer depends on a regex subject MLflow could not supply; such a
    resource is reported as unresolved and never handed over.
    """
    holders = _holders(ctx, spec, mine)
    if not holders:
        return {keys: NOT_HELD for keys in mine}
    workspace = spec.name == permission_kinds.WORKSPACE.name
    # Where the resource's workspace is part of its key, only the patterns that apply there count.
    in_workspace = spec.key_columns[:1] == ("workspace",)

    #: Workspaces of experiments (and so of their scorers), looked up only when a pattern needs one.
    experiment_workspaces: Dict[str, str] = {}

    def resource_workspace(keys):
        from mlflow_oidc_auth.config import config

        if not config.MLFLOW_ENABLE_WORKSPACES:
            # Every resource is in ``default``; a pattern recorded for another workspace does not
            # count, exactly as at request time.
            return "default"
        if in_workspace:
            return keys[0]
        if spec.name in (permission_kinds.EXPERIMENT.name, permission_kinds.SCORER.name):
            return experiment_workspaces.get(keys[0])
        return None

    if spec.name == permission_kinds.SCORER.name and any(h.regex[False] or h.group_regex[False] for h in holders):
        experiment_workspaces.update({eid: ws for eid, (_, ws) in _experiment_locations(sorted({keys[0] for keys in mine})).items()})

    if spec.regex_key_index is None:  # experiments: patterns match the name, which MLflow holds
        verdicts = {keys: _judge(holders, keys, None, False, workspace, resource_workspace(keys)) for keys in mine}
        pending = sorted(keys for keys, verdict in verdicts.items() if verdict == UNKNOWN)
        if pending:
            located = _experiment_locations([keys[0] for keys in pending])
            experiment_workspaces.update({eid: ws for eid, (_, ws) in located.items()})
            for keys in pending:
                if keys[0] in located:
                    verdicts[keys] = _judge(holders, keys, located[keys[0]][0], False, workspace, resource_workspace(keys))
        return verdicts

    if spec.name != permission_kinds.REGISTERED_MODEL.name:
        return {keys: _judge(holders, keys, keys[spec.regex_key_index], False, workspace, resource_workspace(keys)) for keys in mine}

    # Registered models and prompts share grant rows but not patterns. Ask the registry only when
    # the answer differs between the two; a name that is both, in different workspaces, must be held
    # as both.
    verdicts: Dict[Tuple[str, ...], str] = {}
    pending_models: Dict[str, List[Tuple[str, ...]]] = {}
    name_at = spec.regex_key_index
    for keys in mine:
        as_model, as_prompt = _judge(holders, keys, keys[name_at], False, workspace, resource_workspace(keys)), _judge(
            holders, keys, keys[name_at], True, workspace, resource_workspace(keys)
        )
        if as_model == as_prompt:
            verdicts[keys] = as_model
        else:
            verdicts[keys] = UNKNOWN
            pending_models.setdefault(keys[name_at], []).append(keys)
    if pending_models:
        kinds = _prompt_kinds(sorted(pending_models))
        for name, pending in pending_models.items():
            if name in kinds:
                for keys in pending:
                    verdicts[keys] = (
                        HELD if all(_judge(holders, keys, name, kind, workspace, resource_workspace(keys)) == HELD for kind in kinds[name]) else NOT_HELD
                    )
    return verdicts


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def _detect(session, user_id: int) -> List[Tuple[str, str, str]]:
    """``[(resource_type, resource_id, via), ...]`` for which ``user_id`` is the last ``MANAGE`` holder.

    ``via`` is ``"direct"``, ``"group:<name>"``, or :data:`VIA_UNRESOLVED` when whether another
    user still holds it could not be established; those are reported but never handed over.
    """
    from mlflow_oidc_auth.db.models import SqlGroup, SqlUserGroup

    ctx = _Context(session, user_id)
    orphans: List[Tuple[str, str, str]] = []

    for spec in map(_effective, permission_kinds.table_owning_kinds()):
        key_names = spec.key_columns
        user_keys = _key_columns(spec.user_model, key_names)
        group_keys = _key_columns(spec.group_model, key_names)
        if len(user_keys) != len(key_names) or len(group_keys) != len(key_names):
            logger.warning("Skipping orphan check for %s: unexpected permission schema", spec.name)
            continue

        direct = {
            tuple(r)
            for r in session.query(*user_keys)
            .filter(spec.user_model.user_id == user_id, spec.user_model.permission == MANAGE, _counts(spec, spec.user_model))
            .all()
        }
        # Resources the departing user manages through one of their groups, with the group names.
        through_group: Dict[Tuple[str, ...], List[str]] = defaultdict(list)
        rows = (
            session.query(*group_keys, SqlGroup.group_name)
            .join(SqlUserGroup, SqlUserGroup.group_id == spec.group_model.group_id)
            .join(SqlGroup, SqlGroup.id == spec.group_model.group_id)
            .filter(SqlUserGroup.user_id == user_id, spec.group_model.permission == MANAGE, _counts(spec, spec.group_model))
            .all()
        )
        for r in rows:
            through_group[tuple(r[:-1])].append(r[-1])
        mine = direct | set(through_group)
        if not mine:
            continue

        verdicts = _judge_all(ctx, spec, mine)
        unresolved = 0
        for keys in sorted(mine):
            verdict = verdicts[keys]
            if verdict == HELD:
                continue
            if verdict == UNKNOWN:
                unresolved += 1
                via = VIA_UNRESOLVED
            else:
                via = VIA_DIRECT if keys in direct else VIA_GROUP_PREFIX + sorted(through_group[keys])[0]
            orphans.append((spec.name, _resource_id(keys), via))
        if unresolved:
            logger.warning(
                "Orphan check: %d %s resource(s) could not be resolved against regex grants in MLflow; reported as unresolved and not handed over",
                unresolved,
                spec.name,
            )
    return orphans


def _find_in_session(session, user_id: int) -> List[Tuple[str, str]]:
    """Orphan detection against an open session. See :func:`find_orphaned_resources`."""
    return [(resource_type, resource_id) for resource_type, resource_id, _ in _detect(session, user_id)]


def _store_or_singleton(store):
    if store is None:
        from mlflow_oidc_auth.store import store as store_singleton

        return store_singleton
    return store


def find_orphaned_resources(username: str, store=None, via: Optional[Dict[Tuple[str, str], str]] = None) -> List[Tuple[str, str]]:
    """Resources for which ``username`` is the last holder of ``MANAGE``.

    Parameters:
        username: The departing user.
        store: The store to read; defaults to the singleton.
        via: When given, filled with ``{(resource_type, resource_id): via}`` — ``"direct"`` or
            ``"group:<name>"``, the departing user's own path to ``MANAGE``.

    Returns:
        ``[(resource_type, resource_id), ...]``. A scorer's id is ``<experiment_id>/<scorer_name>``.
        Empty for an unknown user.
    """
    from mlflow_oidc_auth.db.models import SqlUser
    from mlflow_oidc_auth.repository.user import normalize_username

    store = _store_or_singleton(store)
    with store.ManagedSessionMaker() as session:
        user = session.query(SqlUser.id).filter(SqlUser.username == normalize_username(username)).one_or_none()
        if user is None:
            return []
        found = _detect(session, user[0])
    if via is not None:
        via.update({(t, i): v for t, i, v in found})
    return [(t, i) for t, i, _ in found]


def _valid_fallback(session, fallback: Optional[str], departing_id: int):
    """The fallback principal's row, or None when it may not receive a hand-over.

    It must exist, be active, not be a service account and not be the departing user. A service
    account is refused because it is a credential, not a person accountable for the resource.
    """
    from mlflow_oidc_auth.db.models import SqlUser
    from mlflow_oidc_auth.repository.user import normalize_username

    if not fallback:
        return None
    target = session.query(SqlUser).filter(SqlUser.username == normalize_username(fallback)).one_or_none()
    if target is None or not target.active or target.is_service_account or target.id == departing_id:
        logger.warning(
            "ORPHAN_FALLBACK_PRINCIPAL %r is not an existing, active, non-service-account user other than the one being deleted; "
            "orphaned resources are reported only",
            fallback,
        )
        return None
    return target


def _transfer_in_session(session, target_id: int, orphans: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Grant ``MANAGE`` on each orphan to ``target_id``, raising an existing lower grant."""
    specs: Dict[str, GrantKind] = {spec.name: _effective(spec) for spec in permission_kinds.table_owning_kinds()}
    transferred: List[Tuple[str, str]] = []
    for resource_type, resource_id in orphans:
        user_model, key_names = specs[resource_type].user_model, specs[resource_type].key_columns
        values = resource_id.split("/", len(key_names) - 1)
        criteria = {name: (None if name == "workspace" and value == "" else value) for name, value in zip(key_names, values)}
        existing = session.query(user_model).filter_by(user_id=target_id, **criteria).filter(_counts(specs[resource_type], user_model)).one_or_none()
        if existing is None:
            if specs[resource_type].workspace_scoped and "workspace" not in criteria:
                # Workspaces disabled: every resource lives in the default workspace.
                from mlflow.utils.workspace_utils import DEFAULT_WORKSPACE_NAME

                criteria["workspace"] = DEFAULT_WORKSPACE_NAME
            session.add(user_model(user_id=target_id, permission=MANAGE, **criteria))
        else:
            existing.permission = MANAGE
        transferred.append((resource_type, resource_id))
    session.flush()
    return transferred


def _audit(orphans, transferred, fallback, *, actor: str, source: str, username: str, via: Optional[Dict[Tuple[str, str], str]] = None) -> None:
    from mlflow_oidc_auth.audit import emit_audit_event

    for resource_type, resource_id in orphans:
        try:
            detail = {"user": username, "source": source}
            path = (via or {}).get((resource_type, resource_id))
            if path:
                detail["via"] = path
            if (resource_type, resource_id) in transferred:
                detail["transferred_to"] = fallback
            emit_audit_event("resource.orphaned", actor=actor, resource_type=resource_type, resource_id=resource_id, detail=detail)
        except Exception:
            logger.exception("Could not audit orphaned %s %s", resource_type, resource_id)


def report_orphans(username: str, *, actor: str, source: str, store=None) -> List[Tuple[str, str]]:
    """Find and audit the resources ``username`` leaves unmanaged. For deactivation.

    Nothing is handed over: a deactivated user may come back, and their grants are still theirs.

    **Never raises.** Deprovisioning is the security-relevant half of this operation and must not
    wait on, or be undone by, a failure in the housekeeping half.

    Returns:
        The orphans found; empty on failure.
    """
    via: Dict[Tuple[str, str], str] = {}
    try:
        orphans = find_orphaned_resources(username, store=store, via=via)
    except Exception:
        logger.exception("Orphan detection failed for %s; continuing without it", username)
        return []
    _audit(orphans, set(), None, actor=actor, source=source, username=username, via=via)
    return orphans


def delete_user_reporting_orphans(
    username: str,
    *,
    actor: str,
    source: str,
    store=None,
    written_by: Optional[str] = None,
    admin_override: bool = False,
) -> List[Tuple[str, str]]:
    """Hard-delete ``username``, handing orphaned resources to ``ORPHAN_FALLBACK_PRINCIPAL``.

    Detection and hand-over run inside the delete's own transaction: detection before the cascade
    removes the grants it reads, the hand-over only after the cascade and the user row's delete
    have been flushed (the fallback's grants are independent of the rows removed). So a delete
    that fails (the last-admin invariant, a database error in the cascade) never reaches the
    hand-over, and a failed commit rolls it back — a hand-over can never outlive a refused delete.
    This ordering, not savepoint semantics, is what guarantees it: on SQLite a savepoint opened
    before any write begins the transaction itself and its release commits it.

    Neither half raises: a failure is logged and the delete proceeds without it. The hand-over
    runs under a savepoint — by then nested inside a transaction the cascade has begun — so a
    failed hand-over is undone without undoing the delete. Events are emitted only after the
    delete has committed.

    The ``managed_by`` guard (#360) is evaluated by the delete itself, before either hook runs:
    ``written_by`` and ``admin_override`` are passed through, and a refused delete detects nothing
    and hands nothing over.

    Returns:
        The orphans found.

    Raises:
        MlflowException: Whatever the delete itself raises, the ownership refusal included.
    """
    store = _store_or_singleton(store)
    try:
        from mlflow_oidc_auth.config import config

        fallback = getattr(config, "ORPHAN_FALLBACK_PRINCIPAL", None) or None
    except Exception:
        fallback = None

    found: List[Tuple[str, str]] = []
    via: Dict[Tuple[str, str], str] = {}
    transferred: List[Tuple[str, str]] = []
    departing: List[int] = []

    def before_cascade(session, user) -> None:
        try:
            with session.begin_nested():
                detected = _detect(session, user.id)
            found.extend((t, i) for t, i, _ in detected)
            via.update({(t, i): v for t, i, v in detected})
            departing.append(user.id)
        except Exception:
            logger.exception("Orphan detection failed while deleting %s; deleting without it", username)
            found.clear()
            via.clear()

    def after_cascade(session) -> None:
        if not found or not departing:
            return
        try:
            with session.begin_nested():
                target = _valid_fallback(session, fallback, departing[0])
                # An unresolved resource may still be managed through a regex grant: never hand it over.
                eligible = [orphan for orphan in found if via.get(orphan) != VIA_UNRESOLVED]
                if target is not None and eligible:
                    transferred.extend(_transfer_in_session(session, target.id, eligible))
        except Exception:
            logger.exception("Orphan hand-over failed while deleting %s; deleting without it", username)
            transferred.clear()

    store.delete_user_with_hook(username, before_cascade, after_cascade, written_by=written_by, admin_override=admin_override, actor=actor)

    if transferred:
        try:
            from mlflow_oidc_auth.utils.permissions import flush_permission_cache

            flush_permission_cache()
        except Exception:
            logger.warning("Permission cache flush failed after orphan hand-over; entries expire via TTL")
    _audit(found, set(transferred), fallback, actor=actor, source=source, username=username, via=via)
    return found
