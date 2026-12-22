"""Setting the trace limit of an experiment grant through the grant API (#553), with the production middleware and a real store.

For each of the four kinds of grant: the limit takes effect, survives an update that does not name
it, is refused on a ``MANAGE`` grant, and is shown wherever the grant is listed.
"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from mlflow_oidc_auth.permissions import TRACES_VALUES
from mlflow_oidc_auth.tests.routers.test_effective_permission import (  # noqa: F401 - fixtures
    ADMIN,
    ALICE,
    ALICE_PASSWORD,
    EXPERIMENT_ID,
    _patch_router_stores,
    admin,
    alice,
    app,
    ask,
    prompts,
    store,
)

API = "/api/2.0/mlflow/permissions"
E = f"{API}/experiments/{EXPERIMENT_ID}"
PATTERN = {"regex": ".*", "priority": 1}

#: kind -> (create path, extra body fields, whether it is a pattern)
KINDS = {
    "user": (f"{API}/users/{ALICE}/experiments/{EXPERIMENT_ID}", {}, False),
    "group": (f"{API}/groups/team/experiments/{EXPERIMENT_ID}", {}, False),
    "regex": (f"{API}/users/{ALICE}/experiment-patterns", PATTERN, True),
    "group-regex": (f"{API}/groups/team/experiment-patterns", PATTERN, True),
}


@pytest.fixture(autouse=True)
def grant_routes(app: FastAPI, monkeypatch):  # noqa: F811
    """Adds the grant routes to the shared app."""
    from mlflow_oidc_auth.routers import experiment_permissions, group_permissions, user_permissions
    from mlflow_oidc_auth.tests.utils.test_grant_context_parity import EXPERIMENTS

    tracking = SimpleNamespace(
        search_experiments=lambda: [SimpleNamespace(experiment_id=e, name=f"exp-{e}") for e in EXPERIMENTS],
        get_experiment=lambda e: SimpleNamespace(experiment_id=e, name=f"exp-{e}"),
    )
    for module in (group_permissions, user_permissions):
        monkeypatch.setattr(module, "_get_tracking_store", lambda: tracking)
    for router in (user_permissions.user_permissions_router, group_permissions.group_permissions_router, experiment_permissions.experiment_permissions_router):
        app.include_router(router)


@pytest.fixture(params=KINDS)
def grant(request, admin):  # noqa: F811
    """Creates or updates Alice's grant of one kind."""
    path, extra, is_pattern = KINDS[request.param]

    class Grant:
        kind = request.param

        def create(self, permission, **fields):
            return admin.post(path, json={**extra, "permission": permission, **fields})

        def update(self, permission, **fields):
            target = f"{path}/{admin.get(path).json()[0]['id']}" if is_pattern else path
            return admin.patch(target, json={**extra, "permission": permission, **fields})

        def stored(self):
            if is_pattern:
                return admin.get(path).json()[0]["traces_permission"]
            return next(g["traces_permission"] for g in admin.get(f"{E}/{'groups' if self.kind == 'group' else 'users'}").json())

        def effective(self):
            answer = ask(admin, "experiment", EXPERIMENT_ID, username=ALICE)
            assert answer["source"] == self.kind
            return answer["permission"], answer["traces_permission"]

    return Grant()


def test_a_grant_without_a_limit_follows_the_experiment(grant):
    assert grant.create("EDIT").status_code == 201 or grant.kind == "user"
    assert (grant.stored(), grant.effective()) == ("INHERIT", ("EDIT", "EDIT"))


@pytest.mark.parametrize("permission, traces, effective", [("EDIT", "READ", "READ"), ("READ", "READ", "READ"), ("READ", "NO_PERMISSIONS", "NO_PERMISSIONS")])
def test_a_limit_can_be_set_with_the_grant(grant, permission, traces, effective):
    assert grant.create(permission, traces_permission=traces).is_success
    assert (grant.stored(), grant.effective()) == (traces, (permission, effective))


def test_an_update_that_does_not_name_the_limit_keeps_it(grant):
    """An older client changing the level must not reopen the traces."""
    assert grant.create("READ", traces_permission="NO_PERMISSIONS").is_success
    for fields in ({}, {"traces_permission": None}):
        assert grant.update("EDIT", **fields).is_success
        assert (grant.stored(), grant.effective()) == ("NO_PERMISSIONS", ("EDIT", "NO_PERMISSIONS"))


def test_a_limit_can_be_changed_and_lifted(grant):
    assert grant.create("EDIT").is_success
    for traces, effective in (("NO_PERMISSIONS", "NO_PERMISSIONS"), ("READ", "READ"), ("INHERIT", "EDIT")):
        assert grant.update("EDIT", traces_permission=traces).is_success
        assert (grant.stored(), grant.effective()) == (traces, ("EDIT", effective))


def test_a_manage_grant_takes_no_limit(grant):
    refused = grant.create("MANAGE", traces_permission="READ")
    assert refused.status_code == 400 and "MANAGE" in refused.json()["detail"]
    assert grant.create("EDIT", traces_permission="READ").is_success
    assert grant.update("MANAGE", traces_permission="NO_PERMISSIONS").status_code == 400
    assert grant.effective() == ("EDIT", "READ"), "a refused update changes nothing"


def test_a_limit_returns_when_manage_is_taken_away_again(grant):
    assert grant.create("EDIT", traces_permission="NO_PERMISSIONS").is_success
    assert grant.update("MANAGE").is_success
    assert grant.effective() == ("MANAGE", "MANAGE")
    assert grant.update("EDIT").is_success
    assert grant.effective() == ("EDIT", "NO_PERMISSIONS")


@pytest.mark.parametrize("value", ["EDIT", "MANAGE", "inherit", "", 1])
def test_an_unknown_value_is_refused(grant, value):
    assert grant.create("EDIT", traces_permission=value).status_code == 422


@pytest.mark.parametrize("field", ["tracesPermission", "trace_permission", "Traces_Permission"])
def test_a_misspelled_limit_is_refused_rather_than_ignored(grant, field):
    assert grant.create("EDIT", **{field: "NO_PERMISSIONS"}).status_code == 422


@pytest.mark.parametrize("permission, traces", [("READ", "READ"), ("NO_PERMISSIONS", "NO_PERMISSIONS"), ("EDIT", "READ")])
def test_a_users_list_shows_the_stored_limit_beside_the_effective_level(admin, permission, traces):  # noqa: F811
    path = KINDS["user"][0]
    listed = f"{API}/users/{ALICE}/experiments"
    row = lambda: next(r for r in admin.get(listed).json() if r["id"] == EXPERIMENT_ID)  # noqa: E731
    assert row()["traces_limit"] is None
    admin.post(path, json={"permission": permission, "traces_permission": traces})
    assert (row()["traces_permission"], row()["traces_limit"]) == (traces, traces)
    admin.patch(path, json={"permission": "MANAGE"})
    assert (row()["traces_permission"], row()["traces_limit"]) == ("MANAGE", traces)


def test_the_change_is_audited(grant, monkeypatch):
    from mlflow_oidc_auth.routers import _permission_routes

    events = []
    monkeypatch.setattr(_permission_routes, "emit_audit_event", lambda event, **k: events.append((event, k["detail"].get("traces_permission"))))
    assert grant.create("EDIT").is_success
    assert grant.update("EDIT", traces_permission="READ").is_success
    assert events == [("permission.create", None), ("permission.update", "READ")]


def test_the_lists_show_the_limit(admin):  # noqa: F811
    assert admin.post(KINDS["user"][0], json={"permission": "EDIT", "traces_permission": "READ"}).is_success
    assert admin.post(KINDS["group"][0], json={"permission": "EDIT", "traces_permission": "NO_PERMISSIONS"}).is_success
    assert admin.get(KINDS["user"][0]).json()["experiment_permission"]["traces_permission"] == "READ"
    assert admin.get(f"{API}/groups/team/experiments").json()[0]["traces_permission"] == "NO_PERMISSIONS"
    row = next(r for r in admin.get(f"{API}/users/{ALICE}/experiments").json() if r["id"] == EXPERIMENT_ID)
    assert (row["permission"], row["traces_permission"]) == ("EDIT", "READ")


def test_a_limited_user_cannot_lift_the_limit(admin, alice):  # noqa: F811
    path = KINDS["user"][0]
    assert admin.post(path, json={"permission": "EDIT", "traces_permission": "NO_PERMISSIONS"}).is_success
    assert alice.patch(path, json={"permission": "EDIT", "traces_permission": "INHERIT"}).status_code == 403
    assert ask(alice, "experiment", EXPERIMENT_ID)["traces_permission"] == "NO_PERMISSIONS"


def test_the_api_offers_every_value_a_grant_may_hold():
    from typing import get_args

    from mlflow_oidc_auth.models.trace_limit import TracesPermission

    assert get_args(TracesPermission) == TRACES_VALUES


def test_a_record_without_the_field_gives_no_traces():
    from mlflow_oidc_auth.entities import ExperimentGroupRegexPermission, ExperimentPermission, ExperimentRegexPermission

    exact = ExperimentPermission("7", "EDIT", user_id=1, traces_permission="READ")
    patterns = [
        ExperimentRegexPermission(1, ".*", 1, user_id=1, permission="EDIT", traces_permission="READ"),
        ExperimentGroupRegexPermission(1, ".*", 1, group_id=1, permission="EDIT", traces_permission="READ"),
    ]
    for entity in (exact, *patterns):
        data = entity.to_json()
        assert type(entity).from_json(data).trace_level == "READ"
        del data["traces_permission"]
        assert type(entity).from_json(data).trace_level == "NO_PERMISSIONS"
