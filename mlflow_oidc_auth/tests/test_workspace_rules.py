"""Group → workspace rules (issue #418) against the real store, through the callers.

Groups arrive through SCIM, the admin API and a login; each is driven through its real entry point
with the real ``AuthMiddleware`` and a SQLite store, so these tests show a rule firing where groups
actually arrive — not just that the engine works when called. MLflow's workspace store is the one
stub: a set of workspace names that exist.

The failure modes pinned here are the issue's: a rule overwriting or removing a manual grant, a
partner provider's group matching a tenant's rule, and a rule that fails taking a login with it.
"""

import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import (
    INTERNAL_ERROR,
    INVALID_PARAMETER_VALUE,
    PERMISSION_DENIED,
    RESOURCE_ALREADY_EXISTS,
    RESOURCE_DOES_NOT_EXIST,
    TEMPORARILY_UNAVAILABLE,
)
from mlflow.store.workspace.abstract_store import WorkspaceNameValidator
from starlette.middleware.sessions import SessionMiddleware

import mlflow_oidc_auth.store as store_module
from mlflow_oidc_auth import audit, workspace_rules
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.exceptions import register_exception_handlers
from mlflow_oidc_auth.middleware import AuthMiddleware
from mlflow_oidc_auth.ownership import Enforcement
from mlflow_oidc_auth.provider_registry import ProviderConfig
from mlflow_oidc_auth.tests.scim.conftest import basic
from mlflow_oidc_auth.tests.token_helpers import set_known_token

ADMIN = "rules-admin@example.com"
ADMIN_PASSWORD = "rules-suite-admin"  # not a credential: only ever seeded into a tmp_path database
ALICE = "alice@example.com"
RULES = "/api/3.0/mlflow/workspace-rules"
GROUPS = "/api/2.0/mlflow/permissions/groups"
SCIM_GROUPS = "/scim/v2/Groups"
WORKSPACES = {"acme", "beta", "gamma", "default"}
TENANT_PATTERN = r"^team-(?P<ws>[a-z0-9-]+)$"


class _WorkspaceStore:
    """MLflow's workspace store, reduced to the calls rules make.

    ``create_workspace`` runs MLflow's own ``WorkspaceNameValidator`` rather than a copy of its rules,
    so a change to what MLflow accepts shows up here. ``create_error`` makes it raise instead.
    """

    def __init__(self, names):
        self.names = set(names)
        self.create_calls = []
        self.get_calls = []
        self.create_error = None

    def get_workspace(self, name):
        self.get_calls.append(name)
        if "\x00" in name:
            raise ValueError("A string literal cannot contain NUL (0x00) characters.")  # what psycopg raises
        if name not in self.names:
            raise MlflowException(f"Workspace '{name}' not found", RESOURCE_DOES_NOT_EXIST)
        return SimpleNamespace(name=name)

    def create_workspace(self, workspace):
        self.create_calls.append(workspace.name)
        if self.create_error is not None:
            raise self.create_error
        WorkspaceNameValidator.validate(workspace.name)
        if workspace.name in self.names:
            raise MlflowException(f"Workspace '{workspace.name}' already exists", RESOURCE_ALREADY_EXISTS)
        self.names.add(workspace.name)
        return SimpleNamespace(name=workspace.name)


@pytest.fixture
def store(tmp_path, monkeypatch):
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore
    from mlflow_oidc_auth.utils import workspace_cache

    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
    monkeypatch.setattr(config, "WORKSPACE_RULES_MAX_PERMISSION", "EDIT")
    monkeypatch.setattr(config, "MANAGED_BY_ENFORCEMENT", Enforcement.REPORT)
    monkeypatch.setattr(config, "OIDC_GROUP_NAME", ["mlflow-users"])
    monkeypatch.setattr(config, "OIDC_ADMIN_GROUP_NAME", ["mlflow-admins"])
    s = SqlAlchemyStore()
    s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    s.create_user(ADMIN, "Admin", is_admin=True)
    set_known_token(s, ADMIN, ADMIN_PASSWORD)
    previous = object.__getattribute__(store_module.store, "_instance")
    object.__setattr__(store_module.store, "_instance", s)
    workspace_cache.flush_workspace_cache()
    yield s
    workspace_cache.flush_workspace_cache()
    object.__setattr__(store_module.store, "_instance", previous)
    s.engine.dispose()


@pytest.fixture(autouse=True)
def mlflow_workspaces(monkeypatch):
    from mlflow.server import handlers

    ws_store = _WorkspaceStore(WORKSPACES)
    monkeypatch.setattr(handlers, "_get_workspace_store", lambda *a, **k: ws_store)
    # MLflow's create-handler check; the real one reads the tracking store's artifact root.
    monkeypatch.setattr(handlers, "_ensure_artifact_root_available", lambda root: None)
    return ws_store


@pytest.fixture
def audit_events():
    records = []

    class _Collector(logging.Handler):
        def emit(self, record):
            records.append(json.loads(record.getMessage()))

    logger = audit._get_audit_logger()
    handler = _Collector(level=logging.DEBUG)
    logger.addHandler(handler)
    yield records
    logger.removeHandler(handler)


@pytest.fixture
def client(store):
    from mlflow_oidc_auth.dependencies import scim_rate_limiter
    from mlflow_oidc_auth.routers.group_permissions import group_permissions_router
    from mlflow_oidc_auth.routers.scim import scim_router
    from mlflow_oidc_auth.routers.workspace_permissions import workspace_permissions_router
    from mlflow_oidc_auth.routers.workspace_rules import workspace_rules_router

    scim_rate_limiter.reset()
    application = FastAPI()
    register_exception_handlers(application)
    for router in (scim_router, group_permissions_router, workspace_permissions_router, workspace_rules_router):
        application.include_router(router)
    application.add_middleware(AuthMiddleware)
    application.add_middleware(SessionMiddleware, secret_key="test-secret-not-a-credential")
    with TestClient(application) as c:
        c.headers.update(basic(ADMIN, ADMIN_PASSWORD))
        yield c


@pytest.fixture
def scim(store):
    _, plaintext = store.create_scim_token("entra", created_by=ADMIN)
    return {"Authorization": f"Bearer {plaintext}", "Content-Type": "application/scim+json"}


def create_rule(client, *, name="tenants", pattern=TENANT_PATTERN, permission="EDIT", mode="enforce", enabled=True):
    response = client.post(RULES, json={"name": name, "pattern": pattern, "permission": permission, "mode": mode, "enabled": enabled})
    assert response.status_code == 201, response.text
    return response.json()


def group_body_minimal(name: str) -> dict:
    return {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:Group"], "displayName": name}


def grants(store) -> dict:
    """``{(workspace, group): (permission, rule_id)}`` read straight from the table."""
    from mlflow_oidc_auth.db.models import SqlGroup, SqlWorkspaceGroupPermission

    with store.ManagedSessionMaker() as session:
        rows = (
            session.query(
                SqlWorkspaceGroupPermission.workspace, SqlGroup.group_name, SqlWorkspaceGroupPermission.permission, SqlWorkspaceGroupPermission.rule_id
            )
            .join(SqlGroup, SqlGroup.id == SqlWorkspaceGroupPermission.group_id)
            .all()
        )
        return {(w, g): (p, r) for w, g, p, r in rows}


def provider(provider_id="default", **overrides):
    fields = {
        "id": provider_id,
        "type": "oidc",
        "audience": "mlflow",
        "issuer": "https://idp.invalid",
        "provisioning": "jit",
        "group_sync": "every_login",
        "group_sync_mode": "authoritative",
        "admin_source": "claims" if provider_id == "default" else "none",
    }
    fields.update(overrides)
    return ProviderConfig(**fields)


def login(username, groups, *, prov=None, workspaces=None):
    """Drive the real login path shared by the OIDC callback and the SAML ACS."""
    from mlflow_oidc_auth.routers.auth import _provision_login

    prov = prov or provider()
    userinfo = {"email": username}
    if workspaces is not None:
        userinfo["workspace"] = workspaces
    if prov.id != "default":
        userinfo["sub"] = f"sub-{username}"
    return _provision_login(prov, username=username, display_name="Alice", userinfo=userinfo, user_groups=list(groups), method="oidc")


def events(audit_events, name):
    return [e for e in audit_events if e["event"] == name]


class TestWhereGroupsArrive:
    def test_scim_created_group_matching_rule_gets_workspace_permission(self, client, store, scim):
        rule = create_rule(client)["rule"]

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-acme"))

        assert response.status_code == 201, response.text
        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule["id"])}

    def test_login_synced_group_gets_permission(self, client, store):
        rule = create_rule(client)["rule"]

        username, errors = login(ALICE, ["mlflow-users", "team-beta"])

        assert (username, errors) == (ALICE, [])
        assert grants(store) == {("beta", "team-beta"): ("EDIT", rule["id"])}
        assert store.get_user_groups_workspace_permission("beta", ALICE).permission == "EDIT"

    def test_login_applies_rules_only_to_groups_it_created(self, client, store):
        store.populate_groups(["team-acme"])
        rule_id = create_rule(client)["rule"]["id"]
        # The backfill granted team-acme; the admin removes that grant by hand. A later login that
        # merely mentions the existing group must not re-apply the rule to it.
        store.delete_workspace_group_permission("acme", "team-acme")

        login(ALICE, ["mlflow-users", "team-acme", "team-gamma"])

        assert grants(store) == {("gamma", "team-gamma"): ("EDIT", rule_id)}

    def test_admin_created_group_gets_permission(self, client, store):
        rule = create_rule(client, permission="USE")["rule"]

        response = client.post(GROUPS, json={"group_name": "team-gamma"})

        assert response.status_code == 201, response.text
        assert grants(store) == {("gamma", "team-gamma"): ("USE", rule["id"])}

    def test_non_default_provider_group_matched_on_namespaced_name(self, client, store):
        """A partner provider asserting ``team-acme`` arrives as ``partner:team-acme``: the tenant's
        rule must not match it, and only a rule written for the partner's namespace does."""
        create_rule(client)
        # Allowed to create accounts in example.com, where the deployment's own accounts are.
        partner = provider("partner", allowed_email_domains=["example.com"])

        username, errors = login(ALICE, ["mlflow-users", "team-acme"], prov=partner)

        assert (username, errors) == (ALICE, [])
        assert "partner:team-acme" in store.get_groups()
        assert grants(store) == {}, "a partner's group matched a rule written for the deployment's own names"

        partner_rule = create_rule(client, name="partner-tenants", pattern=r"^partner:team-(?P<ws>[a-z0-9-]+)$", permission="READ")["rule"]
        assert grants(store) == {("acme", "partner:team-acme"): ("READ", partner_rule["id"])}

    def test_engine_failure_does_not_fail_login(self, client, store, monkeypatch, audit_events):
        create_rule(client)

        def boom(*args, **kwargs):
            raise RuntimeError("database went away")

        monkeypatch.setattr(store, "reconcile_workspace_group_rule", boom)

        username, errors = login(ALICE, ["mlflow-users", "team-acme"])

        assert (username, errors) == (ALICE, []), "a rule failure must never refuse the login"
        assert "team-acme" in store.get_groups_for_user(ALICE)
        assert grants(store) == {}
        [failed] = events(audit_events, "workspace_rule.failed")
        assert failed["actor"] == "oidc:default" and failed["detail"]["groups"] == ["mlflow-users", "team-acme"]

    def test_engine_failure_does_not_fail_scim(self, client, store, scim, monkeypatch):
        create_rule(client)
        monkeypatch.setattr(store, "list_workspace_group_rules", lambda **kw: (_ for _ in ()).throw(RuntimeError("down")))

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-acme"))

        assert response.status_code == 201
        assert grants(store) == {}

    def test_nothing_runs_with_workspaces_disabled(self, client, store, monkeypatch):
        create_rule(client)
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)

        login(ALICE, ["mlflow-users", "team-acme"])

        assert grants(store) == {}


class TestBackfillAndModes:
    def test_backfill_on_rule_create(self, client, store):
        store.populate_groups(["team-acme", "team-beta", "unrelated"])

        body = create_rule(client)

        rule_id = body["rule"]["id"]
        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule_id), ("beta", "team-beta"): ("EDIT", rule_id)}
        assert [(c["action"], c["group"], c["applied"]) for c in body["changes"]] == [("grant", "team-acme", True), ("grant", "team-beta", True)]

    def test_report_mode_writes_nothing(self, client, store, scim):
        store.populate_groups(["team-acme"])

        body = create_rule(client, mode="report")
        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-beta"))
        login(ALICE, ["mlflow-users", "team-gamma"])

        assert grants(store) == {}
        assert [(c["action"], c["workspace"], c["applied"]) for c in body["changes"]] == [("grant", "acme", False)]

    def test_switching_to_enforce_backfills_and_back_to_report_removes(self, client, store):
        store.populate_groups(["team-acme"])
        rule_id = create_rule(client, mode="report")["rule"]["id"]

        client.patch(f"{RULES}/{rule_id}", json={"mode": "enforce"})
        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule_id)}

        body = client.patch(f"{RULES}/{rule_id}", json={"mode": "report"}).json()
        assert grants(store) == {}
        assert ("remove", "team-acme", True) in [(c["action"], c["group"], c["applied"]) for c in body["changes"]]

    def test_narrowing_a_pattern_removes_what_it_no_longer_matches(self, client, store):
        store.populate_groups(["team-acme", "team-beta"])
        rule_id = create_rule(client)["rule"]["id"]

        client.patch(f"{RULES}/{rule_id}", json={"pattern": r"^team-(?P<ws>acme)$", "permission": "READ"})

        assert grants(store) == {("acme", "team-acme"): ("READ", rule_id)}

    def test_missing_workspace_is_skipped_and_reported(self, client, store, audit_events):
        store.populate_groups(["team-nowhere", "team-acme"])

        body = create_rule(client)

        assert ("acme", "team-acme") in grants(store)
        assert ("nowhere", "team-nowhere") not in grants(store)
        skipped = [c for c in body["changes"] if c["group"] == "team-nowhere"]
        assert skipped == [
            {
                "action": "skip",
                "group": "team-nowhere",
                "workspace": "nowhere",
                "permission": "EDIT",
                "reason": "workspace does not exist",
                "previous": None,
                "applied": False,
                "rule_id": body["rule"]["id"],
            }
        ]
        [event] = events(audit_events, "workspace_rule.skipped")
        assert event["detail"] == {
            "rule_id": body["rule"]["id"],
            "workspace": "nowhere",
            "group": "team-nowhere",
            "permission": "EDIT",
            "reason": "workspace does not exist",
        }

    def test_lowering_the_ceiling_stops_an_over_ceiling_rule(self, client, store, monkeypatch):
        rule_id = create_rule(client, permission="EDIT")["rule"]["id"]
        monkeypatch.setattr(config, "WORKSPACE_RULES_MAX_PERMISSION", "READ")

        client.post(GROUPS, json={"group_name": "team-acme"})

        assert grants(store) == {}
        [line] = client.get(f"{RULES}/{rule_id}/preview").json()["changes"]
        assert (line["action"], line["reason"]) == ("skip", "permission above WORKSPACE_RULES_MAX_PERMISSION")


class TestOwnership:
    def test_manual_grant_is_never_overwritten(self, client, store, audit_events):
        store.populate_groups(["team-acme"])
        store.create_workspace_group_permission("acme", "team-acme", "READ")

        body = create_rule(client, permission="EDIT")
        rule_id = body["rule"]["id"]

        assert grants(store) == {("acme", "team-acme"): ("READ", None)}
        assert [(c["action"], c["reason"]) for c in body["changes"]] == [("skip", "manual grant")]
        assert [e["detail"]["reason"] for e in events(audit_events, "workspace_rule.skipped")] == ["manual grant"]

        client.patch(f"{RULES}/{rule_id}", json={"enabled": False})
        client.delete(f"{RULES}/{rule_id}")
        assert grants(store) == {("acme", "team-acme"): ("READ", None)}, "removing the rule touched a manual grant"

    def test_admin_edit_turns_rule_grant_manual(self, client, store):
        store.populate_groups(["team-acme"])
        rule_id = create_rule(client)["rule"]["id"]
        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule_id)}

        response = client.patch("/api/3.0/mlflow/permissions/workspaces/acme/groups/team-acme", json={"group_name": "team-acme", "permission": "READ"})
        assert response.status_code == 200, response.text
        assert grants(store) == {("acme", "team-acme"): ("READ", None)}

        client.delete(f"{RULES}/{rule_id}")
        assert grants(store) == {("acme", "team-acme"): ("READ", None)}

    def test_delete_rule_removes_only_its_grants(self, client, store, audit_events):
        store.populate_groups(["team-acme", "team-beta", "ops-gamma", "manual-beta"])
        store.create_workspace_group_permission("beta", "manual-beta", "USE")
        tenants = create_rule(client)["rule"]["id"]
        ops = create_rule(client, name="ops", pattern=r"^ops-(?P<ws>.+)$", permission="READ")["rule"]["id"]

        response = client.delete(f"{RULES}/{tenants}")

        assert response.status_code == 200
        assert grants(store) == {("gamma", "ops-gamma"): ("READ", ops), ("beta", "manual-beta"): ("USE", None)}
        assert sorted((c["group"], c["action"]) for c in response.json()["changes"]) == [("team-acme", "remove"), ("team-beta", "remove")]
        result = client.get(f"{RULES}/{tenants}")
        assert result.status_code == 404

    def test_disable_rule_removes_only_its_grants(self, client, store):
        store.populate_groups(["team-acme", "ops-gamma", "manual-beta"])
        store.create_workspace_group_permission("beta", "manual-beta", "USE")
        tenants = create_rule(client)["rule"]["id"]
        ops = create_rule(client, name="ops", pattern=r"^ops-(?P<ws>.+)$", permission="READ")["rule"]["id"]

        response = client.patch(f"{RULES}/{tenants}", json={"enabled": False})

        assert response.status_code == 200
        assert grants(store) == {("gamma", "ops-gamma"): ("READ", ops), ("beta", "manual-beta"): ("USE", None)}

        client.patch(f"{RULES}/{tenants}", json={"enabled": True})
        assert grants(store)[("acme", "team-acme")] == ("EDIT", tenants), "re-enabling backfills"

    def test_lowest_id_rule_wins_and_other_is_shadowed(self, client, store, scim):
        first = create_rule(client, name="first", pattern=r"^team-(?P<ws>[a-z]+)$", permission="READ")["rule"]["id"]
        second = create_rule(client, name="second", pattern=r"^(?:team|squad)-(?P<ws>[a-z]+)$", permission="EDIT")["rule"]["id"]

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-acme"))
        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("squad-beta"))

        assert grants(store) == {("acme", "team-acme"): ("READ", first), ("beta", "squad-beta"): ("EDIT", second)}
        lines = {c["group"]: c for c in client.get(f"{RULES}/{second}/preview").json()["changes"]}
        assert lines["team-acme"]["action"] == "shadowed" and lines["team-acme"]["reason"].startswith(f"rule {first} ")
        assert lines["squad-beta"]["action"] == "keep"

        # Deleting the winner removes its grant, and the rule it shadowed takes the group over.
        body = client.delete(f"{RULES}/{first}").json()
        assert grants(store) == {("acme", "team-acme"): ("EDIT", second), ("beta", "squad-beta"): ("EDIT", second)}
        assert [(c["action"], c["group"], c["rule_id"]) for c in body["changes"]] == [("remove", "team-acme", first), ("grant", "team-acme", second)]

    def test_a_lower_id_rule_enabled_later_takes_over_and_hands_back(self, client, store):
        """Rule 1 was in report mode when rule 2 granted; enforcing rule 1 must win (decision 4),
        and disabling it again must not leave the group with nothing."""
        store.populate_groups(["team-acme"])
        first = create_rule(client, name="first", permission="READ", mode="report")["rule"]["id"]
        second = create_rule(client, name="second", permission="EDIT")["rule"]["id"]
        assert grants(store) == {("acme", "team-acme"): ("EDIT", second)}

        body = client.patch(f"{RULES}/{first}", json={"mode": "enforce"}).json()
        assert grants(store) == {("acme", "team-acme"): ("READ", first)}
        assert ("remove", second) in [(c["action"], c["rule_id"]) for c in body["changes"]]

        client.patch(f"{RULES}/{first}", json={"enabled": False})
        assert grants(store) == {("acme", "team-acme"): ("EDIT", second)}


class TestHardening:
    """Regressions from the security review of #418."""

    def test_unprefixed_group_from_a_non_default_provider_is_never_matched(self, client, store):
        """However a partner provider's group came to exist, a name it chose outside its own
        ``<id>:`` namespace is not something a rule may trust."""
        store.populate_groups(["team-acme"], written_by="oidc:partner")
        store.populate_groups(["team-beta"], written_by="scim")
        store.populate_groups(["partner:team-gamma"], written_by="oidc:partner")
        tenants = create_rule(client)
        partner = create_rule(client, name="partner", pattern=r"^partner:team-(?P<ws>[a-z]+)$", permission="READ")

        assert grants(store) == {("beta", "team-beta"): ("EDIT", tenants["rule"]["id"]), ("gamma", "partner:team-gamma"): ("READ", partner["rule"]["id"])}
        assert "team-acme" not in {c["group"] for c in tenants["changes"]}

        # Nor on arrival.
        store.populate_groups(["team-delta"], written_by="saml:partner")
        result = workspace_rules.apply_rules_for_groups(["team-delta"], source="saml:partner")
        assert result == []

    def test_the_default_workspace_is_never_granted(self, client, store):
        store.populate_groups(["team-default"])

        body = create_rule(client)

        assert grants(store) == {}
        assert [(c["action"], c["reason"]) for c in body["changes"]] == [("skip", "the default workspace is never granted by a rule")]

    def test_lowering_the_ceiling_removes_existing_grants_at_startup(self, client, store, monkeypatch, audit_events):
        monkeypatch.setattr(config, "WORKSPACE_RULES_MAX_PERMISSION", "MANAGE")
        store.populate_groups(["team-acme", "ops-beta"])
        manage = create_rule(client, name="managers", permission="MANAGE")["rule"]["id"]
        ops = create_rule(client, name="ops", pattern=r"^ops-(?P<ws>.+)$", permission="READ")["rule"]["id"]
        assert grants(store) == {("acme", "team-acme"): ("MANAGE", manage), ("beta", "ops-beta"): ("READ", ops)}

        monkeypatch.setattr(config, "WORKSPACE_RULES_MAX_PERMISSION", "EDIT")
        removed = workspace_rules.enforce_ceiling()

        assert [(c.group, c.action) for c in removed] == [("team-acme", "remove")]
        assert grants(store) == {("beta", "ops-beta"): ("READ", ops)}
        [event] = events(audit_events, "permission.deprovisioned")
        assert event["actor"] == workspace_rules.CEILING_ACTOR and event["detail"]["rule_id"] == manage
        assert store.get_workspace_group_rule(manage).permission == "MANAGE", "the rule itself stays"

    def test_a_stale_plan_does_not_recreate_a_grant_a_disable_removed(self, client, store):
        """The race: a login evaluates an enabled rule, an admin disables it, then the login writes."""
        rule_id = create_rule(client)["rule"]["id"]
        store.populate_groups(["team-acme"])
        stale = store.get_workspace_group_rule(rule_id)
        plan = workspace_rules.evaluate(stale, ["team-acme"], competitors=[stale])

        client.patch(f"{RULES}/{rule_id}", json={"enabled": False})
        changes = store.reconcile_workspace_group_rule(rule_id, plan.desired, scope={"team-acme"}, retain=plan.retain, expected=stale)

        assert changes == []
        assert grants(store) == {}

    def test_a_grant_cannot_point_at_a_deleted_rule(self, client, store):
        rule_id = create_rule(client)["rule"]["id"]
        store.populate_groups(["team-acme"])
        stale = store.get_workspace_group_rule(rule_id)
        plan = workspace_rules.evaluate(stale, ["team-acme"], competitors=[stale])

        client.delete(f"{RULES}/{rule_id}")

        result = store.reconcile_workspace_group_rule(rule_id, plan.desired, scope={"team-acme"}, expected=stale)
        assert result == []
        assert grants(store) == {}

    def test_workspace_cache_is_invalidated_even_if_the_permission_cache_flush_fails(self, client, store, monkeypatch):
        from mlflow_oidc_auth.utils import permissions
        from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

        store.create_user(ALICE, "Alice")
        store.populate_groups(["team-acme"])
        store.set_user_groups(ALICE, ["team-acme"])
        rule_id = create_rule(client, permission="READ")["rule"]["id"]
        assert get_workspace_permission_cached(ALICE, "acme").name == "READ"

        def broken():
            raise RuntimeError("cache backend down")

        monkeypatch.setattr(permissions, "flush_permission_cache", broken)
        client.patch(f"{RULES}/{rule_id}", json={"enabled": False})

        assert get_workspace_permission_cached(ALICE, "acme") is None


class TestWorkspaceStoreOutage:
    """An unreachable workspace store must never read as "every workspace is missing"."""

    @pytest.fixture
    def outage(self, monkeypatch):
        from mlflow.server import handlers

        def down(*args, **kwargs):
            raise RuntimeError("workspace database unreachable")

        return lambda: monkeypatch.setattr(handlers, "_get_workspace_store", down)

    def test_a_backfill_during_an_outage_keeps_every_grant(self, client, store, outage, audit_events):
        store.populate_groups(["team-acme", "team-beta"])
        rule_id = create_rule(client)["rule"]["id"]
        before = grants(store)
        assert len(before) == 2
        outage()

        response = client.patch(f"{RULES}/{rule_id}", json={"permission": "READ"})

        assert response.status_code == 200
        assert "workspace store is unavailable" in response.json()["error"]
        assert grants(store) == before, "an outage removed grants"
        assert events(audit_events, "permission.deprovisioned") == []
        assert events(audit_events, "workspace_rule.failed")[0]["detail"]["operation"] == "backfill"

    def test_a_workspace_store_error_is_not_a_missing_workspace(self, client, store, mlflow_workspaces, monkeypatch):
        store.populate_groups(["team-acme"])
        rule_id = create_rule(client)["rule"]["id"]

        def broken(name):
            raise MlflowException("database is locked", INTERNAL_ERROR)

        monkeypatch.setattr(mlflow_workspaces, "get_workspace", broken)
        client.patch(f"{RULES}/{rule_id}", json={"permission": "READ"})

        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule_id)}

    def test_preview_during_an_outage_is_503(self, client, store, outage):
        rule_id = create_rule(client, mode="report")["rule"]["id"]
        store.populate_groups(["team-acme"])
        outage()

        result = client.get(f"{RULES}/{rule_id}/preview")
        assert result.status_code == 503

    def test_arrival_during_an_outage_writes_nothing_and_does_not_fail(self, client, store, scim, outage, audit_events):
        create_rule(client)
        outage()

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-acme"))

        assert response.status_code == 201
        assert grants(store) == {}
        assert events(audit_events, "workspace_rule.failed")


class TestRetryAndTakeoverReporting:
    def test_saving_again_retries_a_failed_backfill(self, client, store, mlflow_workspaces, monkeypatch):
        from mlflow.server import handlers

        store.populate_groups(["team-acme"])
        monkeypatch.setattr(handlers, "_get_workspace_store", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
        body = create_rule(client)
        assert body["error"] and grants(store) == {}

        monkeypatch.setattr(handlers, "_get_workspace_store", lambda *a, **k: mlflow_workspaces)
        result = client.patch(f"{RULES}/{body['rule']['id']}", json={"permission": "EDIT"})

        assert result.json()["error"] is None
        assert grants(store) == {("acme", "team-acme"): ("EDIT", body["rule"]["id"])}

    def test_a_takeover_keeps_the_winners_other_removals_audited(self, client, store, audit_events):
        """Rule 1 moves from acme to beta for the same group, where rule 2 holds the grant: its
        removal on acme must still be reported and audited alongside the takeover on beta."""
        store.populate_groups(["team-acme-beta"])
        first = create_rule(client, name="first", pattern=r"^team-(?P<ws>[a-z]+)-[a-z]+$", permission="READ")["rule"]["id"]
        second = create_rule(client, name="second", pattern=r"^team-[a-z]+-(?P<ws>[a-z]+)$", permission="EDIT")["rule"]["id"]
        assert grants(store) == {("acme", "team-acme-beta"): ("READ", first), ("beta", "team-acme-beta"): ("EDIT", second)}
        audit_events.clear()

        result = client.patch(f"{RULES}/{first}", json={"pattern": r"^team-[a-z]+-(?P<ws>[a-z]+)$"})

        assert grants(store) == {("beta", "team-acme-beta"): ("READ", first)}
        lines = {(c["action"], c["workspace"], c["rule_id"]) for c in result.json()["changes"]}
        assert {("remove", "acme", first), ("grant", "beta", first), ("remove", "beta", second)} <= lines
        deprovisioned = {(e["detail"]["workspace"], e["detail"]["rule_id"]) for e in events(audit_events, "permission.deprovisioned")}
        assert deprovisioned == {("acme", first), ("beta", second)}

    def test_a_preview_shows_a_takeover_as_a_grant(self, client, store):
        store.populate_groups(["team-acme"])
        first = create_rule(client, name="first", permission="READ", mode="report")["rule"]["id"]
        second = create_rule(client, name="second", permission="EDIT")["rule"]["id"]

        [line] = client.get(f"{RULES}/{first}/preview").json()["changes"]

        assert (line["action"], line["reason"]) == ("grant", f"takes over from rule {second}")


class TestRenameOnly:
    def test_a_rename_touches_no_grant(self, client, store, audit_events):
        store.populate_groups(["team-acme"])
        rule_id = create_rule(client)["rule"]["id"]
        store.delete_workspace_group_permission("acme", "team-acme")
        audit_events.clear()

        body = client.patch(f"{RULES}/{rule_id}", json={"name": "tenants-renamed"}).json()

        assert body["rule"]["name"] == "tenants-renamed" and body["changes"] == []
        assert grants(store) == {}, "a rename re-created a grant the admin removed"
        assert [e["event"] for e in audit_events] == ["workspace_rule.update"]


class TestAuditAndCache:
    def test_every_grant_and_revoke_is_audited(self, client, store, audit_events):
        store.populate_groups(["team-acme", "team-beta"])

        rule_id = create_rule(client, permission="READ")["rule"]["id"]
        client.patch(f"{RULES}/{rule_id}", json={"permission": "EDIT"})
        client.delete(f"{RULES}/{rule_id}")

        lifecycle = [e["event"] for e in audit_events if e["event"].startswith("workspace_rule.")]
        assert lifecycle == ["workspace_rule.create", "workspace_rule.update", "workspace_rule.delete"]
        provisioned = [(e["detail"]["group"], e["detail"]["permission"], e["detail"].get("previous")) for e in events(audit_events, "permission.provisioned")]
        assert provisioned == [("team-acme", "READ", None), ("team-beta", "READ", None), ("team-acme", "EDIT", "READ"), ("team-beta", "EDIT", "READ")]
        deprovisioned = [(e["detail"]["group"], e["detail"]["workspace"], e["detail"]["rule_id"]) for e in events(audit_events, "permission.deprovisioned")]
        assert deprovisioned == [("team-acme", "acme", rule_id), ("team-beta", "beta", rule_id)]
        assert all(e["actor"] == ADMIN for e in audit_events if e["event"].startswith(("permission.", "workspace_rule.")))

    def test_arrival_is_audited_as_its_source(self, client, store, scim, audit_events):
        create_rule(client)

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-acme"))

        [event] = events(audit_events, "permission.provisioned")
        assert event["actor"] == "scim"

    def test_members_cache_invalidated_on_grant(self, client, store):
        from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

        store.create_user(ALICE, "Alice")
        store.populate_groups(["team-acme"])
        store.set_user_groups(ALICE, ["team-acme"])
        rule_id = create_rule(client, permission="READ")["rule"]["id"]
        assert get_workspace_permission_cached(ALICE, "acme").name == "READ", "precondition: cache warm"

        client.patch(f"{RULES}/{rule_id}", json={"permission": "EDIT"})
        assert get_workspace_permission_cached(ALICE, "acme").name == "EDIT", "upgrade not visible"

        client.patch(f"{RULES}/{rule_id}", json={"enabled": False})
        assert get_workspace_permission_cached(ALICE, "acme") is None, "revoked rule grant still served from cache (fail-open)"


class TestEvaluate:
    """The pure part: matching is fullmatch on the whole local name."""

    def _rule(self, rule_id=1, pattern=TENANT_PATTERN, permission="EDIT"):
        from datetime import datetime

        from mlflow_oidc_auth.entities.workspace_rule import WorkspaceGroupRule

        now = datetime(2026, 9, 30)
        return WorkspaceGroupRule(rule_id, f"r{rule_id}", pattern, permission, "enforce", True, None, now, now)

    def test_partial_matches_do_not_count(self, store):
        plan = workspace_rules.evaluate(
            self._rule(pattern=r"team-(?P<ws>[a-z]+)"), ["xteam-acme", "team-acme-extra", "team-acme"], competitors=[], workspace_exists=lambda _: True
        )
        assert plan.desired == {("acme", "team-acme"): "EDIT"}

    def test_empty_workspace_capture_matches_nothing(self, store):
        plan = workspace_rules.evaluate(self._rule(pattern=r"^team-(?P<ws>[a-z]*)$"), ["team-"], competitors=[], workspace_exists=lambda _: True)
        assert plan.desired == {} and plan.items == []


class TestAutoCreate:
    """``WORKSPACE_RULES_AUTO_CREATE``: off by default, only on an arrival, only for a pair the rule would grant."""

    @pytest.fixture
    def auto_create(self, monkeypatch):
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE", True)

    def test_it_is_off_unless_asked_for(self):
        from unittest.mock import patch

        from mlflow_oidc_auth.config import AppConfig

        with patch.dict("os.environ", {}, clear=False) as env:
            env.pop("WORKSPACE_RULES_AUTO_CREATE", None)
            assert AppConfig().WORKSPACE_RULES_AUTO_CREATE is False
        with patch.dict("os.environ", {"WORKSPACE_RULES_AUTO_CREATE": "true"}):
            assert AppConfig().WORKSPACE_RULES_AUTO_CREATE is True

    def test_off_a_missing_workspace_is_only_skipped(self, client, store, scim, mlflow_workspaces, audit_events, monkeypatch):
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE", False)
        create_rule(client)

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert response.status_code == 201
        assert grants(store) == {} and mlflow_workspaces.create_calls == []
        assert [e["detail"]["reason"] for e in events(audit_events, "workspace_rule.skipped")] == ["workspace does not exist"]

    def test_a_scim_group_creates_its_workspace_and_is_granted_on_it(self, client, store, scim, mlflow_workspaces, audit_events, auto_create):
        rule = create_rule(client)["rule"]
        audit_events.clear()

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert response.status_code == 201, response.text
        assert mlflow_workspaces.create_calls == ["newco"] and "newco" in mlflow_workspaces.names
        assert grants(store) == {("newco", "team-newco"): ("EDIT", rule["id"])}
        [created] = events(audit_events, "workspace.provisioned")
        assert (created["actor"], created["resource_type"], created["resource_id"]) == ("scim", "workspace", "newco")

    def test_a_login_creates_it_and_the_member_gets_the_permission(self, client, store, mlflow_workspaces, auto_create):
        create_rule(client)

        username, errors = login(ALICE, ["mlflow-users", "team-newco"])

        assert (username, errors) == (ALICE, [])
        assert mlflow_workspaces.create_calls == ["newco"]
        assert store.get_user_groups_workspace_permission("newco", ALICE).permission == "EDIT"

    def test_the_admin_create_group_endpoint_creates_it(self, client, store, mlflow_workspaces, auto_create):
        create_rule(client)

        response = client.post(GROUPS, json={"group_name": "team-newco"})

        assert response.status_code == 201, response.text
        assert mlflow_workspaces.create_calls == ["newco"]
        assert ("newco", "team-newco") in grants(store)

    def test_an_existing_workspace_is_left_alone(self, client, store, scim, mlflow_workspaces, audit_events, auto_create):
        create_rule(client)

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-acme"))

        assert mlflow_workspaces.create_calls == []
        assert events(audit_events, "workspace.provisioned") == []
        assert ("acme", "team-acme") in grants(store)

    def test_two_groups_for_one_new_workspace_create_it_once(self, client, store, mlflow_workspaces, audit_events, auto_create):
        create_rule(client, pattern=r"^(?:team|guest)-(?P<ws>[a-z0-9-]+)$")
        audit_events.clear()

        login(ALICE, ["mlflow-users", "team-newco", "guest-newco"])

        assert mlflow_workspaces.create_calls == ["newco"]
        assert set(grants(store)) == {("newco", "team-newco"), ("newco", "guest-newco")}
        assert len(events(audit_events, "workspace.provisioned")) == 1

    def test_a_shadowed_rule_creates_nothing_and_the_winner_creates_it_once(self, client, store, scim, mlflow_workspaces, audit_events, auto_create):
        first = create_rule(client, name="first", permission="READ")["rule"]["id"]
        create_rule(client, name="second", permission="EDIT")
        audit_events.clear()

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert mlflow_workspaces.create_calls == ["newco"]
        assert grants(store) == {("newco", "team-newco"): ("READ", first)}
        assert len(events(audit_events, "workspace.provisioned")) == 1

    def test_a_rule_above_the_ceiling_creates_nothing(self, client, store, scim, mlflow_workspaces, auto_create, monkeypatch):
        create_rule(client, permission="EDIT")
        monkeypatch.setattr(config, "WORKSPACE_RULES_MAX_PERMISSION", "READ")

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert mlflow_workspaces.create_calls == [] and grants(store) == {}

    def test_a_report_mode_rule_creates_nothing(self, client, store, scim, mlflow_workspaces, auto_create):
        create_rule(client, mode="report")

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert mlflow_workspaces.create_calls == [] and grants(store) == {}

    def test_the_default_workspace_is_never_created(self, client, store, scim, mlflow_workspaces, audit_events, auto_create):
        mlflow_workspaces.names.discard("default")
        create_rule(client)

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-default"))

        assert mlflow_workspaces.create_calls == [] and grants(store) == {}
        assert [e["detail"]["reason"] for e in events(audit_events, "workspace_rule.skipped")] == ["the default workspace is never granted by a rule"]

    @pytest.mark.parametrize("group", ["team-x", "team--bad", "team-api", "team-" + "a" * 64])
    def test_a_name_mlflow_refuses_is_a_skip_and_never_a_grant(self, client, store, scim, mlflow_workspaces, audit_events, auto_create, group):
        """Too short, a leading hyphen, a reserved name, too long: MLflow's validator decides."""
        create_rule(client)

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal(group))

        assert response.status_code == 201, "a refused name must not fail the directory's request"
        assert grants(store) == {}
        assert events(audit_events, "workspace.provisioned") == []
        [skipped] = events(audit_events, "workspace_rule.skipped")
        assert skipped["detail"]["reason"] == workspace_rules.REASON_NAME_REFUSED
        assert not (mlflow_workspaces.names - WORKSPACES), "a workspace appeared under a refused name"

    @pytest.mark.parametrize("name", ["default\n", "acme\n", "api\n", "newco\n", " newco", "new co", "NEWCO", "new_co", "new.co", "néwco", "newco\x00"])
    def test_a_name_with_anything_but_lowercase_letters_digits_and_hyphens_never_reaches_mlflow(self, mlflow_workspaces, name):
        provisioner = workspace_rules._WorkspaceProvisioner("scim", 10)

        assert provisioner(name) is False
        assert mlflow_workspaces.create_calls == []
        assert provisioner.missing_reason(name) == workspace_rules.REASON_NAME_REFUSED
        if not name.isprintable() or any(c.isspace() for c in name):
            assert mlflow_workspaces.get_calls == [], "a control character or whitespace is never even looked up"

    def test_mlflows_validator_does_accept_a_trailing_newline(self):
        """Why the check above exists. If MLflow fixes its validator this fails: delete it."""
        WorkspaceNameValidator.validate("acme\n")

    def test_a_group_whose_workspace_capture_holds_a_newline_creates_and_grants_nothing(self, client, store, mlflow_workspaces, audit_events, auto_create):
        """A ``ws`` capture that can match a newline, on a path that does not sanitise group names (a login)."""
        create_rule(client, pattern=r"^team-(?P<ws>[^:/]+)$")

        login(ALICE, ["mlflow-users", "team-default\n", "team-acme\n", "team-newco\n"])

        assert mlflow_workspaces.create_calls == []
        assert mlflow_workspaces.names == WORKSPACES, "a look-alike workspace was created"
        assert grants(store) == {}
        assert events(audit_events, "workspace.provisioned") == []

    def test_losing_a_creation_race_counts_as_the_workspace_existing(self, client, store, scim, mlflow_workspaces, audit_events, auto_create):
        mlflow_workspaces.create_error = MlflowException("Workspace 'newco' already exists", RESOURCE_ALREADY_EXISTS)
        rule = create_rule(client)["rule"]

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert grants(store) == {("newco", "team-newco"): ("EDIT", rule["id"])}
        assert events(audit_events, "workspace.provisioned") == [], "it was not this request that created it"

    def test_a_store_failure_while_creating_writes_nothing_and_does_not_fail_the_request(
        self, client, store, scim, mlflow_workspaces, audit_events, auto_create
    ):
        mlflow_workspaces.create_error = RuntimeError("database is locked")
        create_rule(client)

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert response.status_code == 201
        assert grants(store) == {}
        assert events(audit_events, "workspace.provisioned") == []
        assert events(audit_events, "workspace_rule.failed")

    def test_a_store_failure_partway_through_a_batch_keeps_what_was_created_and_grants_nothing(
        self, client, store, mlflow_workspaces, audit_events, auto_create, monkeypatch
    ):
        """A rule creates its workspaces before it writes any grant: the first stays, ungranted, until the rule is saved again."""
        create = mlflow_workspaces.create_workspace

        def fail_on_the_second(workspace):
            if len(mlflow_workspaces.create_calls) == 1:
                mlflow_workspaces.create_calls.append(workspace.name)
                raise RuntimeError("database is locked")
            return create(workspace)

        monkeypatch.setattr(mlflow_workspaces, "create_workspace", fail_on_the_second)
        rule_id = create_rule(client)["rule"]["id"]
        audit_events.clear()

        _, errors = login(ALICE, ["mlflow-users", "team-aaa", "team-bbb", "team-ccc"])

        assert errors == [], "the login itself must not fail"
        assert mlflow_workspaces.create_calls == ["aaa", "bbb"], "the third was never tried"
        assert mlflow_workspaces.names >= {"aaa"} and not mlflow_workspaces.names & {"bbb", "ccc"}
        assert grants(store) == {}
        assert [e["resource_id"] for e in events(audit_events, "workspace.provisioned")] == ["aaa"]
        assert events(audit_events, "workspace_rule.failed")

        client.patch(f"{RULES}/{rule_id}", json={"enabled": True})

        assert grants(store) == {("aaa", "team-aaa"): ("EDIT", rule_id)}
        assert mlflow_workspaces.create_calls == ["aaa", "bbb"], "saving a rule again creates nothing"

    def test_a_provider_that_cannot_create_workspaces_is_a_skip(self, client, store, scim, mlflow_workspaces, audit_events, auto_create):
        mlflow_workspaces.create_error = NotImplementedError()
        create_rule(client)

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert response.status_code == 201
        assert grants(store) == {}
        [skipped] = events(audit_events, "workspace_rule.skipped")
        assert skipped["detail"]["reason"] == workspace_rules.REASON_MISSING_WORKSPACE
        assert events(audit_events, "workspace_rule.failed") == []

    def test_nothing_is_created_with_workspaces_disabled(self, client, store, mlflow_workspaces, auto_create, monkeypatch):
        create_rule(client)
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)

        login(ALICE, ["mlflow-users", "team-newco"])

        assert mlflow_workspaces.create_calls == [] and grants(store) == {}

    def test_saving_a_rule_later_does_not_create_workspaces_for_groups_that_already_exist(self, client, store, mlflow_workspaces, auto_create):
        """A backfill and a preview are not an arrival."""
        store.populate_groups(["team-newco", "team-other"])
        rule_id = create_rule(client, mode="report")["rule"]["id"]

        preview = client.get(f"{RULES}/{rule_id}/preview").json()
        enforced = client.patch(f"{RULES}/{rule_id}", json={"mode": "enforce"}).json()

        assert mlflow_workspaces.create_calls == []
        assert grants(store) == {}
        assert {c["reason"] for c in preview["changes"] + enforced["changes"]} == {"workspace does not exist"}

    def test_disabling_a_rule_does_not_create_the_workspaces_of_the_rules_it_hands_over_to(self, client, store, mlflow_workspaces, auto_create):
        """Disabling rule 1 re-applies rule 2 to the group; that is no arrival, so ``newco`` stays uncreated."""
        store.populate_groups(["team-acme-newco"])
        first = create_rule(client, name="first", pattern=r"^team-(?P<ws>acme)-[a-z]+$")["rule"]["id"]
        create_rule(client, name="second", pattern=r"^team-[a-z]+-(?P<ws>[a-z]+)$", permission="READ")
        assert set(grants(store)) == {("acme", "team-acme-newco")}

        client.patch(f"{RULES}/{first}", json={"enabled": False})

        assert mlflow_workspaces.create_calls == []
        assert grants(store) == {}

    def test_a_name_no_workspace_can_have_does_not_fail_the_rule_for_the_other_groups(self, client, store, mlflow_workspaces, audit_events, auto_create):
        """A NUL in a capture is a driver error on PostgreSQL, not "not found": it must never reach the store."""
        rule_id = create_rule(client, pattern=r"^team-(?P<ws>[^:/]+)$")["rule"]["id"]
        audit_events.clear()

        login(ALICE, ["mlflow-users", "team-acme", "team-x\x00y"])

        assert "x\x00y" not in mlflow_workspaces.get_calls
        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule_id)}
        assert events(audit_events, "workspace_rule.failed") == []

    def test_without_auto_create_a_name_no_workspace_can_have_is_a_skip_too(self, client, store, mlflow_workspaces, audit_events, monkeypatch):
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE", False)
        rule_id = create_rule(client, pattern=r"^team-(?P<ws>[^:/]+)$")["rule"]["id"]

        login(ALICE, ["mlflow-users", "team-acme", "team-x\x00y"])

        assert "x\x00y" not in mlflow_workspaces.get_calls
        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule_id)}
        assert events(audit_events, "workspace_rule.failed") == []

    def test_a_refusal_by_mlflow_is_logged_with_its_code(self, client, store, scim, mlflow_workspaces, audit_events, auto_create, caplog):
        mlflow_workspaces.create_error = MlflowException("artifact root is not allowed", INVALID_PARAMETER_VALUE)
        create_rule(client)

        with caplog.at_level(logging.WARNING):
            client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert grants(store) == {}
        [skipped] = events(audit_events, "workspace_rule.skipped")
        assert skipped["detail"]["reason"] == workspace_rules.REASON_NAME_REFUSED
        assert any("INVALID_PARAMETER_VALUE" in r.getMessage() for r in caplog.records)
        assert not any("artifact root" in r.getMessage() for r in caplog.records), "MLflow's message may echo configuration"

    def test_one_arrival_creates_at_most_the_limit(self, client, store, mlflow_workspaces, audit_events, auto_create, monkeypatch, caplog):
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE_LIMIT", 2)
        rule_id = create_rule(client)["rule"]["id"]
        audit_events.clear()

        with caplog.at_level(logging.WARNING):
            _, errors = login(ALICE, ["mlflow-users", "team-aaa", "team-bbb", "team-ccc", "team-acme"])

        assert errors == []
        assert mlflow_workspaces.create_calls == ["aaa", "bbb"]
        assert grants(store) == {(ws, f"team-{ws}"): ("EDIT", rule_id) for ws in ("aaa", "bbb", "acme")}, "an existing workspace is not counted"
        [skipped] = events(audit_events, "workspace_rule.skipped")
        assert (skipped["detail"]["group"], skipped["detail"]["reason"]) == ("team-ccc", workspace_rules.REASON_CREATION_LIMIT)
        assert any("WORKSPACE_RULES_AUTO_CREATE_LIMIT" in r.getMessage() for r in caplog.records)

    def test_the_limit_is_per_arrival(self, client, store, scim, mlflow_workspaces, auto_create, monkeypatch):
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE_LIMIT", 1)
        create_rule(client)

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-aaa"))
        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-bbb"))

        assert mlflow_workspaces.create_calls == ["aaa", "bbb"]

    def test_a_limit_of_zero_creates_nothing(self, client, store, scim, mlflow_workspaces, auto_create, monkeypatch):
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE_LIMIT", 0)
        create_rule(client)

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert mlflow_workspaces.create_calls == [] and grants(store) == {}

    @pytest.mark.parametrize(("raw", "expected"), [(None, 10), ("3", 3), ("0", 0), ("-4", 10), ("lots", 10)])
    def test_the_limit_setting(self, raw, expected):
        from unittest.mock import patch

        from mlflow_oidc_auth.config import AppConfig

        with patch.dict("os.environ", {} if raw is None else {"WORKSPACE_RULES_AUTO_CREATE_LIMIT": raw}) as env:
            if raw is None:
                env.pop("WORKSPACE_RULES_AUTO_CREATE_LIMIT", None)
            assert AppConfig().WORKSPACE_RULES_AUTO_CREATE_LIMIT == expected

    def test_a_caller_that_does_not_ask_creates_nothing(self, store, mlflow_workspaces, auto_create, client):
        """``create_workspaces`` is off by default: only the four arrival points turn it on."""
        create_rule(client)
        store.populate_groups(["team-newco"])

        workspace_rules.apply_rules_for_groups(["team-newco"], source="someone")

        assert mlflow_workspaces.create_calls == [] and grants(store) == {}

    def test_the_take_over_check_never_creates(self, mlflow_workspaces):
        """What ``_take_over_held`` gets: the provisioner's answers so far, and a plain lookup for the rest."""
        provisioner = workspace_rules._WorkspaceProvisioner("scim", 10)
        assert provisioner("newco") is True
        check = provisioner.existing_only()

        assert check("newco") is True, "it sees what this arrival created"
        assert check("acme") is True
        assert check("other") is False
        assert check("bad\n") is False
        assert mlflow_workspaces.create_calls == ["newco"]
        assert "bad\n" not in mlflow_workspaces.get_calls
        assert provisioner("other") is True, "a miss in the non-creating view must not stop a later creation"
        assert mlflow_workspaces.create_calls == ["newco", "other"]

    def test_a_take_over_during_an_arrival_creates_nothing(self, client, store, mlflow_workspaces, auto_create, monkeypatch):
        seen = []
        real = workspace_rules._take_over_held

        def spy(rule, changes, competitors, exists, actor):
            seen.append(exists)
            return real(rule, changes, competitors, exists, actor)

        monkeypatch.setattr(workspace_rules, "_take_over_held", spy)
        create_rule(client)
        store.populate_groups(["team-newco"])
        seen.clear()  # saving the rule backfilled it

        workspace_rules.apply_rules_for_groups(["team-newco"], source="scim", create_workspaces=True)

        assert mlflow_workspaces.create_calls == ["newco"]
        assert seen and all(isinstance(e, workspace_rules._ExistingOnly) for e in seen)

    def test_a_backfill_never_grants_on_a_look_alike_workspace(self, client, store, mlflow_workspaces, monkeypatch):
        """``acme\\n`` may exist (MLflow's validator lets it through): a rule still never grants on it."""
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE", False)
        mlflow_workspaces.names.add("acme\n")
        store.populate_groups(["team-acme\n", "team-acme"])

        rule_id = create_rule(client, pattern=r"^team-(?P<ws>[^:/]+)$")["rule"]["id"]

        assert grants(store) == {("acme", "team-acme"): ("EDIT", rule_id)}
        assert "acme\n" not in mlflow_workspaces.get_calls

    def test_a_backfill_grants_on_a_name_only_a_custom_provider_allows(self, client, store, mlflow_workspaces, monkeypatch):
        """The strict name check is for creating; a workspace provider may hold names MLflow's own stores refuse."""
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE", False)
        mlflow_workspaces.names.add("Data_Science")
        store.populate_groups(["team-Data_Science"])

        rule_id = create_rule(client, pattern=r"^team-(?P<ws>[^:/]+)$")["rule"]["id"]

        assert grants(store) == {("Data_Science", "team-Data_Science"): ("EDIT", rule_id)}

    def test_a_custom_provider_name_is_granted_but_never_created(self, client, store, mlflow_workspaces, auto_create):
        create_rule(client, pattern=r"^team-(?P<ws>[^:/]+)$")
        mlflow_workspaces.names.add("Data_Science")

        login(ALICE, ["mlflow-users", "team-Data_Science", "team-New_Co"])

        assert set(grants(store)) == {("Data_Science", "team-Data_Science")}
        assert mlflow_workspaces.create_calls == []

    def test_a_rejected_creation_costs_only_that_name(self, client, store, mlflow_workspaces, audit_events, auto_create, monkeypatch):
        create = mlflow_workspaces.create_workspace

        def refuse_bbb(workspace):
            if workspace.name == "bbb":
                mlflow_workspaces.create_calls.append(workspace.name)
                raise MlflowException("permission denied", PERMISSION_DENIED)
            return create(workspace)

        monkeypatch.setattr(mlflow_workspaces, "create_workspace", refuse_bbb)
        rule_id = create_rule(client)["rule"]["id"]
        audit_events.clear()

        _, errors = login(ALICE, ["mlflow-users", "team-aaa", "team-bbb", "team-acme"])

        assert errors == []
        assert grants(store) == {("aaa", "team-aaa"): ("EDIT", rule_id), ("acme", "team-acme"): ("EDIT", rule_id)}
        [skipped] = events(audit_events, "workspace_rule.skipped")
        assert (skipped["detail"]["group"], skipped["detail"]["reason"]) == ("team-bbb", workspace_rules.REASON_CREATE_FAILED)
        assert events(audit_events, "workspace_rule.failed") == []

    def test_no_artifact_root_creates_nothing(self, client, store, scim, mlflow_workspaces, audit_events, auto_create, monkeypatch):
        """MLflow's create handler refuses a workspace when no artifact root is available; so does this."""
        from mlflow.server import handlers

        def no_root(root):
            raise MlflowException.invalid_parameter_value("Cannot create or update workspace without an artifact root.")

        monkeypatch.setattr(handlers, "_ensure_artifact_root_available", no_root)
        create_rule(client)

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert response.status_code == 201
        assert mlflow_workspaces.create_calls == [] and grants(store) == {}
        [skipped] = events(audit_events, "workspace_rule.skipped")
        assert skipped["detail"]["reason"] == workspace_rules.REASON_NO_ARTIFACT_ROOT

    @pytest.mark.parametrize("code", [INTERNAL_ERROR, TEMPORARILY_UNAVAILABLE])
    def test_a_store_failing_on_create_fails_the_rule_loudly(self, client, store, scim, mlflow_workspaces, audit_events, auto_create, code):
        """A transient store error is an outage, not a refusal of this name: reported as a failed rule, as a failed read is."""
        mlflow_workspaces.create_error = MlflowException("database is locked", code)
        create_rule(client)

        response = client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert response.status_code == 201
        assert grants(store) == {}
        assert events(audit_events, "workspace_rule.failed")
        assert events(audit_events, "workspace_rule.skipped") == []

    def test_failed_creations_count_against_the_limit(self, client, store, mlflow_workspaces, auto_create, monkeypatch):
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE_LIMIT", 2)
        mlflow_workspaces.create_error = MlflowException("permission denied", PERMISSION_DENIED)
        create_rule(client)

        login(ALICE, ["mlflow-users", "team-aaa", "team-bbb", "team-ccc", "team-ddd"])

        assert mlflow_workspaces.create_calls == ["aaa", "bbb"]

    def test_an_audit_sink_that_fails_after_the_creation_does_not_lose_the_grant(self, client, store, scim, mlflow_workspaces, auto_create, monkeypatch):
        rule_id = create_rule(client)["rule"]["id"]
        real = audit.emit_audit_event

        def failing(event, *args, **kwargs):
            if event == "workspace.provisioned":
                raise RuntimeError("audit sink down")
            return real(event, *args, **kwargs)

        monkeypatch.setattr(audit, "emit_audit_event", failing)

        client.post(SCIM_GROUPS, headers=scim, json=group_body_minimal("team-newco"))

        assert grants(store) == {("newco", "team-newco"): ("EDIT", rule_id)}

    def test_auto_create_without_workspaces_warns_that_it_does_nothing(self, caplog):
        from unittest.mock import patch

        from mlflow_oidc_auth.config import AppConfig

        with patch.dict("os.environ", {"WORKSPACE_RULES_AUTO_CREATE": "true", "MLFLOW_ENABLE_WORKSPACES": "false"}), caplog.at_level(logging.WARNING):
            AppConfig()

        assert any("WORKSPACE_RULES_AUTO_CREATE has no effect" in r.getMessage() for r in caplog.records)


def user_grant(store, workspace, username=ALICE):
    """The user's own (user-level) permission on ``workspace``, or None."""
    return next((p.permission for p in store.list_workspace_permissions(workspace) if p.username == username), None)


def effective(workspace, username=ALICE):
    """What a request by ``username`` resolves to on ``workspace``, or None."""
    from mlflow_oidc_auth.utils.workspace_cache import get_workspace_permission_cached

    permission = get_workspace_permission_cached(username, workspace)
    return permission and permission.name


class TestLoginDefaultPermission:
    """#543: ``OIDC_WORKSPACE_DEFAULT_PERMISSION`` is for a user who has nothing else on the workspace."""

    @pytest.fixture(autouse=True)
    def _claims(self, monkeypatch):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_CLAIM_NAME", "workspace")
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DETECTION_PLUGIN", None)
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", "READ")
        monkeypatch.setattr(config, "OIDC_WORKSPACE_AUTO_CREATE_LIMIT", 10)
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE", False)

    @pytest.mark.parametrize("default", ["NO_PERMISSIONS", "READ", "MANAGE"])
    @pytest.mark.parametrize("auto_create", [False, True])
    def test_the_first_member_of_a_new_tenant_gets_the_rules_permission(self, client, store, mlflow_workspaces, monkeypatch, default, auto_create):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", default)
        monkeypatch.setattr(config, "WORKSPACE_RULES_AUTO_CREATE", auto_create)
        rule_id = create_rule(client)["rule"]["id"]

        assert login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"]) == (ALICE, [])

        assert mlflow_workspaces.create_calls == ["newco"]
        assert grants(store) == {("newco", "team-newco"): ("EDIT", rule_id)}
        assert user_grant(store, "newco") is None
        assert effective("newco") == "EDIT"

    @pytest.mark.parametrize("default, held", [("NO_PERMISSIONS", "MANAGE"), ("READ", "MANAGE"), ("EDIT", "READ"), ("READ", "NO_PERMISSIONS")])
    def test_the_default_does_not_replace_an_administrators_group_grant(self, store, monkeypatch, default, held):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", default)
        store.populate_groups(["team-acme"])
        store.create_workspace_group_permission("acme", "team-acme", held)

        login(ALICE, ["mlflow-users", "team-acme"], workspaces="acme")

        assert user_grant(store, "acme") is None
        assert effective("acme") == held

    @pytest.mark.parametrize("source", ["regex", "group-regex"])
    def test_the_default_does_not_replace_a_pattern_grant(self, store, source):
        login(ALICE, ["mlflow-users"])
        if source == "regex":
            store.create_workspace_regex_permission("^ac", 1, "EDIT", ALICE)
        else:
            store.create_workspace_group_regex_permission("mlflow-users", "^ac", 1, "EDIT")

        login(ALICE, ["mlflow-users"], workspaces="acme")

        assert user_grant(store, "acme") is None
        assert effective("acme") == "EDIT"

    def test_the_default_is_written_when_the_user_has_nothing_else(self, store, monkeypatch):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", "READ")
        store.populate_groups(["team-other"])
        store.create_workspace_group_permission("acme", "team-other", "MANAGE")

        login(ALICE, ["mlflow-users"], workspaces="acme")

        assert user_grant(store, "acme") == "READ"

    def test_a_users_own_grant_is_kept(self, store, monkeypatch):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", "READ")
        login(ALICE, ["mlflow-users"])
        store.create_workspace_permission("acme", ALICE, "MANAGE")

        login(ALICE, ["mlflow-users"], workspaces="acme")

        assert user_grant(store, "acme") == "MANAGE"

    def test_an_unreadable_permission_writes_nothing_and_does_not_fail_the_login(self, store, monkeypatch, caplog):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", "MANAGE")

        def broken(*args):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(store, "get_user_groups_workspace_permission", broken)

        with caplog.at_level(logging.WARNING):
            assert login(ALICE, ["mlflow-users"], workspaces="acme") == (ALICE, [])

        assert user_grant(store, "acme") is None
        assert any("the default permission was not assigned" in r.getMessage() for r in caplog.records)

    def test_a_new_workspace_applies_rules_only_to_the_groups_that_name_it(self, client, store):
        store.populate_groups(["team-acme", "team-newco"])
        rule_id = create_rule(client)["rule"]["id"]
        store.delete_workspace_group_permission("acme", "team-acme")  # an administrator's decision

        login(ALICE, ["mlflow-users", "team-acme", "team-newco"], workspaces=["newco"])

        assert grants(store) == {("newco", "team-newco"): ("EDIT", rule_id)}

    def test_an_existing_workspace_does_not_bring_back_a_removed_rule_grant(self, client, store):
        store.populate_groups(["team-acme"])
        create_rule(client)
        store.delete_workspace_group_permission("acme", "team-acme")

        login(ALICE, ["mlflow-users", "team-acme"], workspaces=["acme"])

        assert grants(store) == {}
        assert user_grant(store, "acme") == "READ"

    @pytest.mark.parametrize("change", [{"mode": "report"}, {"enabled": False}])
    def test_a_rule_that_does_not_enforce_grants_nothing_on_a_new_workspace(self, client, store, change):
        create_rule(client, **change)

        login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"])

        assert grants(store) == {}
        assert user_grant(store, "newco") == "READ"

    def test_a_lower_id_rule_still_wins_on_a_new_workspace(self, client, store):
        first = create_rule(client, name="first", permission="READ")["rule"]["id"]
        create_rule(client, name="second", permission="EDIT")

        login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"])

        assert grants(store) == {("newco", "team-newco"): ("READ", first)}

    def test_a_failing_rule_does_not_fail_the_login(self, client, store, monkeypatch, audit_events):
        create_rule(client)
        store.populate_groups(["team-newco"])

        def broken(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(store, "reconcile_workspace_group_rule", broken)

        assert login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"]) == (ALICE, [])
        assert [e["detail"]["workspace"] for e in events(audit_events, "workspace_rule.failed")] == ["newco"]
        assert user_grant(store, "newco") is None  # so the repaired rule's grant applies
        store.create_workspace_group_permission("newco", "team-newco", "EDIT")
        assert effective("newco") == "EDIT"

    @pytest.mark.parametrize("spelling", ["NO_PERMISSIONS", " no_permissions "])
    def test_no_permissions_is_never_stored_so_a_later_group_grant_applies(self, store, mlflow_workspaces, monkeypatch, caplog, spelling):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", spelling)

        login(ALICE, ["mlflow-users", "team-acme"], workspaces=["acme", "newco"])

        assert mlflow_workspaces.create_calls == ["newco"]
        assert not [r for r in caplog.records if "Could not assign" in r.getMessage()]
        for workspace in ("acme", "newco"):
            assert user_grant(store, workspace) is None
            assert effective(workspace) is None  # denied all the same
            store.create_workspace_group_permission(workspace, "team-acme", "EDIT")
            assert effective(workspace) == "EDIT"

    @pytest.mark.parametrize("default, written", [("EDIT", "EDIT"), ("NO_PERMISSIONS", None)])
    def test_a_workspace_created_by_hand_after_its_group_still_gives_the_default(self, client, store, mlflow_workspaces, monkeypatch, default, written):
        """The rule skipped the group while the workspace was missing and is not retried: the default is
        the member's only access."""
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", default)
        create_rule(client)
        login(ALICE, ["mlflow-users", "team-newco"])
        mlflow_workspaces.names.add("newco")

        login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"])

        assert grants(store) == {}
        assert user_grant(store, "newco") == written

    def test_a_first_assignment_logs_no_warning(self, store, caplog):
        with caplog.at_level(logging.WARNING):
            login(ALICE, ["mlflow-users"], workspaces="acme")

        assert user_grant(store, "acme") == "READ"
        assert not [r for r in caplog.records if "workspace permission" in r.getMessage().lower()]

    def test_a_lost_creation_race_counts_against_the_limit(self, client, store, mlflow_workspaces, monkeypatch):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_AUTO_CREATE_LIMIT", 1)
        mlflow_workspaces.create_error = MlflowException("already exists", RESOURCE_ALREADY_EXISTS)

        login(ALICE, ["mlflow-users"], workspaces=["one", "two"])

        assert mlflow_workspaces.create_calls == ["one"]
        assert user_grant(store, "two") is None

    @pytest.mark.parametrize("broken_call", ["list_workspace_group_rules", "list_rule_eligible_group_names"])
    def test_unreadable_rules_write_nothing(self, client, store, monkeypatch, broken_call):
        monkeypatch.setattr(config, "OIDC_WORKSPACE_DEFAULT_PERMISSION", "MANAGE")
        create_rule(client)
        login(ALICE, ["mlflow-users", "team-newco"])

        def broken(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(store, broken_call, broken)

        assert login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"]) == (ALICE, [])
        assert user_grant(store, "newco") is None

    def test_a_failing_audit_log_does_not_fail_the_login(self, client, store, monkeypatch):
        import mlflow_oidc_auth.workspace_rules as rules_module

        create_rule(client)
        store.populate_groups(["team-newco"])

        def broken(*args, **kwargs):
            raise RuntimeError("down")

        monkeypatch.setattr(store, "reconcile_workspace_group_rule", broken)
        monkeypatch.setattr(rules_module, "emit_audit_event", broken)

        assert login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"]) == (ALICE, [])
        assert user_grant(store, "newco") is None

    def test_a_rule_above_the_ceiling_neither_grants_nor_holds_back_the_default(self, client, store, monkeypatch):
        create_rule(client)
        monkeypatch.setattr(config, "WORKSPACE_RULES_MAX_PERMISSION", "READ")

        login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"])

        assert grants(store) == {}
        assert user_grant(store, "newco") == "READ"

    def test_a_claim_on_the_default_workspace_never_gets_a_rule_grant(self, client, store):
        create_rule(client)

        login(ALICE, ["mlflow-users", "team-default"], workspaces=["default"])

        assert grants(store) == {}
        assert user_grant(store, "default") == "READ"

    def test_a_manual_group_grant_on_a_new_workspace_is_left_alone(self, client, store):
        create_rule(client)
        store.populate_groups(["team-newco"])
        store.create_workspace_group_permission("newco", "team-newco", "READ")

        login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"])

        assert grants(store) == {("newco", "team-newco"): ("READ", None)}

    def test_another_providers_group_does_not_match_the_deployments_rule(self, client, store):
        create_rule(client)

        partner = provider("partner", allowed_email_domains=["example.com"])
        username, errors = login("bob@example.com", ["mlflow-users", "team-newco"], prov=partner, workspaces=["newco"])

        assert (username, errors) == ("bob@example.com", [])
        assert grants(store) == {}

    @pytest.mark.parametrize("actor", ["saml:corp", "oidc:default"])
    def test_saml_and_the_detection_plugin_share_the_behaviour(self, client, store, monkeypatch, actor):
        from mlflow_oidc_auth.routers.auth import _assign_login_workspaces

        rule_id = create_rule(client)["rule"]["id"]
        store.populate_groups(["team-newco"])
        login(ALICE, ["mlflow-users", "team-newco"])
        detected = None
        if actor.startswith("oidc"):
            monkeypatch.setattr(config, "OIDC_WORKSPACE_DETECTION_PLUGIN", "some.plugin")
            detected = ["newco"]

        _assign_login_workspaces({"workspace": ["newco"]}, detected, ALICE, actor=actor)

        assert grants(store) == {("newco", "team-newco"): ("EDIT", rule_id)}
        assert effective("newco") == "EDIT"

    def test_losing_the_creation_race_still_applies_the_rule(self, client, store, mlflow_workspaces, monkeypatch):
        rule_id = create_rule(client)["rule"]["id"]
        store.populate_groups(["team-newco"])
        real = mlflow_workspaces.create_workspace

        def another_login_was_first(workspace):
            mlflow_workspaces.names.add(workspace.name)
            return real(workspace)

        monkeypatch.setattr(mlflow_workspaces, "create_workspace", another_login_was_first)

        login(ALICE, ["mlflow-users", "team-newco"], workspaces=["newco"])

        assert grants(store) == {("newco", "team-newco"): ("EDIT", rule_id)}
        assert effective("newco") == "EDIT"


class TestNoInteractiveLoginIntoAServiceAccount:
    """A service account signs in with its issued tokens, or its provider's tokens — never through
    the browser, whoever's claims name it."""

    def test_a_login_naming_a_service_account_is_refused(self, client, store):
        store.create_user("ci-bot@example.com", "CI bot", is_service_account=True)

        username, errors = login("ci-bot@example.com", ["mlflow-users"])

        assert username is None
        assert errors == ["This account cannot be used to sign in here"]

    def test_an_external_service_account_is_refused_too(self, client, store):
        store.create_user("ci-bot@example.com", "CI bot", is_service_account=True, service_account_source="default")

        username, _ = login("ci-bot@example.com", ["mlflow-users"])

        assert username is None
