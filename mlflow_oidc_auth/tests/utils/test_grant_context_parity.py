"""The grant-context resolver decides exactly as the pre-refactor resolver did (issue #460).

``grant_context.resolve`` replaced the per-resource source walk of ``resolve_permission``, the batch
path's own walk and the workspace resolver's. The property test below generates random grants —
user, group, regex and group-regex, on all eight resource types, at equal and unequal priorities,
including ``NO_PERMISSIONS`` grants, with patterns and name-keyed grants spread over workspaces —
and asserts, for every (user, resource, workspace), that ``grant_context.resolve`` returns what the
pre-refactor ``resolve_permission`` returned. That function is vendored below, unchanged but for
taking its store and tracking store as arguments, as the oracle.

The required negative tests for the refactor live here too:
``batch_denies_experiment_outside_request_workspace``, ``revoke_invalidates_context``,
``membership_removal_invalidates_context`` and ``no_permissions_grant_beats_lower_source``.
"""

import random
import sys
import re
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import Callable, Dict
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST, ErrorCode

from mlflow_oidc_auth.bridge.user import clear_auth_context, set_auth_context
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.entities.auth_context import AuthContext

# The store singleton as it was before any ``world`` fixture replaced it (the hooks bind it when first imported).
_REAL_STORE = None
from mlflow_oidc_auth.models import PermissionResult
from mlflow_oidc_auth.permissions import NO_PERMISSIONS, compare_permissions, get_permission, in_regex_grant_order
from mlflow_oidc_auth.utils import grant_context
from mlflow_oidc_auth.utils.grant_context import load_grant_context, resolve

# ---------------------------------------------------------------------------
# The oracle: pre-refactor resolve_permission (utils/permissions.py at b122b771), uncached.
# ---------------------------------------------------------------------------


def _old_match_regex_permission(regexes, name: str, label: str, workspace: str | None = None) -> str:
    from mlflow_oidc_auth.utils.grant_workspace import pattern_in_scope

    best = None
    for regex in in_regex_grant_order(regexes):
        if best is not None and regex.priority > best.priority:
            break  # past the best tier
        if not pattern_in_scope(regex, workspace) or not re.match(regex.regex, name):
            continue
        if best is None or not compare_permissions(regex.permission, best.permission):
            best = regex
    if best is None:
        raise MlflowException(f"{label} {name}", error_code=RESOURCE_DOES_NOT_EXIST)
    return best.permission


def _old_build_sources(store, tracking, resource_type: str, resource_id: str, username: str, **kwargs) -> Dict[str, Callable[[], str]]:
    m = _old_match_regex_permission
    groups = lambda: store.get_groups_ids_for_user(username)  # noqa: E731
    if resource_type == "experiment":
        return {
            "user": lambda: store.get_experiment_permission(resource_id, username).permission,
            "group": lambda: store.get_user_groups_experiment_permission(resource_id, username).permission,
            "regex": lambda: m(store.list_experiment_regex_permissions(username), tracking().get_experiment(resource_id).name, "experiment"),
            "group-regex": lambda: m(
                store.list_group_experiment_regex_permissions_for_groups_ids(groups()), tracking().get_experiment(resource_id).name, "experiment"
            ),
        }
    if resource_type == "registered_model":
        return {
            "user": lambda: store.get_registered_model_permission(resource_id, username).permission,
            "group": lambda: store.get_user_groups_registered_model_permission(resource_id, username).permission,
            "regex": lambda: m(store.list_registered_model_regex_permissions(username), resource_id, "model name"),
            "group-regex": lambda: m(store.list_group_registered_model_regex_permissions_for_groups_ids(groups()), resource_id, "model name"),
        }
    if resource_type == "prompt":
        return {
            "user": lambda: store.get_registered_model_permission(resource_id, username).permission,
            "group": lambda: store.get_user_groups_registered_model_permission(resource_id, username).permission,
            "regex": lambda: m(store.list_prompt_regex_permissions(username), resource_id, "prompt name"),
            "group-regex": lambda: m(store.list_group_prompt_regex_permissions_for_groups_ids(groups()), resource_id, "prompt name"),
        }
    if resource_type == "scorer":
        scorer_name = kwargs["scorer_name"]
        return {
            "user": lambda: store.get_scorer_permission(resource_id, scorer_name, username).permission,
            "group": lambda: store.get_user_groups_scorer_permission(resource_id, scorer_name, username).permission,
            "regex": lambda: m(store.list_scorer_regex_permissions(username), scorer_name, "scorer name"),
            "group-regex": lambda: m(store.list_group_scorer_regex_permissions_for_groups_ids(groups()), scorer_name, "scorer name"),
        }
    if resource_type == "mcp_server":
        return {
            "user": lambda: store.get_mcp_server_permission(resource_id, username).permission,
            "group": lambda: store.get_user_mcp_server_group_permission(resource_id, username).permission,
        }
    kind = {"gateway_endpoint": "endpoint", "gateway_secret": "secret", "gateway_model_definition": "model_definition"}[resource_type]
    return {
        "user": lambda: getattr(store, f"get_gateway_{kind}_permission")(resource_id, username).permission,
        "group": lambda: getattr(store, f"get_user_gateway_{kind}_group_permission")(resource_id, username).permission,
        "regex": lambda: m(getattr(store, f"list_gateway_{kind}_regex_permissions")(username), resource_id, "gateway name"),
        "group-regex": lambda: m(getattr(store, f"list_group_gateway_{kind}_regex_permissions_for_groups_ids")(groups()), resource_id, "gateway name"),
    }


def _old_get_permission_from_store_or_default(sources: Dict[str, Callable[[], str]]) -> PermissionResult:
    for source_name in config.PERMISSION_SOURCE_ORDER:
        if source_name in sources:
            try:
                return PermissionResult(get_permission(sources[source_name]()), source_name)
            except MlflowException as e:
                if e.error_code != ErrorCode.Name(RESOURCE_DOES_NOT_EXIST):
                    raise
    return PermissionResult(get_permission(config.DEFAULT_MLFLOW_PERMISSION), "fallback")


def _old_experiment_in_request_workspace(tracking, experiment_id) -> bool:
    if not experiment_id:
        return False
    try:
        return tracking().get_experiment(str(experiment_id)) is not None
    except Exception:
        return False


def _old_apply_workspace_fallback(tracking, result: PermissionResult, username: str, resource_type=None, resource_id=None) -> PermissionResult:
    if result.kind != "fallback" or not config.MLFLOW_ENABLE_WORKSPACES:
        return result
    from mlflow_oidc_auth.bridge.user import get_request_workspace
    from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

    workspace = get_request_workspace()
    if not workspace:
        return result
    if resource_type in ("experiment", "scorer") and not _old_experiment_in_request_workspace(tracking, resource_id):
        return PermissionResult(NO_PERMISSIONS, "workspace-deny")
    ws_perm = get_workspace_permission_cached(username, workspace)
    if ws_perm is not None:
        return PermissionResult(ws_perm, "workspace")
    return PermissionResult(NO_PERMISSIONS, "workspace-deny")


def oracle_resolve_permission(store, tracking, resource_type: str, resource_id: str, username: str, **kwargs) -> PermissionResult:
    """Pre-refactor ``resolve_permission``, without its result cache."""
    result = _old_get_permission_from_store_or_default(_old_build_sources(store, tracking, resource_type, resource_id, username, **kwargs))
    return _old_apply_workspace_fallback(tracking, result, username, resource_type, resource_id)


# ---------------------------------------------------------------------------
# A world of resources and random grants
# ---------------------------------------------------------------------------

PERMISSIONS = ["READ", "USE", "EDIT", "MANAGE", "NO_PERMISSIONS"]
PATTERNS = [".*", "^alpha", "^beta", "1$", "-2$", "^alpha-1$", "^m-", "s$", "zzz"]
USERS = ["u0", "u1", "u2"]
GROUPS = ["g0", "g1", "g2"]
WORKSPACES = ["default", "ws-a", "ws-b"]
# id -> (name, workspace)
EXPERIMENTS = {"1": ("alpha-1", "ws-a"), "2": ("beta-2", "ws-b"), "3": ("alpha-3", "default"), "4": ("m-4", "ws-a")}
NAMES = ["alpha-1", "beta-2", "m-3"]
SCORERS = [("1", "alpha-s"), ("2", "beta-1"), ("3", "alpha-s"), ("4", "m-2")]
NAME_KEYED = ["registered_model", "prompt", "gateway_endpoint", "gateway_secret", "gateway_model_definition", "mcp_server"]


class FakeTrackingStore:
    """MLflow's tracking store as the resolvers see it: a workspace-scoped ``get_experiment``."""

    def __init__(self, experiments):
        self.experiments = experiments

    def get_experiment(self, experiment_id):
        from mlflow_oidc_auth.utils.grant_workspace import current_grant_workspace

        found = self.experiments.get(str(experiment_id))
        if found is None or (config.MLFLOW_ENABLE_WORKSPACES and found[1] != current_grant_workspace()):
            raise MlflowException(f"No experiment {experiment_id}", RESOURCE_DOES_NOT_EXIST)
        return SimpleNamespace(experiment_id=str(experiment_id), name=found[0], workspace=found[1])


@contextmanager
def as_request(username: str, workspace: str | None):
    """Run as a request of ``username`` naming ``workspace`` (None: no header)."""
    token = set_auth_context(AuthContext(username=username, is_admin=False, workspace=workspace))
    try:
        yield
    finally:
        clear_auth_context(token)


def _try(write):
    try:
        write()
    except MlflowException:
        pass  # a duplicate grant drawn twice


def _random_grants(store, rng: random.Random) -> None:
    """Grant random permissions on every resource type, in random workspaces."""
    for user in USERS:
        store.create_user(user, user)
    store.populate_groups(GROUPS)
    for user in USERS:
        store.set_user_groups(user, rng.sample(GROUPS, rng.randint(0, 2)))

    def perm():
        return rng.choice(PERMISSIONS)

    def priority():
        return rng.choice([1, 1, 2])

    def some(population, k_max=2):
        return rng.sample(population, rng.randint(0, min(k_max, len(population))))

    with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True):
        for _ in range(3):
            # Name-keyed grants are recorded in the workspace the creating request names; patterns
            # in that workspace, or in every workspace when none is named.
            workspace = rng.choice(WORKSPACES + [None])
            with as_request("admin", workspace):
                for user in USERS:
                    for exp in some(list(EXPERIMENTS)):
                        _try(lambda: store.create_experiment_permission(exp, user, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_registered_model_permission(name, user, perm()))
                    for exp, scorer in some(SCORERS):
                        _try(lambda: store.create_scorer_permission(exp, scorer, user, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_gateway_endpoint_permission(name, user, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_gateway_secret_permission(name, user, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_gateway_model_definition_permission(name, user, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_mcp_server_permission(name, user, perm()))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_experiment_regex_permission(pattern, priority(), perm(), user))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_registered_model_regex_permission(pattern, priority(), perm(), user))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_prompt_regex_permission(pattern, priority(), perm(), user))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_scorer_regex_permission(pattern, priority(), perm(), user))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_gateway_endpoint_regex_permission(pattern, priority(), perm(), user))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_gateway_secret_regex_permission(pattern, priority(), perm(), user))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_gateway_model_definition_regex_permission(pattern, priority(), perm(), user))
                for group in GROUPS:
                    for exp in some(list(EXPERIMENTS)):
                        _try(lambda: store.create_group_experiment_permission(group, exp, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_group_model_permission(group, name, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_group_prompt_permission(group, name, perm()))
                    for exp, scorer in some(SCORERS):
                        _try(lambda: store.create_group_scorer_permission(group, exp, scorer, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_group_gateway_endpoint_permission(group, name, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_group_gateway_secret_permission(group, name, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_group_gateway_model_definition_permission(group, name, perm()))
                    for name in some(NAMES):
                        _try(lambda: store.create_group_mcp_server_permission(group, name, perm()))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_group_experiment_regex_permission(group, pattern, priority(), perm()))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_group_registered_model_regex_permission(group, pattern, priority(), perm()))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_group_prompt_regex_permission(pattern, priority(), perm(), group))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_group_scorer_regex_permission(group, pattern, priority(), perm()))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_group_gateway_endpoint_regex_permission(group, pattern, priority(), perm()))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_group_gateway_secret_regex_permission(group, pattern, priority(), perm()))
                    for pattern in some(PATTERNS):
                        _try(lambda: store.create_group_gateway_model_definition_regex_permission(group, pattern, priority(), perm()))
        # Workspace grants, for the workspace fallback.
        for user in USERS:
            for workspace in some(WORKSPACES):
                _try(lambda: store.create_workspace_permission(workspace, user, perm()))
            for pattern in some(["^ws-", ".*", "a$"], 1):
                _try(lambda: store.create_workspace_regex_permission(pattern, priority(), perm(), user))
        for group in GROUPS:
            for workspace in some(WORKSPACES):
                _try(lambda: store.create_workspace_group_permission(workspace, group, perm()))
            for pattern in some(["^ws-", ".*", "b$"], 1):
                _try(lambda: store.create_workspace_group_regex_permission(group, pattern, priority(), perm()))


def _legacy_grants(store, rng: random.Random) -> None:
    """Rows only a rolling upgrade or the backfill leaves behind, written straight to the tables.

    Unassigned (``workspace IS NULL``) grants beside a ``default`` one and beside each other, and
    grants the backfill could not place (``::unresolved``). With workspaces disabled the
    per-resource lookup decides between duplicates by its precedence (``default``, else the
    oldest); the bulk read must decide identically.
    """
    from mlflow_oidc_auth.db.models import (
        SqlGatewayEndpointPermission,
        SqlGroup,
        SqlMCPServerPermission,
        SqlRegisteredModelGroupPermission,
        SqlRegisteredModelPermission,
        SqlUser,
    )
    from mlflow_oidc_auth.utils.grant_workspace import UNRESOLVED_WORKSPACE

    tables = [
        (SqlRegisteredModelPermission, "name"),
        (SqlGatewayEndpointPermission, "endpoint_id"),
        (SqlMCPServerPermission, "name"),
    ]
    with store.ManagedSessionMaker(read_only=False) as session:
        user_ids = {u.username: u.id for u in session.query(SqlUser).filter(SqlUser.username.in_(USERS)).all()}
        group_ids = [g.id for g in session.query(SqlGroup).filter(SqlGroup.group_name.in_(GROUPS)).all()]
        for model, column in tables:
            for user in USERS:
                for name in rng.sample(NAMES, 2):
                    for workspace in rng.sample([None, None, UNRESOLVED_WORKSPACE, "default"], rng.randint(1, 3)):
                        try:
                            with session.begin_nested():
                                session.add(model(**{column: name, "user_id": user_ids[user], "permission": rng.choice(PERMISSIONS), "workspace": workspace}))
                        except IntegrityError:
                            pass  # a second ``default`` grant on the same name
        for group_id in group_ids:
            for name in rng.sample(NAMES, 2):
                for workspace in rng.sample([None, None, UNRESOLVED_WORKSPACE], rng.randint(1, 2)):
                    session.add(SqlRegisteredModelGroupPermission(name=name, group_id=group_id, permission=rng.choice(PERMISSIONS), workspace=workspace))
                    session.flush()
    from mlflow_oidc_auth.utils.permissions import flush_permission_cache

    flush_permission_cache()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A real store, made the singleton, plus a fake tracking store the resolvers both read."""
    import mlflow_oidc_auth.store as store_module
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    monkeypatch.delenv("MLFLOW_WORKSPACE", raising=False)  # the served workspace is not the environment's
    from mlflow_oidc_auth.utils import permissions
    from mlflow_oidc_auth.utils.workspace_cache import flush_workspace_cache

    store = SqlAlchemyStore()
    store.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    monkeypatch.setattr(sys.modules[__name__], "_REAL_STORE", store_module.store)
    monkeypatch.setattr(store_module, "store", store)
    tracking = FakeTrackingStore(EXPERIMENTS)
    monkeypatch.setattr(permissions, "_get_tracking_store", lambda: tracking)
    permissions.flush_permission_cache()
    flush_workspace_cache()
    yield store, (lambda: tracking)
    permissions.flush_permission_cache()
    flush_workspace_cache()
    store.engine.dispose()


def _modes():
    """``(workspaces enabled, workspace the request names)`` pairs to evaluate in."""
    yield False, None
    for workspace in [None] + WORKSPACES:
        yield True, workspace


def _resources():
    """``(resource type, resource id, scorer name)`` of every resource, plus some that do not exist."""
    for experiment_id in list(EXPERIMENTS) + ["99"]:
        yield "experiment", experiment_id, None
    for resource_type in NAME_KEYED:
        for name in NAMES + ["missing"]:
            yield resource_type, name, None
    for experiment_id, scorer in SCORERS + [("1", "beta-1"), ("99", "alpha-s")]:
        yield "scorer", experiment_id, scorer


@pytest.mark.parametrize("seed", range(10))
def test_resolve_matches_pre_refactor_resolve_permission(world, seed):
    """For every (user, resource, workspace), ``grant_context.resolve`` equals the oracle."""
    store, tracking = world
    rng = random.Random(seed)
    _random_grants(store, rng)
    if seed % 3 == 0:
        _legacy_grants(store, rng)
    order = ["user", "group", "regex", "group-regex"]
    if seed % 2:
        rng.shuffle(order)
    default = rng.choice(["NO_PERMISSIONS", "READ", "MANAGE"])

    compared = 0
    with patch.object(config, "PERMISSION_SOURCE_ORDER", order), patch.object(config, "DEFAULT_MLFLOW_PERMISSION", default):
        for enabled, request_workspace in _modes():
            with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", enabled):
                grant_context.flush_grant_contexts()
                for user in USERS:
                    with as_request(user, request_workspace):
                        # A single-check context (direct grants by SQL) and a bulk one (in memory).
                        for bulk in (False, True):
                            ctx = load_grant_context(user, bulk=bulk)
                            for resource_type, resource_id, scorer in _resources():
                                kwargs = {"scorer_name": scorer} if scorer else {}
                                expected = oracle_resolve_permission(store, tracking, resource_type, resource_id, user, **kwargs)
                                actual = resolve(ctx, resource_type, resource_id, name=scorer)
                                assert actual == expected, (seed, bulk, enabled, request_workspace, user, resource_type, resource_id, scorer)
                                compared += 1
                                if resource_type == "experiment":
                                    # The caller holds the entity: MLflow found it in the request's workspace.
                                    try:
                                        entity = tracking().get_experiment(resource_id)
                                    except MlflowException:
                                        continue
                                    actual = resolve(ctx, "experiment", resource_id, name=entity.name, resource_workspace=entity.workspace)
                                    assert actual == expected, (seed, bulk, enabled, request_workspace, user, resource_id, "entity")
    assert compared > 1000


@pytest.mark.parametrize("seed", range(4))
def test_resolve_permission_matches_pre_refactor(world, seed):
    """The public single-resource entry point, with its result cache, agrees with the oracle too."""
    from mlflow_oidc_auth.utils.permissions import flush_permission_cache, resolve_permission

    store, tracking = world
    _random_grants(store, random.Random(1000 + seed))
    for enabled, request_workspace in _modes():
        with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", enabled):
            flush_permission_cache()
            for user in USERS:
                with as_request(user, request_workspace):
                    for resource_type, resource_id, scorer in _resources():
                        kwargs = {"scorer_name": scorer} if scorer else {}
                        expected = oracle_resolve_permission(store, tracking, resource_type, resource_id, user, **kwargs)
                        assert resolve_permission(resource_type, resource_id, user, **kwargs) == expected


# ---------------------------------------------------------------------------
# Required negative tests
# ---------------------------------------------------------------------------


def test_batch_denies_experiment_outside_request_workspace(world):
    """MANAGE on the request workspace does not reach an experiment of another workspace (batch path).

    The batch path used to apply the workspace fallback without checking that the experiment was in
    the request's workspace; it now judges each experiment by its own ``workspace``.
    """
    from mlflow_oidc_auth.utils.batch_permissions import batch_resolve_experiment_permissions, filter_manageable_experiments

    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("ws-a", "alice", "MANAGE")
    outside = SimpleNamespace(experiment_id="7", name="theirs", workspace="ws-b")
    inside = SimpleNamespace(experiment_id="8", name="ours", workspace="ws-a")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        patch("mlflow.utils.workspace_context.get_request_workspace", return_value="ws-a"),
        as_request("alice", "ws-a"),
    ):
        results = batch_resolve_experiment_permissions("alice", [outside, inside])
        manageable = filter_manageable_experiments("alice", [outside, inside])

    assert results["7"] == PermissionResult(NO_PERMISSIONS, "workspace-deny")
    assert results["7"].permission.can_read is False
    # Control: the same grant does reach an experiment of the request's workspace.
    assert results["8"].kind == "workspace" and results["8"].permission.can_manage
    assert manageable == [inside]


@contextmanager
def _deny_by_default():
    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", False),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        patch.object(config, "PERMISSION_SOURCE_ORDER", ["user", "group", "regex", "group-regex"]),
    ):
        yield


def _cached_section_keys():
    return [key for key in grant_context._get_section_cache()._cache.keys()]


def test_revoke_invalidates_context(world):
    """A cached context never outlives a revoked group grant."""
    from mlflow_oidc_auth.utils.permissions import resolve_permission

    store, _ = world
    store.create_user("alice", "Alice")
    store.populate_groups(["team"])
    store.set_user_groups("alice", ["team"])
    store.create_group_experiment_permission("team", "1", "MANAGE")

    with _deny_by_default():
        assert resolve_permission("experiment", "1", "alice").permission.can_manage
        assert resolve(load_grant_context("alice", bulk=True), "experiment", "1", name="alpha-1").permission.can_manage
        assert _cached_section_keys(), "precondition: the context is cached"

        store.delete_group_experiment_permission("team", "1")

        assert resolve_permission("experiment", "1", "alice") == PermissionResult(NO_PERMISSIONS, "fallback")
        assert resolve(load_grant_context("alice", bulk=True), "experiment", "1", name="alpha-1") == PermissionResult(NO_PERMISSIONS, "fallback")


@pytest.mark.parametrize("removal", ["remove_user_from_group", "set_user_groups"])
def test_membership_removal_invalidates_context(world, removal):
    """Leaving a group drops that group's grants from every cached context at once."""
    from mlflow_oidc_auth.utils.permissions import resolve_permission

    store, _ = world
    store.create_user("alice", "Alice")
    store.populate_groups(["team", "other"])
    store.set_user_groups("alice", ["team", "other"])
    store.create_group_model_permission("team", "alpha-1", "EDIT")
    store.create_group_experiment_regex_permission("team", ".*", 1, "READ")

    with _deny_by_default():
        assert resolve_permission("registered_model", "alpha-1", "alice").permission.can_update
        assert resolve(load_grant_context("alice", bulk=True), "registered_model", "alpha-1").permission.can_update
        assert resolve(load_grant_context("alice", bulk=True), "experiment", "1", name="alpha-1").kind == "group-regex"

        if removal == "remove_user_from_group":
            store.remove_user_from_group("alice", "team")
        else:
            store.set_user_groups("alice", ["other"])

        assert resolve_permission("registered_model", "alpha-1", "alice") == PermissionResult(NO_PERMISSIONS, "fallback")
        ctx = load_grant_context("alice", bulk=True)
        assert resolve(ctx, "registered_model", "alpha-1") == PermissionResult(NO_PERMISSIONS, "fallback")
        assert resolve(ctx, "experiment", "1", name="alpha-1") == PermissionResult(NO_PERMISSIONS, "fallback")


def test_unchanged_membership_sync_keeps_the_context(world):
    """A login that re-syncs the same groups changes nothing, so it flushes nothing (issue #456)."""
    store, _ = world
    store.create_user("alice", "Alice")
    store.populate_groups(["team"])
    store.set_user_groups("alice", ["team"])
    store.create_group_model_permission("team", "alpha-1", "EDIT")

    with _deny_by_default():
        resolve(load_grant_context("alice", bulk=True), "registered_model", "alpha-1")
        before = _cached_section_keys()
        store.set_user_groups("alice", ["team"])
        assert _cached_section_keys() == before != []


def test_no_permissions_grant_beats_lower_source(world):
    """Pins NO_PERMISSIONS handling within and across sources, as the oracle has it.

    - Across sources the configured order decides: a user grant of NO_PERMISSIONS denies whatever
      the group grants, and a READ user grant is not cut down by a group NO_PERMISSIONS.
    - Within a source NO_PERMISSIONS outranks everything: across groups, and among the patterns
      of the best priority tier. A better-priority pattern still beats a worse-priority denial.
    - A grant of NO_PERMISSIONS is final: the workspace permission never overrides it.
    """
    store, tracking = world
    for user in ("deny-user", "read-user", "groups", "tier", "priority", "ws"):
        store.create_user(user, user)
    store.populate_groups(["managers", "blocked", "readers"])
    store.set_user_groups("deny-user", ["managers"])
    store.set_user_groups("read-user", ["blocked"])
    store.set_user_groups("groups", ["managers", "blocked"])
    store.set_user_groups("tier", ["managers"])
    store.create_group_experiment_permission("managers", "1", "MANAGE")
    store.create_group_experiment_permission("blocked", "1", "NO_PERMISSIONS")
    store.create_experiment_permission("1", "deny-user", "NO_PERMISSIONS")
    store.create_experiment_permission("1", "read-user", "READ")
    store.create_registered_model_regex_permission("^alpha", 1, "MANAGE", "tier")
    store.create_registered_model_regex_permission(".*", 1, "NO_PERMISSIONS", "tier")
    store.create_registered_model_regex_permission("^alpha", 1, "READ", "priority")
    store.create_registered_model_regex_permission(".*", 2, "NO_PERMISSIONS", "priority")
    store.create_experiment_permission("3", "ws", "NO_PERMISSIONS")
    store.create_workspace_permission("default", "ws", "MANAGE")

    cases = [
        ("deny-user", "experiment", "1", NO_PERMISSIONS, "user"),
        ("read-user", "experiment", "1", get_permission("READ"), "user"),
        ("groups", "experiment", "1", NO_PERMISSIONS, "group"),
        ("tier", "registered_model", "alpha-1", NO_PERMISSIONS, "regex"),
        ("priority", "registered_model", "alpha-1", get_permission("READ"), "regex"),
    ]
    with _deny_by_default():
        for user, resource_type, resource_id, permission, kind in cases:
            with as_request(user, None):
                expected = oracle_resolve_permission(store, tracking, resource_type, resource_id, user)
                actual = resolve(load_grant_context(user), resource_type, resource_id)
            assert actual == expected == PermissionResult(permission, kind), user

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        as_request("ws", "default"),
    ):
        expected = oracle_resolve_permission(store, tracking, "experiment", "3", "ws")
        actual = resolve(load_grant_context("ws"), "experiment", "3", name="alpha-3", resource_workspace="default")
        # Control: an experiment without a grant of its own does take the workspace MANAGE.
        other = resolve(load_grant_context("ws"), "experiment", "5", name="other", resource_workspace="default")
    assert actual == expected == PermissionResult(NO_PERMISSIONS, "user")
    assert other.kind == "workspace" and other.permission.can_manage


def test_pattern_grant_does_not_cross_into_entity_workspace(world):
    """An entity of another workspace gets nothing, whatever source would match it.

    alice holds a ``.*`` MANAGE pattern for ws-a and a direct grant on the experiment. A request in
    ws-a handed the entity of an experiment in ws-b must not read either for it: grant reads and
    pattern scope belong to the request's workspace.
    """
    from mlflow_oidc_auth.utils.batch_permissions import batch_resolve_experiment_permissions

    store, _ = world
    store.create_user("alice", "Alice")
    with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True), as_request("admin", "ws-a"):
        store.create_experiment_regex_permission(".*", 1, "MANAGE", "alice")
    store.create_experiment_permission("2", "alice", "MANAGE")
    foreign = SimpleNamespace(experiment_id="2", name="beta-2", workspace="ws-b")
    local = SimpleNamespace(experiment_id="1", name="alpha-1", workspace="ws-a")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        patch("mlflow.utils.workspace_context.get_request_workspace", return_value="ws-a"),
        as_request("alice", "ws-a"),
    ):
        for bulk in (False, True):
            ctx = load_grant_context("alice", bulk=bulk)
            denied = resolve(ctx, "experiment", "2", name="beta-2", resource_workspace="ws-b")
            assert denied == PermissionResult(NO_PERMISSIONS, "workspace-deny"), bulk
            # Control: the same pattern does reach an experiment of the request's workspace.
            assert resolve(ctx, "experiment", "1", name="alpha-1", resource_workspace="ws-a").kind == "regex"
        results = batch_resolve_experiment_permissions("alice", [foreign, local])

    assert results["2"] == PermissionResult(NO_PERMISSIONS, "workspace-deny")
    assert results["1"].kind == "regex" and results["1"].permission.can_manage


def test_entity_workspace_patterns_scope_to_the_entitys_workspace(world):
    """An entity of another workspace the caller can read is judged by that workspace's patterns.

    alice reads ws-b. A pattern scoped to ws-a must not grant on a ws-b experiment, and a ws-b
    NO_PERMISSIONS pattern must deny it despite the READ alice holds on ws-b.
    """
    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("ws-b", "alice", "READ")
    with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True), as_request("admin", "ws-a"):
        store.create_experiment_regex_permission("^beta", 1, "MANAGE", "alice")
    with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True), as_request("admin", "ws-b"):
        store.create_experiment_regex_permission("^gamma", 1, "NO_PERMISSIONS", "alice")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        patch("mlflow.utils.workspace_context.get_request_workspace", return_value="ws-a"),
        as_request("alice", "ws-a"),
    ):
        for bulk in (False, True):
            ctx = load_grant_context("alice", bulk=bulk)
            # The ws-a pattern matches the name but belongs to another workspace: ws-b's READ applies.
            beta = resolve(ctx, "experiment", "7", name="beta-7", resource_workspace="ws-b")
            assert beta.kind == "workspace" and beta.permission.name == "READ", bulk
            # The ws-b denial pattern outranks the READ alice holds on ws-b.
            gamma = resolve(ctx, "experiment", "8", name="gamma-8", resource_workspace="ws-b")
            assert gamma == PermissionResult(NO_PERMISSIONS, "regex"), bulk


def test_a_pattern_match_never_logs_the_resource_name(caplog):
    """The matcher's debug line names the pattern, never the resource (a gateway secret's name)."""
    import logging

    from mlflow_oidc_auth.utils.grant_context import best_matching_regex, logger

    rule = SimpleNamespace(id=42, regex="^prod-", priority=1, permission="USE", workspace="*")
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        assert best_matching_regex([rule], "prod-openai-key", "gateway name", "*") is rule
    assert "prod-openai-key" not in caplog.text
    assert "42" in caplog.text


@pytest.mark.parametrize("delete", ["delete_user", "delete_user_with_hook"])
def test_deleted_user_grants_do_not_reach_a_recreated_account(world, delete):
    """A user re-created under a deleted user's name within the TTL starts with no grants."""
    from mlflow_oidc_auth.utils.permissions import resolve_permission

    store, _ = world
    store.create_user("alice", "Alice")
    store.populate_groups(["team"])
    store.set_user_groups("alice", ["team"])
    store.create_group_model_permission("team", "alpha-1", "MANAGE")
    store.create_registered_model_regex_permission("^beta", 1, "MANAGE", "alice")

    with _deny_by_default():
        ctx = load_grant_context("alice", bulk=True)
        assert resolve(ctx, "registered_model", "alpha-1").permission.can_manage
        assert resolve_permission("registered_model", "beta-2", "alice").permission.can_manage
        assert _cached_section_keys(), "precondition: alice's grants are cached"

        if delete == "delete_user":
            store.delete_user("alice", admin_override=True)
        else:
            store.delete_user_with_hook("alice", lambda session, user: None, admin_override=True)
        store.create_user("alice", "Alice again")

        assert resolve(load_grant_context("alice", bulk=True), "registered_model", "alpha-1") == PermissionResult(NO_PERMISSIONS, "fallback")
        assert resolve_permission("registered_model", "beta-2", "alice") == PermissionResult(NO_PERMISSIONS, "fallback")


@pytest.mark.parametrize("delete", ["delete_user", "delete_user_with_hook"])
def test_deleted_user_workspace_grant_does_not_reach_a_recreated_account(world, delete):
    """alice's cached MANAGE on ``finance`` is gone the moment alice is deleted and re-created."""
    from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("finance", "alice", "MANAGE")
    with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True):
        assert get_workspace_permission_cached("alice", "finance").can_manage, "precondition: the grant is cached"

        if delete == "delete_user":
            store.delete_user("alice", admin_override=True)
        else:
            store.delete_user_with_hook("alice", lambda session, user: None, admin_override=True)
        store.create_user("alice", "Alice again")

        assert get_workspace_permission_cached("alice", "finance") is None
        with as_request("alice", "finance"):
            ctx = load_grant_context("alice", bulk=True)
            assert resolve(ctx, "registered_model", "alpha-1") == PermissionResult(NO_PERMISSIONS, "workspace-deny")


# ---------------------------------------------------------------------------
# Lists agree with single checks (issue #480)
# ---------------------------------------------------------------------------


def _manageable_both_ways(username: str, experiment_id: str):
    """``{resource: (single check, list/batch decision)}`` for one resource of each batch-covered type.

    The experiment is one of the request's own workspace, as a list of that request holds.
    """
    from mlflow_oidc_auth.utils import permissions
    from mlflow_oidc_auth.utils.batch_permissions import (
        filter_manageable_experiments,
        filter_manageable_gateway_endpoints,
        filter_manageable_gateway_model_definitions,
        filter_manageable_gateway_secrets,
        filter_manageable_models,
        filter_manageable_prompts,
    )

    name, workspace = EXPERIMENTS[experiment_id]
    experiment = SimpleNamespace(experiment_id=experiment_id, name=name, workspace=workspace)
    named = SimpleNamespace(name="alpha-1")
    return {
        "experiment": (permissions.can_manage_experiment(experiment_id, username), bool(filter_manageable_experiments(username, [experiment]))),
        "registered_model": (permissions.can_manage_registered_model("alpha-1", username), bool(filter_manageable_models(username, [named]))),
        "prompt": (permissions.effective_prompt_permission("alpha-1", username).permission.can_manage, bool(filter_manageable_prompts(username, [named]))),
        "gateway_endpoint": (
            permissions.can_manage_gateway_endpoint("alpha-1", username),
            bool(filter_manageable_gateway_endpoints(username, [{"name": "alpha-1"}])),
        ),
        "gateway_secret": (
            permissions.can_manage_gateway_secret("alpha-1", username),
            bool(filter_manageable_gateway_secrets(username, [{"secret_name": "alpha-1"}])),
        ),
        "gateway_model_definition": (
            permissions.can_manage_gateway_model_definition("alpha-1", username),
            bool(filter_manageable_gateway_model_definitions(username, [{"name": "alpha-1"}])),
        ),
    }


@pytest.mark.parametrize("experiment_id", ["3"])  # in "default", the workspace MLflow serves
@pytest.mark.parametrize("default", ["NO_PERMISSIONS", "MANAGE"])
@pytest.mark.parametrize("granted", [True, False])
def test_header_less_list_matches_single_check(world, default, granted, experiment_id):
    """A header-less request is judged in the same workspace by every list and its single check.

    MLflow serves such a request from the provider's default workspace ("default" here), which the
    batch path used to apply the workspace fallback in; the single checks apply none, so a caller
    with MANAGE on "default" saw a resource in a list that its follow-up action then refused.
    """
    store, _ = world
    store.create_user("alice", "Alice")
    if granted:
        store.create_workspace_permission("default", "alice", "MANAGE")
    store.create_workspace_permission("ws-a", "alice", "MANAGE")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", default),
        patch("mlflow.utils.workspace_context.get_request_workspace", return_value="default"),
        as_request("alice", None),
    ):
        decisions = _manageable_both_ways("alice", experiment_id)

    for resource, (single, listed) in decisions.items():
        # Without READ on the served workspace a list is narrower than the single check (it follows MLflow's
        # own search); with it, the list is what the single check allows.
        assert listed == (single and granted), resource
        # No workspace grant, on "default" or on the experiment's own workspace, is a fallback of a
        # request that names no workspace: only the global default decides.
        assert single == (default == "MANAGE"), resource


@pytest.mark.parametrize("default", ["READ", "MANAGE"])
@pytest.mark.parametrize("workspace_grant", [None, "NO_PERMISSIONS"])
def test_header_less_list_is_empty_without_read_on_the_served_workspace(world, default, workspace_grant):
    """A raised global default never names resources of a workspace the caller cannot read (as MLflow's search)."""
    store, _ = world
    store.create_user("alice", "Alice")
    if workspace_grant:
        store.create_workspace_permission("default", "alice", workspace_grant)

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", default),
        as_request("alice", None),
    ):
        decisions = _manageable_both_ways("alice", "3")

    assert not any(listed for _, listed in decisions.values()), decisions  # every list, gateway resources included


@pytest.mark.parametrize(
    ("workspace_permission", "default", "expected"),
    [
        ("READ", "MANAGE", False),  # capped at the caller's READ on the served workspace, as before: never wider than main
        ("READ", "NO_PERMISSIONS", False),
        ("MANAGE", "READ", False),  # capped at the global default
        ("MANAGE", "MANAGE", True),
        ("EDIT", "MANAGE", False),
    ],
)
def test_header_less_list_is_the_lower_of_the_default_and_the_served_permission(world, workspace_permission, default, expected):
    """With READ on the served workspace, an ungranted resource is manageable only if both allow it (every list type)."""
    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("default", "alice", workspace_permission)

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", default),
        as_request("alice", None),
    ):
        decisions = _manageable_both_ways("alice", "3")

    for resource, (single, listed) in decisions.items():
        assert listed is expected, resource
        assert not listed or single, resource  # a served-workspace row is never listed beyond the single check


def test_header_less_list_shows_at_most_the_served_permission(world):
    from mlflow_oidc_auth.utils.batch_permissions import batch_resolve_model_permissions

    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("default", "alice", "READ")
    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "MANAGE"),
        as_request("alice", None),
    ):
        result = batch_resolve_model_permissions("alice", [SimpleNamespace(name="alpha-1")])["alpha-1"]
    assert (result.kind, result.permission.name) == ("workspace", "READ")


@pytest.mark.parametrize("granted", [True, False])
def test_list_matches_single_check_in_the_workspace_the_request_names(world, granted):
    """A request that names a workspace is judged in it by lists and single checks alike; without a grant there it stays denied."""
    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("default", "alice", "MANAGE")  # never the workspace of the request
    if granted:
        store.create_workspace_permission("ws-b", "alice", "MANAGE")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        patch("mlflow.utils.workspace_context.get_request_workspace", return_value="default"),
        as_request("alice", "ws-b"),
    ):
        decisions = _manageable_both_ways("alice", "2")  # in "ws-b", the workspace the request names

    for resource, (single, listed) in decisions.items():
        assert listed == single, resource
        # Reached through the grant on ws-b, and only through it; the grant on "default" is not the request's.
        assert single == granted, resource


def test_a_request_naming_a_workspace_gets_the_workspace_fallback_from_every_list(world):
    """Lists of a request that names a workspace take the workspace's permission: kind "workspace", items listed."""
    from mlflow_oidc_auth.utils.batch_permissions import (
        batch_resolve_experiment_permissions,
        batch_resolve_model_permissions,
        batch_resolve_prompt_permissions,
        filter_manageable_models,
        filter_manageable_prompts,
    )

    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("ws-b", "alice", "MANAGE")
    named = [SimpleNamespace(name="m-1")]
    experiments = [SimpleNamespace(experiment_id="2", name="beta-2", workspace="ws-b")]

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        as_request("alice", "ws-b"),
    ):
        kinds = {
            batch_resolve_experiment_permissions("alice", experiments)["2"].kind,
            batch_resolve_model_permissions("alice", named)["m-1"].kind,
            batch_resolve_prompt_permissions("alice", named)["m-1"].kind,
        }
        assert filter_manageable_models("alice", named) == named
        assert filter_manageable_prompts("alice", named) == named
    assert kinds == {"workspace"}


def test_a_workspace_served_from_the_environment_is_the_batch_workspace(world, monkeypatch):
    """A header-less request MLflow serves from ``MLFLOW_WORKSPACE`` is judged in it, by lists and single checks alike."""
    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("env-ws", "alice", "MANAGE")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        patch("mlflow_oidc_auth.bridge.user._environment_served_workspace", return_value="env-ws"),
        as_request("alice", None),
    ):
        decisions = _manageable_both_ways("alice", "3")
        decisions.pop("experiment")  # the fake tracking store does not model MLflow serving from the variable
        from mlflow_oidc_auth.utils.batch_permissions import batch_resolve_model_permissions

        kind = batch_resolve_model_permissions("alice", [SimpleNamespace(name="alpha-1")])["alpha-1"].kind
    assert kind == "workspace"
    for resource, (single, listed) in decisions.items():
        assert listed == single, resource
    assert decisions["registered_model"] == (True, True)


@pytest.mark.parametrize(
    ("workspace_grant", "default", "expected"),
    [
        (None, "MANAGE", False),  # cannot read the entity's workspace: never widened by a permissive default
        ("NO_PERMISSIONS", "MANAGE", False),
        ("READ", "MANAGE", False),  # the caller's permission on that workspace is its fallback, as before: READ, not MANAGE
        ("EDIT", "MANAGE", False),  # never the wider global default (main: EDIT)
        ("MANAGE", "NO_PERMISSIONS", True),
        ("READ", "NO_PERMISSIONS", False),
    ],
)
def test_header_less_list_judges_an_entity_of_another_workspace_in_its_own_workspace(world, workspace_grant, default, expected):
    """Header-less, an experiment of "ws-a" (served: "default") needs read on ws-a and takes the caller's permission there (as main)."""
    from mlflow_oidc_auth.utils.batch_permissions import filter_manageable_experiments

    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("default", "alice", "READ")  # the served workspace is readable
    if workspace_grant:
        store.create_workspace_permission("ws-a", "alice", workspace_grant)
    entity = SimpleNamespace(experiment_id="1", name="alpha-1", workspace="ws-a")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", default),
        as_request("alice", None),
    ):
        assert bool(filter_manageable_experiments("alice", [entity])) is expected


@pytest.mark.parametrize("kind", ["user", "group", "regex"])
def test_header_less_list_keeps_explicit_grants_without_read_on_the_served_workspace(world, kind):
    """Only the global default is gated: a caller's own grant is listed, as the single check allows it (and as main did)."""
    store, _ = world
    store.create_user("alice", "Alice")
    with patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True), as_request("alice", None):
        if kind == "user":
            store.create_experiment_permission("3", "alice", "MANAGE")
            store.create_registered_model_permission("alpha-1", "alice", "MANAGE")
            store.create_gateway_endpoint_permission("alpha-1", "alice", "MANAGE")
            store.create_gateway_secret_permission("alpha-1", "alice", "MANAGE")
            store.create_gateway_model_definition_permission("alpha-1", "alice", "MANAGE")
            granted = {"experiment", "registered_model", "prompt", "gateway_endpoint", "gateway_secret", "gateway_model_definition"}
        elif kind == "group":
            store.populate_groups(["g"])
            store.set_user_groups("alice", ["g"])
            store.create_group_experiment_permission("g", "3", "MANAGE")
            store.create_group_model_permission("g", "alpha-1", "MANAGE")
            store.create_group_gateway_endpoint_permission("g", "alpha-1", "MANAGE")
            granted = {"experiment", "registered_model", "prompt", "gateway_endpoint"}
        else:
            store.create_experiment_regex_permission(".*", 1, "MANAGE", "alice")
            store.create_registered_model_regex_permission(".*", 1, "MANAGE", "alice")
            store.create_prompt_regex_permission(".*", 1, "MANAGE", "alice")
            store.create_gateway_endpoint_regex_permission(".*", 1, "MANAGE", "alice")
            granted = {"experiment", "registered_model", "prompt", "gateway_endpoint"}

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "NO_PERMISSIONS"),
        as_request("alice", None),
    ):
        decisions = _manageable_both_ways("alice", "3")  # alice holds no workspace grant at all

    for resource, (single, listed) in decisions.items():
        assert listed == single, resource
        if resource in granted:
            assert listed, resource


def test_a_list_does_not_count_default_permission_fallbacks(world, monkeypatch):
    """A list resolves resources the caller did not name: it records no fallback (single checks do)."""
    from mlflow_oidc_auth.utils import permissions
    from mlflow_oidc_auth.utils.batch_permissions import filter_manageable_experiments, filter_manageable_gateway_endpoints, filter_manageable_models

    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("default", "alice", "MANAGE")
    counts = {}
    monkeypatch.setattr(permissions, "_FALLBACK_COUNTS", counts)
    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "MANAGE"),
        as_request("alice", None),
    ):
        experiments = [SimpleNamespace(experiment_id="3", name="alpha-3", workspace="default")]
        assert filter_manageable_experiments("alice", experiments)
        assert filter_manageable_models("alice", [SimpleNamespace(name="alpha-1")])
        assert filter_manageable_gateway_endpoints("alice", [{"name": "alpha-1"}])
        assert counts == {}

        assert permissions.can_manage_experiment("3", "alice")
        assert permissions.can_manage_registered_model("alpha-1", "alice")
        assert counts == {"experiment": 1, "registered_model": 1}


@pytest.mark.parametrize("workspace_permission", [None, "NO_PERMISSIONS", "READ"])
@pytest.mark.parametrize("served", ["default", "ws-x"])
def test_the_list_gate_and_the_search_gate_use_the_same_served_workspace(world, served, workspace_permission, monkeypatch):
    """``served_scope_denied`` answers as MLflow-search's ``_search_scope_denied`` does, whatever MLflow serves."""
    import mlflow_oidc_auth.store as store_module

    # The hooks bind the store singleton when first imported: import them with the real singleton in
    # place, never this test's store, so no later test inherits it.
    with monkeypatch.context() as patched:
        patched.setattr(store_module, "store", _REAL_STORE)
        from mlflow_oidc_auth.hooks import after_request

    store, _ = world
    store.create_user("alice", "Alice")
    if workspace_permission:
        store.create_workspace_permission(served, "alice", workspace_permission)
    store.create_workspace_permission("elsewhere", "alice", "MANAGE")

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch("mlflow.utils.workspace_context.get_request_workspace", return_value=None if served == "default" else served),
        as_request("alice", None),
    ):
        ctx = load_grant_context("alice", bulk=True)
        with patch.object(after_request, "_request_grant_context", return_value=ctx):
            assert ctx.served_scope_denied() == after_request._search_scope_denied("alice") == (workspace_permission != "READ")


@pytest.mark.parametrize("found", [True, False])
def test_header_less_list_asks_mlflow_where_an_entity_without_a_workspace_lives(world, found):
    """An experiment entity naming no workspace is listed only if MLflow finds it in the served workspace (as main)."""
    from mlflow_oidc_auth.utils.batch_permissions import filter_manageable_experiments

    store, _ = world
    store.create_user("alice", "Alice")
    store.create_workspace_permission("default", "alice", "MANAGE")
    entity = SimpleNamespace(experiment_id="3", name="alpha-3")  # no ``workspace``

    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "MANAGE"),
        patch("mlflow_oidc_auth.utils.permissions._experiment_in_request_workspace", return_value=found) as lookup,
        as_request("alice", None),
    ):
        assert bool(filter_manageable_experiments("alice", [entity])) is found
    lookup.assert_called_once_with("3")


def test_with_workspaces_off_a_list_counts_default_permission_fallbacks_as_before(world, monkeypatch):
    """Only a header-less list with workspaces on is exempt from the fallback counters."""
    from mlflow_oidc_auth.utils import permissions
    from mlflow_oidc_auth.utils.batch_permissions import filter_manageable_models

    store, _ = world
    store.create_user("alice", "Alice")
    counts = {}
    monkeypatch.setattr(permissions, "_FALLBACK_COUNTS", counts)
    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", False),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "MANAGE"),
        as_request("alice", None),
    ):
        assert filter_manageable_models("alice", [SimpleNamespace(name="alpha-1")])
    assert counts == {"registered_model": 1}


@pytest.mark.parametrize("source", ["provider-default", "environment", "padded-environment", "nothing"])
def test_the_served_workspace_is_the_one_mlflows_search_runs_in(world, monkeypatch, source):
    """A header-less request reads grants and gates lists in the workspace MLflow's search uses, normalized."""
    from mlflow.utils.workspace_utils import resolve_entity_workspace_name

    store, _ = world
    store.create_user("alice", "Alice")
    expected = {"provider-default": "ws-x", "environment": "ws-x", "padded-environment": "ws-x", "nothing": "default"}[source]
    store.create_workspace_permission(expected, "alice", "READ")
    if source == "environment":
        monkeypatch.setenv("MLFLOW_WORKSPACE", "ws-x")
    elif source == "padded-environment":
        monkeypatch.setenv("MLFLOW_WORKSPACE", " ws-x ")
    provider = patch("mlflow.utils.workspace_context.get_request_workspace", return_value="ws-x") if source == "provider-default" else nullcontext()
    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        provider,
        as_request("alice", None),
    ):
        ctx = load_grant_context("alice", bulk=True)
        assert ctx.served_workspace() == ctx.grant_workspace == resolve_entity_workspace_name(None) == expected
        assert not ctx.served_scope_denied()


def test_gateway_lists_are_deliberately_narrower_than_the_single_check_without_served_read(world):
    """DEFAULT=MANAGE and no READ on the served workspace: the single check allows, the list omits (never wider than before)."""
    from mlflow_oidc_auth.utils import permissions
    from mlflow_oidc_auth.utils.batch_permissions import (
        filter_manageable_gateway_endpoints,
        filter_manageable_gateway_model_definitions,
        filter_manageable_gateway_secrets,
    )

    store, _ = world
    store.create_user("alice", "Alice")
    with (
        patch.object(config, "MLFLOW_ENABLE_WORKSPACES", True),
        patch.object(config, "DEFAULT_MLFLOW_PERMISSION", "MANAGE"),
        as_request("alice", None),
    ):
        assert permissions.can_manage_gateway_endpoint("alpha-1", "alice")
        assert permissions.can_manage_gateway_secret("alpha-1", "alice")
        assert permissions.can_manage_gateway_model_definition("alpha-1", "alice")
        assert filter_manageable_gateway_endpoints("alice", [{"name": "alpha-1"}]) == []
        assert filter_manageable_gateway_secrets("alice", [{"secret_name": "alpha-1"}]) == []
        assert filter_manageable_gateway_model_definitions("alice", [{"name": "alpha-1"}]) == []
