"""``mlflow-oidc-auth trash ...``: the in-process cleanup and permission sweep, against a real SQLite tracking store."""

import contextlib
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import mlflow
import pytest
from click.testing import CliRunner
from mlflow.server.constants import ARTIFACT_ROOT_ENV_VAR, ARTIFACTS_DESTINATION_ENV_VAR, BACKEND_STORE_URI_ENV_VAR
from mlflow.store.tracking.dbmodels.models import SqlExperiment, SqlRun
from mlflow.store.tracking.sqlalchemy_store import SqlAlchemyStore as MlflowSqlAlchemyStore

from mlflow_oidc_auth import admin_cli, orphans
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

ENV_NAMES = [
    "MLFLOW_BACKEND_STORE_URI",
    "MLFLOW_ARTIFACTS_DESTINATION",
    "MLFLOW_DEFAULT_ARTIFACT_ROOT",
    "MLFLOW_READ_REPLICA_BACKEND_STORE_URI",
    "_MLFLOW_SERVER_READ_REPLICA_BACKEND_STORE",
    "MLFLOW_ENABLE_WORKSPACES",
    BACKEND_STORE_URI_ENV_VAR,
    ARTIFACTS_DESTINATION_ENV_VAR,
    ARTIFACT_ROOT_ENV_VAR,
]


class Env:
    """A temporary tracking store, the auth store beside it, and the calls that drive the command."""

    def __init__(self, tmp_path: Path, auth_store: SqlAlchemyStore):
        self.root = tmp_path / "artifacts"
        self.destination = tmp_path / "destination"
        self.uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
        self.auth = auth_store
        self.tracking = MlflowSqlAlchemyStore(self.uri, str(self.root))
        self.audit: list = []

    def invoke(self, *args: str):
        return CliRunner().invoke(admin_cli.main, list(args), catch_exceptions=False)

    def experiment(self, name: str, artifact_location=None, deleted=False, grants=True) -> str:
        exp_id = self.tracking.create_experiment(name, artifact_location=artifact_location)
        if grants:
            self.auth.create_experiment_permission(exp_id, "alice@example.com", "MANAGE")
        if deleted:
            self.tracking.delete_experiment(exp_id)
        return exp_id

    def run(self, exp_id: str, deleted=False) -> str:
        run = self.tracking.create_run(exp_id, "alice", int(time.time() * 1000), [], "run")
        run_id = run.info.run_id
        artifact_dir = self.artifact_dir(run.info.artifact_uri)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / "model.bin").write_text("x")
        if deleted:
            self.tracking.delete_run(run_id)
        return run_id

    def artifact_dir(self, artifact_uri: str) -> Path:
        if artifact_uri.startswith("mlflow-artifacts:"):
            return self.destination / artifact_uri.split(":", 1)[1].lstrip("/")
        return Path(artifact_uri.replace("file://", "", 1))

    def run_exists(self, run_id: str) -> bool:
        try:
            self.tracking.get_run(run_id)
            return True
        except mlflow.exceptions.MlflowException:
            return False

    def experiment_exists(self, exp_id: str) -> bool:
        try:
            self.tracking.get_experiment(exp_id)
            return True
        except mlflow.exceptions.MlflowException:
            return False

    def backdate(self, run_ids=(), experiment_ids=()) -> None:
        """Make the trash entries look a year old."""
        old = int((time.time() - 365 * 86400) * 1000)
        with self.tracking.ManagedSessionMaker() as session:
            for run_id in run_ids:
                session.query(SqlRun).filter(SqlRun.run_uuid == run_id).update({"deleted_time": old})
            for exp_id in experiment_ids:
                session.query(SqlExperiment).filter(SqlExperiment.experiment_id == int(exp_id)).update({"last_update_time": old})


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MLFLOW_BACKEND_STORE_URI", f"sqlite:///{tmp_path / 'mlflow.db'}")
    # Whatever the command exports is removed again at teardown.
    for name in (BACKEND_STORE_URI_ENV_VAR, ARTIFACTS_DESTINATION_ENV_VAR, ARTIFACT_ROOT_ENV_VAR):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr("mlflow.server.handlers._tracking_store", None)
    monkeypatch.setattr("mlflow.tracking._tracking_service.utils._tracking_uri", None)
    monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", False)
    monkeypatch.setitem(admin_cli._CACHE_WARNING_STATE, "logged", False)
    monkeypatch.setattr(admin_cli, "configure_mlflow_environment", lambda *a, **k: {})

    auth = SqlAlchemyStore()
    auth.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    auth.create_user("alice@example.com", "Alice")
    e = Env(tmp_path, auth)
    monkeypatch.setenv("MLFLOW_ARTIFACTS_DESTINATION", str(e.destination))

    def audit(event, actor, **kwargs):
        e.audit.append({"event": event, "actor": actor, **kwargs})

    with patch.object(admin_cli, "store", auth), patch.object(admin_cli, "emit_audit_event", audit):
        yield e
    auth.engine.dispose()


def body(result) -> dict:
    return json.loads(result.stdout)


class TestCleanup:
    def test_hard_deletes_the_trash_and_its_permission_rows_and_leaves_the_rest(self, env):
        kept_exp = env.experiment("active")
        kept_run = env.run(kept_exp)
        trashed_run = env.run(kept_exp, deleted=True)
        trashed_exp = env.experiment("trashed")
        run_in_trashed_exp = env.run(trashed_exp)
        env.tracking.delete_experiment(trashed_exp)
        trashed_run_dir = env.artifact_dir(env.tracking.get_run(trashed_run).info.artifact_uri)
        kept_run_dir = env.artifact_dir(env.tracking.get_run(kept_run).info.artifact_uri)

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 0, result.output
        out = body(result)
        assert sorted(out["deleted_runs"]) == sorted([trashed_run, run_in_trashed_exp])
        assert out["deleted_experiments"] == [trashed_exp]
        assert not env.run_exists(trashed_run) and not env.run_exists(run_in_trashed_exp) and not env.experiment_exists(trashed_exp)
        assert env.run_exists(kept_run) and env.experiment_exists(kept_exp)
        assert not trashed_run_dir.exists()
        assert (kept_run_dir / "model.bin").exists()
        assert env.auth.list_experiment_ids_with_grants() == [kept_exp]

    def test_audit_events_use_the_cli_actor_and_say_so(self, env):
        env.experiment("trashed", deleted=True)

        assert env.invoke("trash", "cleanup").exit_code == 0

        events = {a["event"]: a for a in env.audit}
        assert set(events) == {"trash.permissions_cleanup", "trash.cleanup"}
        for event in events.values():
            assert event["actor"] == "system:cli"
            assert event["detail"]["source"] == "cli"

    def test_proxied_artifact_uris_resolve_to_the_artifacts_destination(self, env):
        exp = env.experiment("proxied", artifact_location="mlflow-artifacts:/proxied", deleted=False)
        run_id = env.run(exp, deleted=True)
        artifact_dir = env.artifact_dir(env.tracking.get_run(run_id).info.artifact_uri)
        assert artifact_dir.is_relative_to(env.destination) and (artifact_dir / "model.bin").exists()

        result = env.invoke("trash", "cleanup", "--run-ids", run_id)

        assert result.exit_code == 0, result.output
        assert body(result)["deleted_runs"] == [run_id]
        assert not artifact_dir.exists()

    def test_artifacts_destination_option_beats_the_environment(self, env, tmp_path):
        other = tmp_path / "other"
        exp = env.experiment("proxied", artifact_location="mlflow-artifacts:/proxied")
        run_id = env.run(exp, deleted=True)
        moved = other / "proxied" / run_id / "artifacts"
        moved.mkdir(parents=True)
        (moved / "model.bin").write_text("x")

        result = env.invoke("trash", "cleanup", "--run-ids", run_id, "--artifacts-destination", str(other))

        assert result.exit_code == 0, result.output
        assert not moved.exists()

    def test_a_proxied_uri_without_a_destination_keeps_the_run_and_exits_1(self, env, monkeypatch):
        monkeypatch.delenv("MLFLOW_ARTIFACTS_DESTINATION")
        exp = env.experiment("proxied", artifact_location="mlflow-artifacts:/proxied")
        run_id = env.run(exp, deleted=True)

        result = env.invoke("trash", "cleanup", "--run-ids", run_id)

        assert result.exit_code == 1
        assert body(result)["failed_runs"] == [{"run_id": run_id, "error": "Failed to delete artifacts"}]
        assert env.run_exists(run_id)

    def test_older_than_keeps_recent_trash_and_takes_old_trash(self, env):
        exp = env.experiment("active")
        recent = env.run(exp, deleted=True)
        old = env.run(exp, deleted=True)
        env.backdate(run_ids=[old])

        result = env.invoke("trash", "cleanup", "--older-than", "30d")

        assert result.exit_code == 0, result.output
        assert body(result)["deleted_runs"] == [old]
        assert env.run_exists(recent) and not env.run_exists(old)

    def test_older_than_applies_to_experiments(self, env):
        recent = env.experiment("recent", deleted=True)
        old = env.experiment("old", deleted=True)
        env.backdate(experiment_ids=[old])

        result = env.invoke("trash", "cleanup", "--older-than", "30d")

        assert result.exit_code == 0, result.output
        assert body(result)["deleted_experiments"] == [old]
        assert env.experiment_exists(recent)
        assert env.auth.list_experiment_ids_with_grants() == [recent]

    def test_named_ids_limit_the_cleanup_to_what_was_named(self, env):
        exp = env.experiment("active")
        named = env.run(exp, deleted=True)
        other = env.run(exp, deleted=True)
        trashed_exp = env.experiment("trashed", deleted=True)
        other_exp = env.experiment("other trashed", deleted=True)

        result = env.invoke("trash", "cleanup", "--run-ids", named, "--experiment-ids", trashed_exp)

        assert result.exit_code == 0, result.output
        out = body(result)
        assert out["deleted_runs"] == [named] and out["deleted_experiments"] == [trashed_exp]
        assert env.run_exists(other) and env.experiment_exists(other_exp)
        assert env.auth.list_experiment_ids_with_grants() == sorted([exp, other_exp])

    def test_naming_an_active_experiment_is_refused_with_exit_1(self, env):
        exp = env.experiment("active")

        result = env.invoke("trash", "cleanup", "--experiment-ids", exp)

        assert result.exit_code == 1
        assert "not in deleted lifecycle stage" in body(result)["error"]
        assert env.experiment_exists(exp) and env.auth.list_experiment_ids_with_grants() == [exp]

    def test_an_unknown_experiment_is_refused_with_exit_1(self, env):
        env.experiment("active")

        result = env.invoke("trash", "cleanup", "--experiment-ids", "999")

        assert result.exit_code == 1
        assert body(result) == {"error": "Experiment 999 not found"}

    def test_a_failed_permission_cleanup_exits_1_and_keeps_the_deletes(self, env):
        trashed = env.experiment("trashed", deleted=True)

        with patch.object(env.auth, "delete_experiment_grant_rows", side_effect=RuntimeError("boom")):
            result = env.invoke("trash", "cleanup")

        assert result.exit_code == 1
        out = body(result)
        assert out["deleted_experiments"] == [trashed]
        assert out["failed_permission_cleanups"] == [{"experiment_id": trashed, "error": "Failed to remove permission rows"}]

    def test_an_empty_trash_is_exit_0(self, env):
        env.experiment("active")

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 0
        assert body(result)["total_deleted_runs"] == 0

    def test_stdout_is_one_json_document(self, env):
        env.experiment("trashed", deleted=True)

        result = env.invoke("trash", "cleanup")

        assert json.loads(result.stdout)  # nothing but the document on stdout
        assert "total_deleted_experiments" in result.stdout


class TestConfiguration:
    def test_no_backend_store_is_exit_2(self, env, monkeypatch):
        monkeypatch.delenv("MLFLOW_BACKEND_STORE_URI")

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 2
        assert "backend store is not configured" in result.output

    @pytest.mark.parametrize("uri", ["http://tracking.example.com:5000", "databricks", "https://user:pw@host"])
    def test_a_remote_backend_is_exit_2(self, env, uri):
        result = env.invoke("trash", "cleanup", "--backend-store-uri", uri)

        assert result.exit_code == 2
        assert "pw" not in result.output.replace("permanently", "")

    def test_the_backend_option_beats_the_environment(self, env, tmp_path):
        other = tmp_path / "other.db"
        MlflowSqlAlchemyStore(f"sqlite:///{other}", str(tmp_path / "a2"))

        result = env.invoke("trash", "cleanup", "--backend-store-uri", f"sqlite:///{other}")

        assert result.exit_code == 0, result.output
        assert os.environ[BACKEND_STORE_URI_ENV_VAR] == f"sqlite:///{other}"

    def test_the_server_environment_is_reproduced(self, env):
        assert env.invoke("trash", "cleanup").exit_code == 0

        assert os.environ[BACKEND_STORE_URI_ENV_VAR] == env.uri
        assert os.environ[ARTIFACTS_DESTINATION_ENV_VAR] == str(env.destination)

    def test_a_backend_that_cannot_be_opened_is_exit_2_and_hides_the_password(self, env):
        result = env.invoke("trash", "cleanup", "--backend-store-uri", "postgresql://user:s3cr3t@127.0.0.1:1/db")

        assert result.exit_code == 2
        assert "s3cr3t" not in result.output

    @pytest.mark.parametrize("value", ["", "0d", "0s", "0", "0h0m"])
    def test_an_empty_or_zero_older_than_is_exit_2_and_deletes_nothing(self, env, value):
        exp = env.experiment("trashed", deleted=True)
        run = env.run(env.experiment("active"), deleted=True)

        result = env.invoke("trash", "cleanup", "--older-than", value)

        assert result.exit_code == 2
        assert env.experiment_exists(exp) and env.run_exists(run)

    def test_an_unparsable_older_than_is_exit_2(self, env):
        result = env.invoke("trash", "cleanup", "--older-than", "soon")

        assert result.exit_code == 2

    def test_workspace_flags_together_are_exit_2(self, env):
        assert env.invoke("trash", "cleanup", "--workspace", "a", "--all-workspaces").exit_code == 2

    def test_workspace_is_refused_when_workspaces_are_off(self, env):
        exp = env.experiment("trashed", deleted=True)

        result = env.invoke("trash", "cleanup", "--workspace", "team-a")

        assert result.exit_code == 2
        assert "not enabled" in result.output
        assert env.experiment_exists(exp)

    def test_all_workspaces_with_workspaces_off_is_the_one_unscoped_cleanup(self, env):
        exp = env.experiment("trashed", deleted=True)

        result = env.invoke("trash", "cleanup", "--all-workspaces")

        assert result.exit_code == 0, result.output
        assert body(result)["deleted_experiments"] == [exp]  # the plain body, not {"workspaces": ...}
        assert "workspaces" not in body(result)
        assert not env.experiment_exists(exp)

    def test_all_workspaces_with_workspaces_off_accepts_named_ids(self, env):
        exp = env.experiment("trashed", deleted=True)

        result = env.invoke("trash", "cleanup", "--all-workspaces", "--experiment-ids", exp)

        assert result.exit_code == 0, result.output
        assert body(result)["deleted_experiments"] == [exp]

    def test_the_scope_follows_the_plugin_config_not_the_flag(self, env, monkeypatch):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        monkeypatch.setattr(admin_cli, "_list_workspaces", lambda: ["team-a"])
        monkeypatch.setattr(
            admin_cli,
            "cleanup_trash",
            lambda actor, **kw: __import__("mlflow_oidc_auth.trash_cleanup", fromlist=["TrashResult"]).TrashResult(200, {"deleted_runs": []}),
        )
        monkeypatch.setattr(admin_cli, "_in_workspace", lambda name: contextlib.nullcontext())

        result = env.invoke("trash", "cleanup", "--all-workspaces")

        assert result.exit_code == 0 and list(body(result)["workspaces"]) == ["team-a"]


class TestWorkspaces:
    @pytest.fixture
    def workspaces_on(self, env, monkeypatch):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        monkeypatch.setattr(admin_cli, "_list_workspaces", lambda: ["team-a", "team-b"])
        return env

    def test_workspaces_enabled_requires_a_workspace_flag(self, workspaces_on):
        result = workspaces_on.invoke("trash", "cleanup")

        assert result.exit_code == 2
        assert "--workspace NAME or --all-workspaces" in result.output

    def test_each_workspace_is_cleaned_inside_its_own_context(self, workspaces_on, monkeypatch):
        seen = []
        from mlflow.utils import workspace_context

        def fake_cleanup(actor, **kwargs):
            seen.append(workspace_context.get_request_workspace())
            kwargs["ports"].emit("trash.cleanup", actor, resource_type="trash", detail={})
            from mlflow_oidc_auth.trash_cleanup import TrashResult

            return TrashResult(200, {"deleted_runs": [], "deleted_experiments": [], "total_deleted_runs": 0, "total_deleted_experiments": 0})

        monkeypatch.setattr(admin_cli, "cleanup_trash", fake_cleanup)
        monkeypatch.setattr(admin_cli, "_in_workspace", lambda name: workspace_context.ServerWorkspaceContext(name))

        result = workspaces_on.invoke("trash", "cleanup", "--all-workspaces")

        assert result.exit_code == 0, result.output
        assert seen == ["team-a", "team-b"]
        assert list(body(result)["workspaces"]) == ["team-a", "team-b"]
        assert [a["detail"]["workspace"] for a in workspaces_on.audit] == ["team-a", "team-b"]

    def test_an_unknown_workspace_is_exit_2(self, workspaces_on, monkeypatch):
        monkeypatch.setattr(admin_cli, "cleanup_trash", lambda *a, **k: pytest.fail("must not run"))

        result = workspaces_on.invoke("trash", "cleanup", "--workspace", "nope")

        assert result.exit_code == 2 and "Unknown workspace" in result.output

    def test_one_workspace_only(self, workspaces_on, monkeypatch):
        from mlflow_oidc_auth.trash_cleanup import TrashResult

        names = []
        monkeypatch.setattr(admin_cli, "_in_workspace", lambda name: names.append(name) or contextlib.nullcontext())
        monkeypatch.setattr(admin_cli, "cleanup_trash", lambda actor, **kw: TrashResult(200, {"deleted_runs": []}))

        result = workspaces_on.invoke("trash", "cleanup", "--workspace", "team-b")

        assert result.exit_code == 0 and names == ["team-b"]
        assert list(body(result)["workspaces"]) == ["team-b"]

    def test_a_failing_workspace_does_not_stop_the_others_but_exits_1(self, workspaces_on, monkeypatch):
        from mlflow_oidc_auth.trash_cleanup import TrashResult

        calls = []

        def fake_cleanup(actor, **kwargs):
            calls.append(1)
            return TrashResult(500, {"error": "Cleanup operation failed"}) if len(calls) == 1 else TrashResult(200, {"deleted_runs": []})

        monkeypatch.setattr(admin_cli, "_in_workspace", lambda name: contextlib.nullcontext())
        monkeypatch.setattr(admin_cli, "cleanup_trash", fake_cleanup)

        result = workspaces_on.invoke("trash", "cleanup", "--all-workspaces")

        assert result.exit_code == 1 and len(calls) == 2


class TestSweep:
    def grants(self, env, ids):
        for exp_id in ids:
            env.auth.create_experiment_permission(exp_id, "alice@example.com", "MANAGE")

    def test_dry_run_reports_and_removes_nothing(self, env):
        live = env.experiment("live")
        self.grants(env, ["901", "902"])

        result = env.invoke("trash", "sweep-permissions")

        assert result.exit_code == 0, result.output
        out = body(result)
        assert out["dry_run"] is True and out["missing_experiments"] == ["901", "902"] and out["removed_rows"] == 0
        assert env.auth.list_experiment_ids_with_grants() == sorted([live, "901", "902"])

    def test_apply_removes_only_the_orphans(self, env):
        live = env.experiment("live")
        trashed = env.experiment("trashed", deleted=True)  # still exists: kept
        self.grants(env, ["901", "902"])

        result = env.invoke("trash", "sweep-permissions", "--apply")

        assert result.exit_code == 0, result.output
        out = body(result)
        assert out["dry_run"] is False and out["missing_experiments"] == ["901", "902"] and out["removed_rows"] == 2
        assert env.auth.list_experiment_ids_with_grants() == sorted([live, trashed])
        sweep_event = [a for a in env.audit if a["event"] == "trash.permissions_sweep"][0]
        assert sweep_event["actor"] == "system:cli" and sweep_event["detail"]["source"] == "cli"

    def test_apply_is_refused_with_a_read_replica_but_a_dry_run_works(self, env, monkeypatch):
        self.grants(env, ["901"])
        monkeypatch.setenv("MLFLOW_READ_REPLICA_BACKEND_STORE_URI", "sqlite:///replica.db")

        refused = env.invoke("trash", "sweep-permissions", "--apply")
        dry = env.invoke("trash", "sweep-permissions")

        assert refused.exit_code == 1 and "omit --apply" in body(refused)["error"] and "dry_run" not in body(refused)["error"]
        assert env.auth.list_experiment_ids_with_grants() == ["901"]
        assert dry.exit_code == 0 and body(dry)["replica_reads"] is True

    def test_apply_is_refused_when_the_workspace_store_is_not_authoritative(self, env, monkeypatch):
        self.grants(env, ["901"])
        monkeypatch.setattr("mlflow_oidc_auth.trash_cleanup.workspace_listing_is_authoritative", lambda: False)

        result = env.invoke("trash", "sweep-permissions", "--apply")

        assert result.exit_code == 1 and "workspace store" in body(result)["error"] and "mlflow-oidc-auth trash cleanup" in body(result)["error"]
        assert env.auth.list_experiment_ids_with_grants() == ["901"]

    def test_pages_are_followed_until_done(self, env, monkeypatch):
        monkeypatch.setattr(orphans, "_EXTERNAL_LOOKUP_LIMIT", 1)
        self.grants(env, ["901", "902", "903"])

        result = env.invoke("trash", "sweep-permissions", "--apply")

        assert result.exit_code == 0, result.output
        out = body(result)
        assert out["pages"] >= 3 and out["truncated"] is False
        assert out["missing_experiments"] == ["901", "902", "903"] and out["removed_rows"] == 3
        assert env.auth.list_experiment_ids_with_grants() == []

    def test_the_page_cap_stops_the_sweep_and_exits_1(self, env, monkeypatch):
        monkeypatch.setattr(orphans, "_EXTERNAL_LOOKUP_LIMIT", 1)
        self.grants(env, ["901", "902", "903"])

        result = env.invoke("trash", "sweep-permissions", "--max-pages", "1")

        assert result.exit_code == 1
        out = body(result)
        assert out["pages"] == 1 and out["truncated"] is True and out["next_after"]

    def test_apply_exits_1_when_experiments_stay_unresolved(self, env):
        self.grants(env, ["901"])
        # A tracking store that errors on every lookup leaves every id unresolved.
        with patch("mlflow.server.handlers._get_tracking_store") as get_store:
            get_store.return_value.get_experiment.side_effect = RuntimeError("down")
            dry = env.invoke("trash", "sweep-permissions")
            applied = env.invoke("trash", "sweep-permissions", "--apply")

        assert body(applied)["unresolved_experiments"] == ["901"]
        assert applied.exit_code == 1
        assert dry.exit_code == 0 and body(dry)["unresolved_experiments"] == ["901"]
        assert env.auth.list_experiment_ids_with_grants() == ["901"]

    def test_a_sweep_failure_is_exit_1(self, env):
        with patch.object(env.auth, "list_experiment_ids_with_grants", side_effect=RuntimeError("boom")):
            result = env.invoke("trash", "sweep-permissions")

        assert result.exit_code == 1
        assert body(result)["error"] == "Permission sweep failed"

    def test_no_backend_store_is_exit_2(self, env, monkeypatch):
        monkeypatch.delenv("MLFLOW_BACKEND_STORE_URI")

        assert env.invoke("trash", "sweep-permissions").exit_code == 2


def test_the_console_script_is_declared():
    text = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text()

    assert 'mlflow-oidc-auth = "mlflow_oidc_auth.admin_cli:run"' in text
    assert 'mlflow-oidc-server = "mlflow_oidc_auth.cli:run"' in text


class TestRealWorkspaceStore:
    """MLflow's own workspace-aware SQLite store: nothing about the workspace handling is stubbed."""

    @pytest.fixture
    def ws(self, env, monkeypatch, tmp_path):
        from mlflow.entities.workspace import Workspace
        from mlflow.store.tracking.sqlalchemy_workspace_store import WorkspaceAwareSqlAlchemyStore
        from mlflow.store.workspace.sqlalchemy_store import SqlAlchemyStore as WorkspaceStore
        from mlflow.utils.workspace_context import ServerWorkspaceContext

        monkeypatch.setenv("MLFLOW_ENABLE_WORKSPACES", "true")
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        monkeypatch.setattr("mlflow.server.workspace_helpers._workspace_store", None)
        # A workspace store beside the tracking store is MLflow's built-in listing, which the sweep also trusts.
        tracking = WorkspaceAwareSqlAlchemyStore(env.uri, str(env.root))
        workspace_store = WorkspaceStore(env.uri)
        for name in ("ws-a", "ws-b"):
            workspace_store.create_workspace(Workspace(name=name))
        env.tracking = tracking
        made = {}
        for name in ("ws-a", "ws-b"):
            with ServerWorkspaceContext(name):
                exp = tracking.create_experiment(f"exp-{name}")
                env.auth.create_experiment_permission(exp, "alice@example.com", "MANAGE")
                run = env.run(exp, deleted=True)
                made[name] = (exp, run)
        return made

    def exists(self, env, name, run_id):
        from mlflow.utils.workspace_context import ServerWorkspaceContext

        with ServerWorkspaceContext(name):
            return env.run_exists(run_id)

    def test_workspace_a_deletes_only_a_and_all_workspaces_deletes_both(self, env, ws):
        run_a, run_b = ws["ws-a"][1], ws["ws-b"][1]

        first = env.invoke("trash", "cleanup", "--workspace", "ws-a")

        assert first.exit_code == 0, first.output
        assert body(first)["workspaces"]["ws-a"]["deleted_runs"] == [run_a]
        assert not self.exists(env, "ws-a", run_a) and self.exists(env, "ws-b", run_b)

        second = env.invoke("trash", "cleanup", "--all-workspaces")

        assert second.exit_code == 0, second.output
        assert set(body(second)["workspaces"]) == {"default", "ws-a", "ws-b"}  # MLflow always has a default workspace
        assert body(second)["workspaces"]["ws-b"]["deleted_runs"] == [run_b]
        assert not self.exists(env, "ws-b", run_b)
        assert {"ws-a", "ws-b"} <= {a["detail"]["workspace"] for a in env.audit}

    def test_a_missing_workspace_flag_is_exit_2(self, env, ws):
        assert env.invoke("trash", "cleanup").exit_code == 2
        assert self.exists(env, "ws-a", ws["ws-a"][1])

    def test_an_unknown_workspace_is_exit_2(self, env, ws):
        assert env.invoke("trash", "cleanup", "--workspace", "ws-c").exit_code == 2
        assert self.exists(env, "ws-a", ws["ws-a"][1])

    def test_no_mlruns_directory_is_created(self, env, ws, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        assert env.invoke("trash", "cleanup", "--all-workspaces").exit_code == 0

        assert not (tmp_path / "mlruns").exists()


class TestAuthDatabaseIsNotMigrated:
    def test_a_database_behind_the_code_is_exit_2_and_left_alone(self, env, tmp_path, monkeypatch):
        from sqlalchemy import create_engine, inspect

        from mlflow_oidc_auth.store import _LazyStore

        auth_uri = f"sqlite:///{tmp_path / 'behind.db'}"
        create_engine(auth_uri).connect().close()
        lazy = _LazyStore()
        monkeypatch.setattr(config, "OIDC_USERS_DB_URI", auth_uri)
        monkeypatch.setattr(admin_cli, "store", lazy)

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 2
        assert "schema" in result.output and "same image" in result.output
        assert inspect(create_engine(auth_uri)).get_table_names() == []

    def test_a_current_database_opens(self, env, tmp_path, monkeypatch):
        from mlflow_oidc_auth.store import _LazyStore

        auth_uri = f"sqlite:///{tmp_path / 'current.db'}"
        migrated = SqlAlchemyStore()
        migrated.init_db(auth_uri)
        migrated.engine.dispose()
        lazy = _LazyStore()
        monkeypatch.setattr(config, "OIDC_USERS_DB_URI", auth_uri)
        monkeypatch.setattr(admin_cli, "store", lazy)

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 0, result.output
        lazy.engine.dispose()


class TestAuditTraceability:
    def test_events_say_who_and_where(self, env, monkeypatch):
        monkeypatch.setenv("HOSTNAME", "cleanup-pod-1")
        monkeypatch.setattr(admin_cli.getpass, "getuser", lambda: "mlflow")
        env.experiment("trashed", deleted=True)

        assert env.invoke("trash", "cleanup").exit_code == 0

        assert env.audit and all(a["actor"] == "system:cli" for a in env.audit)
        for event in env.audit:
            assert event["detail"]["invoked_by"] == "mlflow" and event["detail"]["host"] == "cleanup-pod-1"

    def test_an_unknown_os_user_does_not_break_the_audit(self, env, monkeypatch):
        def no_user():
            raise KeyError("no passwd entry")

        monkeypatch.setattr(admin_cli.getpass, "getuser", no_user)
        env.experiment("trashed", deleted=True)

        assert env.invoke("trash", "cleanup").exit_code == 0
        assert env.audit[0]["detail"]["invoked_by"] is None


class TestUsage:
    @pytest.mark.parametrize("flag", [["--run-ids", "r1"], ["--experiment-ids", "1"]])
    def test_named_ids_with_all_workspaces_are_exit_2_when_workspaces_are_on(self, env, monkeypatch, flag):
        monkeypatch.setattr(config, "MLFLOW_ENABLE_WORKSPACES", True)
        monkeypatch.setattr(admin_cli, "_list_workspaces", lambda: ["team-a"])
        result = env.invoke("trash", "cleanup", "--all-workspaces", *flag)

        assert result.exit_code == 2 and "--workspace NAME" in result.output

    @pytest.mark.parametrize("value", ["..d", "1.2.3d", "1..5h"])
    def test_a_malformed_number_is_a_usage_error(self, env, value):
        assert env.invoke("trash", "cleanup", "--older-than", value).exit_code == 2


class TestPermissionCache:
    """The CLI deletes rows in its own process; its flush must reach the cache the server reads."""

    @pytest.fixture
    def caches(self, env, monkeypatch):
        from mlflow_oidc_auth.cache import redis_backend
        from mlflow_oidc_auth.utils import grant_context, permissions

        class Created(list):
            fresh = None

        created = Created()

        class FakeRedis:
            def __init__(self, url, prefix, ttl):
                self.url, self.prefix, self.ttl, self.cleared, self.store = url, prefix, ttl, 0, {}
                created.append(self)

            def get(self, key):
                return self.store.get(key)

            def set(self, key, value):
                self.store[key] = value

            def delete(self, key):
                self.store.pop(key, None)

            def delete_prefix(self, prefix):
                pass

            def clear(self):
                self.cleared += 1

        monkeypatch.setattr(redis_backend, "RedisCacheBackend", FakeRedis)
        monkeypatch.setattr(permissions, "_permission_cache", None)
        monkeypatch.setattr(grant_context, "_section_cache", None)

        def fresh():
            """Forget every cache built so far (the test's own setup built some), so only the CLI's are seen."""
            created.clear()
            monkeypatch.setattr(permissions, "_permission_cache", None)
            monkeypatch.setattr(grant_context, "_section_cache", None)
            grant_context.GUARD.reset()

        created.fresh = fresh
        yield created
        grant_context.GUARD.reset()

    def test_with_redis_the_flush_reaches_the_shared_cache_with_the_configured_prefix(self, env, caches, monkeypatch, caplog):
        monkeypatch.setattr(config, "CACHE_BACKEND", "redis")
        monkeypatch.setattr(config, "CACHE_REDIS_URL", "redis://cache.example:6379/0")
        monkeypatch.setattr(config, "CACHE_KEY_PREFIX", "shared:")
        env.experiment("trashed", deleted=True)
        caches.fresh()

        with caplog.at_level("WARNING"):
            result = env.invoke("trash", "cleanup")

        assert result.exit_code == 0, result.output
        by_prefix = {c.prefix: c for c in caches}
        assert by_prefix["shared:permissions_v2:"].cleared == 1
        assert by_prefix["shared:grant_context_v2:"].cleared == 1
        assert all(c.url == "redis://cache.example:6379/0" for c in caches)
        assert "may keep serving" not in caplog.text

    def test_with_a_local_cache_it_warns_once(self, env, monkeypatch, caplog):
        monkeypatch.setattr(config, "CACHE_BACKEND", "local")
        env.experiment("one", deleted=True)
        env.experiment("two", deleted=True)

        with caplog.at_level("WARNING"):
            assert env.invoke("trash", "cleanup").exit_code == 0

        assert caplog.text.count("may keep serving these grants for up to PERMISSION_CACHE_TTL_SECONDS") == 1

    def test_no_warning_when_nothing_was_removed(self, env, monkeypatch, caplog):
        monkeypatch.setattr(config, "CACHE_BACKEND", "local")
        env.experiment("active")

        with caplog.at_level("WARNING"):
            assert env.invoke("trash", "cleanup").exit_code == 0

        assert "may keep serving" not in caplog.text


class TestAuthDatabaseOpening:
    def test_a_missing_sqlite_file_is_exit_2_and_is_not_created(self, env, tmp_path, monkeypatch):
        from mlflow_oidc_auth.store import _LazyStore

        missing = tmp_path / "nowhere" / "auth.db"
        monkeypatch.setattr(config, "OIDC_USERS_DB_URI", f"sqlite:///{missing}")
        monkeypatch.setattr(admin_cli, "store", _LazyStore())

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 2 and "was not found" in result.output
        assert not missing.exists() and not missing.parent.exists()

    def test_the_engine_is_disposed_when_the_schema_is_behind(self, tmp_path):
        from sqlalchemy import create_engine

        from mlflow_oidc_auth.db.utils import SchemaBehindError

        path = tmp_path / "behind.db"
        create_engine(f"sqlite:///{path}").connect().close()
        auth = SqlAlchemyStore()
        with patch("sqlalchemy.engine.Engine.dispose", autospec=True) as dispose:
            with pytest.raises(SchemaBehindError):
                auth.init_db(f"sqlite:///{path}", migrate=False)

        assert dispose.called

    def test_the_configured_alembic_version_table_is_the_one_checked(self, tmp_path, monkeypatch):
        from sqlalchemy import create_engine

        from mlflow_oidc_auth.db.utils import SchemaBehindError, assert_schema_current

        monkeypatch.setattr(config, "OIDC_ALEMBIC_VERSION_TABLE", "custom_versions")
        auth = SqlAlchemyStore()
        auth.init_db(f"sqlite:///{tmp_path / 'custom.db'}")
        auth.engine.dispose()
        engine = create_engine(f"sqlite:///{tmp_path / 'custom.db'}")

        assert_schema_current(engine)  # the migrations recorded their revision in custom_versions

        monkeypatch.setattr(config, "OIDC_ALEMBIC_VERSION_TABLE", "alembic_version")
        with pytest.raises(SchemaBehindError):
            assert_schema_current(engine)
        engine.dispose()


class TestRealAuthStoreSingleton:
    """The genuine ``store`` singleton, not a replacement: what a CronJob really runs."""

    @pytest.fixture
    def real(self, env, monkeypatch):
        from mlflow_oidc_auth import store as store_module

        singleton = store_module.store
        saved = object.__getattribute__(singleton, "_instance")
        object.__setattr__(singleton, "_instance", None)
        monkeypatch.setattr(admin_cli, "store", singleton)
        yield singleton
        leftover = object.__getattribute__(singleton, "_instance")
        if leftover is not None and leftover is not saved:
            leftover.engine.dispose()
        object.__setattr__(singleton, "_instance", saved)

    def test_a_missing_file_is_exit_2_and_nothing_is_created(self, env, real, tmp_path, monkeypatch):
        missing = tmp_path / "gone" / "auth.db"
        monkeypatch.setattr(config, "OIDC_USERS_DB_URI", f"sqlite:///{missing}")

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 2 and "was not found" in result.output
        assert not missing.exists() and not missing.parent.exists()

    def test_an_unmigrated_empty_file_is_exit_2_and_stays_unmigrated(self, env, real, tmp_path, monkeypatch):
        from sqlalchemy import create_engine, inspect

        path = tmp_path / "empty.db"
        create_engine(f"sqlite:///{path}").connect().close()
        monkeypatch.setattr(config, "OIDC_USERS_DB_URI", f"sqlite:///{path}")

        result = env.invoke("trash", "cleanup")

        engine = create_engine(f"sqlite:///{path}")
        tables = inspect(engine).get_table_names()
        engine.dispose()
        assert result.exit_code == 2 and "schema" in result.output
        assert "alembic_version" not in tables and tables == []

    @pytest.mark.parametrize("uri_form", ["sqlite:///file:{path}?uri=true", "sqlite:///{path}?uri=true"])
    def test_uri_form_databases_skip_the_existence_check(self, tmp_path, uri_form):
        from mlflow_oidc_auth.db.utils import AuthDatabaseNotFoundError

        auth = SqlAlchemyStore()
        try:
            auth.init_db(uri_form.format(path=tmp_path / "uri.db"), migrate=False)
        except AuthDatabaseNotFoundError:
            pytest.fail("a URI-form database must not be judged by a file check")
        except Exception:
            pass  # whatever else SQLite says about it, it is not "not found"
        finally:
            engine = getattr(auth, "engine", None)
            if engine is not None:
                engine.dispose()


class TestMigrateIfNeededUsesTheConfiguredTable:
    def test_no_upgrade_runs_when_a_custom_table_is_current(self, tmp_path, monkeypatch):
        from sqlalchemy import create_engine

        from mlflow_oidc_auth.db import utils as dbutils

        monkeypatch.setattr(config, "OIDC_ALEMBIC_VERSION_TABLE", "custom_versions")
        auth = SqlAlchemyStore()
        auth.init_db(f"sqlite:///{tmp_path / 'custom.db'}")
        auth.engine.dispose()
        engine = create_engine(f"sqlite:///{tmp_path / 'custom.db'}")

        with patch.object(dbutils, "upgrade") as upgrade:
            dbutils.migrate_if_needed(engine, "head")

        assert not upgrade.called
        engine.dispose()

    def test_an_unmigrated_database_is_still_upgraded(self, tmp_path):
        from sqlalchemy import create_engine

        from mlflow_oidc_auth.db import utils as dbutils

        engine = create_engine(f"sqlite:///{tmp_path / 'new.db'}")

        dbutils.migrate_if_needed(engine, "head")

        dbutils.assert_schema_current(engine)
        engine.dispose()


class TestSchemaDirection:
    def _lazy(self, env, tmp_path, monkeypatch, revision):
        from sqlalchemy import create_engine, text

        from mlflow_oidc_auth.store import _LazyStore

        uri = f"sqlite:///{tmp_path / 'dir.db'}"
        auth = SqlAlchemyStore()
        auth.init_db(uri)
        auth.engine.dispose()
        if revision is not None:
            engine = create_engine(uri)
            with engine.begin() as conn:
                conn.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": revision})
            engine.dispose()
        monkeypatch.setattr(config, "OIDC_USERS_DB_URI", uri)
        monkeypatch.setattr(admin_cli, "store", _LazyStore())

    def test_an_unknown_revision_means_the_schema_is_newer(self, env, tmp_path, monkeypatch):
        self._lazy(env, tmp_path, monkeypatch, "ffffffffffff")

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 2
        assert "newer than this image (revision ffffffffffff)" in result.output and "server's image" in result.output

    def test_a_known_older_revision_means_the_schema_is_behind(self, env, tmp_path, monkeypatch):
        from alembic.script import ScriptDirectory

        from mlflow_oidc_auth.db.utils import _get_alembic_config

        cfg = _get_alembic_config("sqlite://")
        older = next(r.revision for r in ScriptDirectory.from_config(cfg).walk_revisions() if r.revision != ScriptDirectory.from_config(cfg).get_current_head())
        self._lazy(env, tmp_path, monkeypatch, older)

        result = env.invoke("trash", "cleanup")

        assert result.exit_code == 2 and "schema is at revision" in result.output and "newer" not in result.output


class TestSweepOutputIsCapped:
    def test_long_id_lists_are_capped_with_counts(self, env, monkeypatch):
        monkeypatch.setattr("mlflow_oidc_auth.admin_cli.AUDIT_ID_SAMPLE", 3)
        for exp_id in range(901, 907):
            env.auth.create_experiment_permission(str(exp_id), "alice@example.com", "MANAGE")

        result = env.invoke("trash", "sweep-permissions")

        out = body(result)
        assert result.exit_code == 0
        assert out["missing_experiments"] == ["901", "902", "903"]
        assert out["missing_count"] == 6 and out["unresolved_count"] == 0 and out["lists_truncated"] is True


class TestOneBackendStore:
    def test_cleanup_uses_the_instance_prepared_from_the_configured_backend_and_root(self, env, monkeypatch):
        from mlflow_oidc_auth.trash_cleanup import TrashResult

        seen = {}

        def spy(actor, **kwargs):
            seen["store"] = kwargs["ports"].get_backend_store()
            return TrashResult(200, {"deleted_runs": []})

        monkeypatch.setattr(admin_cli, "cleanup_trash", spy)
        monkeypatch.setenv("MLFLOW_DEFAULT_ARTIFACT_ROOT", str(env.root))

        with patch("mlflow.tracking._get_store", wraps=mlflow.tracking._get_store) as lookup:
            result = env.invoke("trash", "cleanup")
        calls = lookup.call_args_list

        assert result.exit_code == 0, result.output
        assert seen["store"] is admin_cli._state["backend_store"]
        assert len(calls) == 1 and calls[0].args == (env.uri, str(env.root))  # ...and it is the only one
        assert seen["store"].artifact_root_uri == str(env.root)


class TestMigrateIfNeededCustomTable:
    def _engine(self, tmp_path, name="m.db"):
        from sqlalchemy import create_engine

        return create_engine(f"sqlite:///{tmp_path / name}")

    def test_an_empty_database_is_upgraded_into_the_custom_table(self, tmp_path, monkeypatch):
        from mlflow_oidc_auth.db import utils as dbutils

        monkeypatch.setattr(config, "OIDC_ALEMBIC_VERSION_TABLE", "custom_versions")
        engine = self._engine(tmp_path)

        dbutils.migrate_if_needed(engine, "head")

        dbutils.assert_schema_current(engine)
        engine.dispose()

    def test_a_database_behind_in_the_custom_table_is_upgraded(self, tmp_path, monkeypatch):
        from alembic.script import ScriptDirectory
        from sqlalchemy import text

        from mlflow_oidc_auth.db import utils as dbutils

        monkeypatch.setattr(config, "OIDC_ALEMBIC_VERSION_TABLE", "custom_versions")
        engine = self._engine(tmp_path, "behind.db")
        dbutils.migrate_if_needed(engine, "head")
        cfg = dbutils._get_alembic_config("sqlite://")
        script = ScriptDirectory.from_config(cfg)
        older = next(r.revision for r in script.walk_revisions() if r.revision != script.get_current_head())
        with engine.begin() as conn:
            conn.execute(text("UPDATE custom_versions SET version_num = :v"), {"v": older})

        with patch.object(dbutils, "upgrade", wraps=dbutils.upgrade) as upgrade:
            try:
                dbutils.migrate_if_needed(engine, "head")
            except Exception:
                pass  # re-running migrations over an already-built schema may fail; only the decision matters here

        assert upgrade.called
        engine.dispose()

    def test_a_current_database_in_the_custom_table_skips_the_upgrade(self, tmp_path, monkeypatch):
        from mlflow_oidc_auth.db import utils as dbutils

        monkeypatch.setattr(config, "OIDC_ALEMBIC_VERSION_TABLE", "custom_versions")
        engine = self._engine(tmp_path, "cur.db")
        dbutils.migrate_if_needed(engine, "head")

        with patch.object(dbutils, "upgrade") as upgrade:
            dbutils.migrate_if_needed(engine, "head")

        assert not upgrade.called
        engine.dispose()


class TestCleanupDryRun:
    def test_reports_what_would_go_and_deletes_nothing(self, env):
        exp = env.experiment("active")
        trashed_run = env.run(exp, deleted=True)
        trashed_exp = env.experiment("trashed", deleted=True)
        kept_run = env.run(exp)
        run_dir = env.artifact_dir(env.tracking.get_run(trashed_run).info.artifact_uri)

        result = env.invoke("trash", "cleanup", "--dry-run")

        assert result.exit_code == 0, result.output
        out = body(result)
        assert out["dry_run"] is True
        assert out["would_delete_runs"] == [trashed_run] and out["would_delete_runs_count"] == 1
        assert out["would_delete_experiments"] == [trashed_exp] and out["would_delete_experiments_count"] == 1
        assert env.run_exists(trashed_run) and env.run_exists(kept_run) and env.experiment_exists(trashed_exp)
        assert (run_dir / "model.bin").exists()
        assert env.auth.list_experiment_ids_with_grants() == sorted([exp, trashed_exp])
        assert env.audit == []

    def test_lists_are_capped_with_counts(self, env, monkeypatch):
        import dataclasses

        real = admin_cli._ports
        monkeypatch.setattr(admin_cli, "_ports", lambda workspace=None: dataclasses.replace(real(workspace), audit_id_sample=2))
        for n in range(4):
            env.experiment(f"t{n}", deleted=True)

        out = body(env.invoke("trash", "cleanup", "--dry-run"))

        assert len(out["would_delete_experiments"]) == 2 and out["would_delete_experiments_count"] == 4 and out["lists_truncated"] is True

    def test_honours_older_than_and_names_what_it_would_keep(self, env):
        exp = env.experiment("active")
        recent = env.run(exp, deleted=True)
        old = env.run(exp, deleted=True)
        env.backdate(run_ids=[old])

        out = body(env.invoke("trash", "cleanup", "--dry-run", "--older-than", "30d"))

        assert out["would_delete_runs"] == [old] and recent not in out["would_delete_runs"]

    def test_a_refused_artifact_location_is_reported_and_still_exit_0(self, env):
        run_id = env.run(env.experiment("escape"), deleted=True)
        with env.tracking.ManagedSessionMaker() as session:
            session.query(SqlRun).filter(SqlRun.run_uuid == run_id).update({"artifact_uri": f"file:///d/x?/1/{run_id}/artifacts"})

        result = env.invoke("trash", "cleanup", "--dry-run", "--run-ids", run_id)

        assert result.exit_code == 0
        assert body(result)["failed_runs"][0]["error"].startswith("Refused artifact location")
        assert env.run_exists(run_id)

    def test_a_dry_run_with_a_bad_request_is_still_a_failure(self, env):
        assert env.invoke("trash", "cleanup", "--dry-run", "--experiment-ids", "999").exit_code == 1


class TestCliOutputAndCapability:
    def test_print_redacts_string_values_and_stays_valid_json(self, capsys):
        admin_cli._print({"error": "failed for https://user:s3cret@db.example/x?token=abc", "list": ["see http://h/p?password=zzz"], "n": 1})

        out = capsys.readouterr().out
        parsed = json.loads(out)
        assert "s3cret" not in out and "abc" not in out and "zzz" not in out
        assert parsed["n"] == 1 and "token=********" in parsed["error"]

    def test_the_sweep_does_not_need_a_store_that_can_hard_delete(self, env):
        from types import SimpleNamespace

        with patch("mlflow.tracking._get_store", return_value=SimpleNamespace()):
            sweep = env.invoke("trash", "sweep-permissions")
            cleanup = env.invoke("trash", "cleanup")

        assert sweep.exit_code == 0, sweep.output
        assert cleanup.exit_code == 2 and "permanent deletion" in cleanup.output


class TestSweepStopReasons:
    def _page(self, **over):
        from mlflow_oidc_auth.trash_cleanup import TrashResult

        base = {
            "dry_run": True,
            "checked_experiments": 1,
            "missing_experiments": [],
            "unresolved_experiments": [],
            "truncated": True,
            "next_after": "5",
            "removed_rows": 0,
            "replica_reads": False,
        }
        return TrashResult(200, {**base, **over})

    def test_the_page_limit(self, env, monkeypatch, caplog):
        monkeypatch.setattr(admin_cli, "sweep_permissions", lambda *a, **k: self._page())

        with caplog.at_level("WARNING"):
            result = env.invoke("trash", "sweep-permissions", "--max-pages", "2")

        assert result.exit_code == 1
        assert body(result)["stop_reason"] == "max_pages" and body(result)["pages"] == 2
        assert "stopped at --max-pages=2" in caplog.text

    def test_a_truncated_page_without_a_cursor(self, env, monkeypatch, caplog):
        pages = iter([self._page(next_after="7"), self._page(next_after=None)])
        monkeypatch.setattr(admin_cli, "sweep_permissions", lambda *a, **k: next(pages))

        with caplog.at_level("WARNING"):
            result = env.invoke("trash", "sweep-permissions")

        assert result.exit_code == 1
        assert body(result)["stop_reason"] == "no_next_after"
        assert "could not continue past experiment 7; re-run" in caplog.text
        assert "--max-pages" not in caplog.text

    def test_a_finished_sweep_has_no_stop_reason(self, env):
        out = body(env.invoke("trash", "sweep-permissions"))

        assert out["stop_reason"] is None
