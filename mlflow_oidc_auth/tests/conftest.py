"""Shared pytest configuration for the mlflow-oidc-auth test suite."""

import os
import sys
import threading

import dotenv
import pytest

# ``mlflow_oidc_auth.config`` calls ``load_dotenv()`` at import time, which walks up
# from the package directory and picks up whatever ".env" a developer keeps at the
# repository root - including inside a git worktree, where the search reaches the
# parent checkout. Those values then leak into the suite: a local
# ``MLFLOW_ENABLE_WORKSPACES=True``, for instance, makes MLflow's workspace-aware
# store reject every query that has no workspace context, failing a dozen router
# tests that pass in CI (where no ".env" exists). Neutralise the load so the suite
# always sees the CI environment.
#
# This runs at conftest import time, before any test module imports the config, so
# the ``from dotenv import load_dotenv`` there binds to the no-op. Tests that need
# specific configuration set it explicitly (``patch.dict(os.environ, ...)``).
dotenv.load_dotenv = lambda *args, **kwargs: False

# MLflow 3.14 put the filesystem tracking/registry backends into maintenance mode and
# raises unless callers opt in explicitly. Several router tests exercise real endpoints
# that fall back to the default './mlruns' store; they are testing our authorization
# layer, not MLflow's storage policy, so opt in for the suite.
os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

# The issue detection schedule guard's background thread would sweep whatever tracking store a
# test that enters the app lifespan happens to use, concurrently with the test. Its tests drive
# the guard directly instead.
os.environ.setdefault("ISSUE_DETECTION_SCHEDULE_GUARD_INTERVAL_SECONDS", "0")

# Imported once, here, before any test runs — the reference identity `_config_module_guard`
# below checks every test against (#353).
import mlflow_oidc_auth
import mlflow_oidc_auth.config as _config_module
import mlflow_oidc_auth.oauth as _oauth_module

from mlflow_oidc_auth.tests import _sharding


# Opt-in CI sharding (``--shard-count``/``--shard-index``); a no-op without those options.
def pytest_addoption(parser: pytest.Parser) -> None:
    _sharding.add_shard_options(parser)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session: pytest.Session, config: pytest.Config, items: list) -> None:
    # trylast: select after marker deselection (-m) has already run.
    _sharding.select_shard(session, config, items)


@pytest.fixture(autouse=True)
def _fresh_grant_context_cache():
    """Start every test with an empty grant-context section cache (issue #460).

    Sections are cached per user across requests — and so, in one process, across tests. Two
    tests that each build their own store with the same usernames must not see each other's
    grants. Production invalidates through the store wrappers; a test that swaps in a fresh
    database writes nothing the wrappers could see.
    """
    import mlflow_oidc_auth.utils.grant_context as grant_context

    grant_context._section_cache = None
    grant_context.GUARD.reset()
    yield
    grant_context._section_cache = None
    grant_context.GUARD.reset()


@pytest.fixture(autouse=True)
def _config_module_guard():
    """Fail the test that leaves a second ``mlflow_oidc_auth.config``/``oauth`` in the process.

    A couple of tests delete ``mlflow_oidc_auth.config`` (and, in ``test_oauth.py``,
    ``mlflow_oidc_auth.oauth``) from ``sys.modules`` to force a fresh read of an env-driven
    setting, then restore the original module object on teardown (via
    ``monkeypatch.delitem(..., raising=False)`` or an equivalent ``addCleanup``). If a future
    test does the deletion without restoring it, every import of the module from that point on
    resolves to a second, orphaned instance, and which copy a given test sees becomes
    dependent on run order under pytest-randomly — see #353.

    Restoring the ``sys.modules`` entry alone is not sufficient: reimporting a deleted
    submodule also makes the import system ``setattr`` the parent package (e.g.
    ``mlflow_oidc_auth.config = <new module>``), so code that reaches the module via the
    package attribute (``from mlflow_oidc_auth import oauth as oauth_mod``) would still see
    the duplicate even after ``sys.modules`` was put back. Check both. This is four identity
    comparisons, so it adds no meaningful overhead to the suite.
    """
    yield
    assert sys.modules.get("mlflow_oidc_auth.config") is _config_module, (
        "mlflow_oidc_auth.config was replaced in sys.modules and not restored — use "
        "monkeypatch.delitem(sys.modules, 'mlflow_oidc_auth.config', raising=False), or "
        "restore the original module object explicitly, instead of a bare `del`/`pop`"
    )
    assert mlflow_oidc_auth.config is _config_module, (
        "mlflow_oidc_auth.config (the package attribute) was left pointing at a duplicate "
        "module — restoring sys.modules is not enough; also restore the attribute the import "
        "system sets on the parent package (e.g. monkeypatch.setattr(mlflow_oidc_auth, "
        "'config', <original>))"
    )
    assert (
        sys.modules.get("mlflow_oidc_auth.oauth") is _oauth_module
    ), "mlflow_oidc_auth.oauth was replaced in sys.modules and not restored — restore the original module object instead of a bare `del`/`pop`"
    assert mlflow_oidc_auth.oauth is _oauth_module, (
        "mlflow_oidc_auth.oauth (the package attribute) was left pointing at a duplicate "
        "module — restoring sys.modules is not enough; also restore the attribute the import "
        "system sets on the parent package"
    )


@pytest.fixture(autouse=True)
def _enforce_response_contract(monkeypatch):
    """Check every response a test receives through ``TestClient`` against its route's model (#458).

    Handlers that return their own ``JSONResponse`` are never validated by FastAPI, so without
    this a body could drift from the OpenAPI contract — or grow an undocumented field — and every
    test would still pass.

    Coverage is exactly this: responses obtained through ``TestClient``. A handler a test awaits
    directly is checked only when the test wraps it with ``contract.checked()``; one awaited bare
    is not. A JSON response on a plugin path that resolves to no route fails. See
    ``mlflow_oidc_auth/tests/contract.py``.
    """
    from starlette.testclient import TestClient

    from mlflow_oidc_auth.tests.contract import check_response

    original = TestClient.request

    def request(self, *args, **kwargs):
        response = original(self, *args, **kwargs)
        root_path = getattr(getattr(self, "_transport", None), "root_path", "") or ""
        check_response(self.app, response, root_path=root_path)
        return response

    monkeypatch.setattr(TestClient, "request", request)
    yield


def _reset_auth_process_state():
    """Everything the authentication path keeps in the process: windows, logs, counters and caches."""
    from mlflow_oidc_auth import auth as _auth
    from mlflow_oidc_auth import basic_auth_pool as _pool
    from mlflow_oidc_auth.middleware import auth_middleware as _mw
    from mlflow_oidc_auth import auth_pools as _pools

    _auth._jwks_flights.clear()
    _auth._jwks_history.clear()
    _auth._fetch_fault_log.clear()
    _auth._source_ledger.clear()
    _auth._bad_signature_log.clear()
    _auth._jwks_cache.clear()
    _auth._provider_jwks_cache.clear()
    _auth._unknown_kid_log.clear()
    _auth._bearer_pending = 0
    _pool._pending = 0
    for pool in (_mw._AUTH_DB_POOL, _mw._PROVISION_POOL):
        pool._pending = 0
    with _pools._refusal_log_lock:
        _pools.refusal_log.clear()
    from mlflow_oidc_auth.utils.bearer_identity_cache import GUARD as _bearer_guard

    _bearer_guard.reset()
    _mw._denial_audit_seen.clear()
    _mw._NOT_PROVISIONABLE.clear()
    _mw._PROVISIONING.clear()
    _mw._plugin_alive = 0
    _mw.WORKSPACE_PLUGIN_SLOTS.alive = 0
    _mw._plugin_waiters.clear()
    _mw._plugin_inflight.clear()
    _mw._provisioning_lock = threading.Lock()
    _auth._jwks_validation_origin.set(None)  # the default: no test inherits another's origin
    from mlflow_oidc_auth.repository import user_token as _user_token

    _user_token._unmeasurable_warned.clear()
    _mw._bad_credentials_state.update(known=_mw._new_bad_credentials_state(), unknown=_mw._new_bad_credentials_state())


@pytest.fixture(autouse=True)
def _reset_jwks_fetch_state():
    """Windows, fault logs, refusal logs, bad-credential budgets and pool counters are process-wide; no test may depend on another's."""
    _reset_auth_process_state()
    yield
    _reset_auth_process_state()


@pytest.fixture(autouse=True)
def _no_background_legacy_scan(request):
    """No test has the legacy-token scan thread racing its measurements (the perf gate counts statements).

    Ownership of the state is still recorded, so a direct ``refresh_legacy_state()`` works; only the
    thread is not started. Tests of the scan itself are marked ``legacy_refresher``.
    """
    from mlflow_oidc_auth.repository import user_token as _user_token

    enabled = request.node.get_closest_marker("legacy_refresher") is not None
    previous = _user_token._refresher_autostart
    _user_token._refresher_autostart = enabled
    yield
    _user_token._refresher_autostart = previous


def _reset_legacy_state(user_token):
    user_token.stop_legacy_refresher()
    user_token._legacy_state.update(exists=None, checked=0.0, cost=0.0, rescan_soon=False)
    user_token._default_cost["seconds"] = None
    user_token._cheap_cost["seconds"] = None
    user_token._unmeasurable_warned.clear()
    user_token._scan_failure_log["last"] = None
    user_token._refresher_closed = False


@pytest.fixture(autouse=True)
def _reset_legacy_secret_flag():
    """The "legacy secrets exist" flag, the measured costs and the rescan thread are process-wide; each test gets its own database."""
    from mlflow_oidc_auth.repository import user_token as _user_token

    _reset_legacy_state(_user_token)
    yield
    _reset_legacy_state(_user_token)
