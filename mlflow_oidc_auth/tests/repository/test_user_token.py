"""``UserTokenRepository`` against a real database (issue #189).

What these pin, beyond "it works":

* authentication verifies **one** hash per request, however many tokens the user holds;
* a token authenticates only its own user, only while unexpired;
* the per-user cap, name uniqueness and lifetime limits hold;
* ``last_used_at`` is written at most once a minute;
* deleting is scoped to the owner — another user's token id reads as not found.
"""

import threading
import contextlib
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from mlflow.exceptions import MlflowException

from mlflow_oidc_auth.repository import user_token as user_token_module
from mlflow_oidc_auth.repository.user_token import (
    LAST_USED_RESOLUTION_SECONDS,
    MAX_LIVE_TOKENS_PER_USER,
    parse_prefix,
)
from mlflow_oidc_auth.tests.token_helpers import set_known_token

ALICE = "alice@example.com"
BOB = "bob@example.com"
LEGACY_SECRET = "aB3dE6gH9jK2mN5pQ8sT1vW4"  # shaped like a pre-#189 secret; only ever in a tmp db

pytestmark = pytest.mark.legacy_refresher


def _in(days: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


@pytest.fixture
def store(tmp_path):
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    s = SqlAlchemyStore()
    s.init_db(f"sqlite:///{tmp_path / 'auth.db'}")
    s.create_user(ALICE, "Alice")
    s.create_user(BOB, "Bob")
    yield s
    s.engine.dispose()


def _quiet_refresher(store) -> None:
    """For tests that count statements: stop the background legacy scan and keep the store the owner.

    The scan shares the engine, so a scan that wakes mid-test would be counted as the request's own
    statement. Stopping it (and checking it really exited) leaves the count exact while still
    counting a statement the code under test issues from any thread.
    """
    import weakref

    from mlflow_oidc_auth.repository import user_token

    with user_token._refresher_lock:
        thread = user_token._refresher["thread"]
    user_token.stop_legacy_refresher()
    if thread is not None and thread.ident is not None:  # recorded but never started when autostart is off
        thread.join(timeout=60)  # generous: its first job is a hash-cost measurement a stop cannot interrupt
        assert not thread.is_alive(), "the legacy scan thread did not stop"
    with user_token._refresher_lock:
        user_token._refresher["owner"] = weakref.ref(store.user_token_repo)  # still the owner, for direct scans


@contextlib.contextmanager
def _recorded_statements(engine):
    """Every statement run on ``engine`` inside the block, from any thread, except connection set-up PRAGMAs."""
    from sqlalchemy import event

    statements: list[str] = []

    def record(conn, cursor, statement, *a):
        if _first_word(statement) != "PRAGMA":
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _first_word(statement: str) -> str:
    return (statement.split(None, 1) or [""])[0].upper()


def _first_words(statements: list[str]) -> list[str]:
    return [_first_word(statement) for statement in statements]


def _expire(store, token_id: int) -> None:
    from mlflow_oidc_auth.db.models import SqlUserToken

    table = SqlUserToken.__table__
    with store.engine.begin() as conn:
        conn.execute(table.update().where(table.c.id == token_id).values(expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)))


class TestFormat:
    def test_the_plaintext_carries_its_prefix(self, store):
        record, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        assert plaintext.startswith(f"mlf_{record.token_prefix}_")
        assert parse_prefix(plaintext) == record.token_prefix

    @pytest.mark.parametrize("value", ["", LEGACY_SECRET, "mlf_short_x", "mlf_abcdefgh_", "scim_abcdefgh_secret", None, 42])
    def test_values_that_are_not_ours_have_no_prefix(self, value):
        assert parse_prefix(value) is None


class TestAuthenticate:
    def test_a_token_authenticates_its_user(self, store):
        _, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        assert store.authenticate_user(ALICE, plaintext) is True

    def test_the_username_is_case_insensitive(self, store):
        _, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        assert store.authenticate_user(ALICE.upper(), plaintext) is True

    def test_a_token_does_not_authenticate_another_user(self, store):
        """The prefix finds the row; the row must also belong to the named user."""
        _, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        assert store.authenticate_user(BOB, plaintext) is False

    def test_an_unknown_user_is_refused(self, store):
        _, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        assert store.authenticate_user("ghost@example.com", plaintext) is False

    def test_a_right_prefix_with_a_wrong_secret_is_refused(self, store):
        record, _ = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        assert store.authenticate_user(ALICE, f"mlf_{record.token_prefix}_not-the-secret") is False

    def test_an_expired_token_is_refused(self, store):
        record, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        _expire(store, record.id)

        assert store.authenticate_user(ALICE, plaintext) is False

    def test_a_deleted_token_is_refused_immediately(self, store):
        record, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        store.delete_user_token(ALICE, record.id)

        assert store.authenticate_user(ALICE, plaintext) is False

    @pytest.mark.parametrize("value", ["", None])
    def test_an_empty_secret_is_refused(self, store, value):
        set_known_token(store, ALICE, LEGACY_SECRET)

        assert store.authenticate_user(ALICE, value) is False

    def test_every_token_of_a_user_works_independently(self, store):
        tokens = [store.create_user_token(ALICE, f"t{i}", _in(30), created_by=ALICE)[1] for i in range(3)]

        assert all(store.authenticate_user(ALICE, t) for t in tokens)

    def test_one_hash_is_verified_however_many_tokens_the_user_holds(self, store):
        """The DoS the prefix exists to prevent: work must not scale with the user's token count."""
        for i in range(MAX_LIVE_TOKENS_PER_USER - 1):
            store.create_user_token(ALICE, f"t{i}", _in(30), created_by=ALICE)
        _, plaintext = store.create_user_token(ALICE, "last", _in(30), created_by=ALICE)
        set_known_token(store, ALICE, LEGACY_SECRET)

        import threading

        real = user_token_module.check_password_hash
        mine = threading.get_ident()
        calls = []

        def counting(*args, **kwargs):
            # Only this thread's: a background cost measurement (the legacy-secret scan) hashes too, and is not an attempt.
            if threading.get_ident() == mine:
                calls.append(1)
            return real(*args, **kwargs)

        with patch.object(user_token_module, "check_password_hash", side_effect=counting):
            assert store.authenticate_user(ALICE, plaintext) is True
            assert store.authenticate_user(ALICE, f"mlf_{plaintext.split('_')[1]}_wrong") is False
            assert store.authenticate_user(ALICE, "not-any-token") is False
            assert store.authenticate_user(ALICE, LEGACY_SECRET) is True

        assert len(calls) == 4  # one per attempt, however many tokens the user holds

    def test_a_carried_over_secret_authenticates(self, store):
        set_known_token(store, ALICE, LEGACY_SECRET)

        assert store.authenticate_user(ALICE, LEGACY_SECRET) is True
        assert store.authenticate_user(BOB, LEGACY_SECRET) is False


class TestLastUsed:
    def test_the_first_use_is_recorded(self, store):
        _, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        store.authenticate_user(ALICE, plaintext)

        (record,) = store.list_user_tokens(ALICE)
        assert record.last_used_at is not None

    def test_it_is_written_at_most_once_a_minute(self, store):
        _, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        store.authenticate_user(ALICE, plaintext)
        (first,) = store.list_user_tokens(ALICE)

        store.authenticate_user(ALICE, plaintext)
        (second,) = store.list_user_tokens(ALICE)
        assert second.last_used_at == first.last_used_at

        later = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=LAST_USED_RESOLUTION_SECONDS + 1)
        with patch.object(user_token_module, "_now", return_value=later):
            store.authenticate_user(ALICE, plaintext)
        (third,) = store.list_user_tokens(ALICE)
        assert third.last_used_at == later

    def test_a_failed_attempt_is_not_recorded(self, store):
        record, _ = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        store.authenticate_user(ALICE, f"mlf_{record.token_prefix}_wrong")

        (after,) = store.list_user_tokens(ALICE)
        assert after.last_used_at is None


class TestCreate:
    def test_the_record_carries_no_secret(self, store):
        record, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by="admin@example.com")

        assert plaintext not in repr(record) and plaintext not in str(record.to_json())
        assert record.created_by == "admin@example.com"
        assert record.to_json()["active"] is True

    def test_names_are_unique_per_user(self, store):
        store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        with pytest.raises(MlflowException) as exc:
            store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        assert exc.value.error_code == "RESOURCE_ALREADY_EXISTS"

    def test_two_users_may_use_the_same_name(self, store):
        store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        store.create_user_token(BOB, "ci", _in(30), created_by=BOB)

    def test_the_name_is_trimmed_and_required(self, store):
        record, _ = store.create_user_token(ALICE, "  laptop  ", _in(30), created_by=ALICE)
        assert record.name == "laptop"

        with pytest.raises(MlflowException) as exc:
            store.create_user_token(ALICE, "   ", _in(30), created_by=ALICE)
        assert exc.value.error_code == "INVALID_PARAMETER_VALUE"

    def test_an_over_long_name_is_refused(self, store):
        with pytest.raises(MlflowException) as exc:
            store.create_user_token(ALICE, "x" * 256, _in(30), created_by=ALICE)
        assert exc.value.error_code == "INVALID_PARAMETER_VALUE"

    @pytest.mark.parametrize("expires_at", [_in(-1), _in(400), None])
    def test_the_lifetime_is_bounded_and_required(self, store, expires_at):
        with pytest.raises(MlflowException) as exc:
            store.create_user_token(ALICE, "ci", expires_at, created_by=ALICE)
        assert exc.value.error_code == "INVALID_PARAMETER_VALUE"

    def test_an_aware_expiry_is_stored_as_the_same_instant_in_utc(self, store):
        """A +14:00 offset must not become 14 extra hours of life (the store keeps naive UTC)."""
        wanted = _in(30).replace(microsecond=0).astimezone(timezone(timedelta(hours=14)))

        record, _ = store.create_user_token(ALICE, "ci", wanted, created_by=ALICE)

        assert record.expires_at.replace(tzinfo=timezone.utc) == wanted

    def test_an_unknown_user_is_not_found(self, store):
        with pytest.raises(MlflowException) as exc:
            store.create_user_token("ghost@example.com", "ci", _in(30), created_by=None)
        assert exc.value.error_code == "RESOURCE_DOES_NOT_EXIST"

    def test_the_cap_counts_only_unexpired_tokens(self, store):
        records = [store.create_user_token(ALICE, f"t{i}", _in(30), created_by=ALICE)[0] for i in range(MAX_LIVE_TOKENS_PER_USER)]

        with pytest.raises(MlflowException) as exc:
            store.create_user_token(ALICE, "one-too-many", _in(30), created_by=ALICE)
        assert exc.value.error_code == "INVALID_STATE"

        _expire(store, records[0].id)
        store.create_user_token(ALICE, "room-again", _in(30), created_by=ALICE)

    def test_the_cap_is_per_user(self, store):
        for i in range(MAX_LIVE_TOKENS_PER_USER):
            store.create_user_token(ALICE, f"t{i}", _in(30), created_by=ALICE)

        store.create_user_token(BOB, "t0", _in(30), created_by=BOB)

    def test_issuing_clears_the_users_expired_tokens(self, store):
        """Expired rows can never authenticate; clearing them on issue keeps the table bounded
        however short the lifetimes a user keeps requesting."""
        old, _ = store.create_user_token(ALICE, "old", _in(30), created_by=ALICE)
        _expire(store, old.id)
        bobs, _ = store.create_user_token(BOB, "bobs", _in(30), created_by=BOB)
        _expire(store, bobs.id)

        store.create_user_token(ALICE, "new", _in(30), created_by=ALICE)

        assert [r.name for r in store.list_user_tokens(ALICE)] == ["new"]
        assert [r.name for r in store.list_user_tokens(BOB)] == ["bobs"], "only the issuing user's rows are cleared"

    def test_a_deactivated_user_cannot_be_issued_a_token(self, store):
        """A token issued to an inactive account would come back to life on reactivation."""
        store.update_user(ALICE, active=False)

        with pytest.raises(MlflowException) as exc:
            store.create_user_token(ALICE, "ci", _in(30), created_by="admin@example.com")
        assert exc.value.error_code == "INVALID_STATE"
        with pytest.raises(MlflowException) as exc:
            store.replace_user_token(ALICE, "default", _in(30), created_by="admin@example.com")
        assert exc.value.error_code == "INVALID_STATE"
        assert store.list_user_tokens(ALICE) == []

    def test_the_name_of_an_expired_token_can_be_reused(self, store):
        """The expired row is cleared before the duplicate-name check, not after."""
        old, _ = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        _expire(store, old.id)

        record, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        assert record.token_prefix != old.token_prefix
        assert store.authenticate_user(ALICE, plaintext) is True

    def test_the_lifetime_limit_is_exactly_366_days(self, store):
        store.create_user_token(ALICE, "edge", _in(365.99), created_by=ALICE)

        with pytest.raises(MlflowException):
            store.create_user_token(ALICE, "over", _in(366.01), created_by=ALICE)

    def test_a_prefix_seen_by_the_pre_check_is_retried(self, store):
        taken, _ = store.create_user_token(ALICE, "first", _in(30), created_by=ALICE)
        fresh = ("0f0f0f0f", "mlf_0f0f0f0f_fresh-secret")
        with patch.object(user_token_module, "generate_token", side_effect=[(taken.token_prefix, "mlf_x_y"), fresh]):
            record, plaintext = store.create_user_token(ALICE, "second", _in(30), created_by=ALICE)

        assert (record.token_prefix, plaintext) == fresh
        assert store.authenticate_user(ALICE, plaintext) is True


class TestReplace:
    def test_replacing_deletes_the_old_token_of_that_name_only(self, store):
        _, old = store.create_user_token(ALICE, "default", _in(30), created_by=ALICE)
        _, other = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        record, new, replaced = store.replace_user_token(ALICE, "default", _in(60), created_by=ALICE)

        assert replaced is True and record.name == "default"
        assert store.authenticate_user(ALICE, old) is False
        assert store.authenticate_user(ALICE, new) is True
        assert store.authenticate_user(ALICE, other) is True

    def test_replacing_a_carried_over_secret_issues_a_prefixed_token(self, store):
        set_known_token(store, ALICE, LEGACY_SECRET)

        record, new, replaced = store.replace_user_token(ALICE, "default", _in(60), created_by=ALICE)

        assert replaced is True and record.token_prefix is not None
        assert store.authenticate_user(ALICE, LEGACY_SECRET) is False
        assert store.authenticate_user(ALICE, new) is True

    def test_replacing_when_there_is_none_creates_one(self, store):
        _, new, replaced = store.replace_user_token(ALICE, "default", _in(60), created_by=ALICE)

        assert replaced is False
        assert store.authenticate_user(ALICE, new) is True

    def test_replacing_at_the_cap_is_allowed(self, store):
        """Rotating must work for a user at the cap: the token being replaced frees its slot."""
        for i in range(MAX_LIVE_TOKENS_PER_USER - 1):
            store.create_user_token(ALICE, f"t{i}", _in(30), created_by=ALICE)
        store.create_user_token(ALICE, "default", _in(30), created_by=ALICE)

        store.replace_user_token(ALICE, "default", _in(60), created_by=ALICE)


class TestDelete:
    def test_another_users_token_reads_as_not_found(self, store):
        record, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)

        with pytest.raises(MlflowException) as exc:
            store.delete_user_token(BOB, record.id)

        assert exc.value.error_code == "RESOURCE_DOES_NOT_EXIST"
        assert store.authenticate_user(ALICE, plaintext) is True

    def test_delete_all_removes_only_that_users_tokens(self, store):
        for i in range(3):
            store.create_user_token(ALICE, f"t{i}", _in(30), created_by=ALICE)
        _, bobs = store.create_user_token(BOB, "ci", _in(30), created_by=BOB)

        assert store.delete_user_tokens(ALICE) == 3

        assert store.list_user_tokens(ALICE) == []
        assert store.authenticate_user(BOB, bobs) is True

    def test_listing_includes_expired_tokens(self, store):
        record, _ = store.create_user_token(ALICE, "old", _in(30), created_by=ALICE)
        store.create_user_token(ALICE, "new", _in(30), created_by=ALICE)
        _expire(store, record.id)

        listed = {r.name: r.to_json()["active"] for r in store.list_user_tokens(ALICE)}

        assert listed == {"old": False, "new": True}


class TestIssueRacingADeactivationOnSqlite:
    """SQLite's driver begins a transaction only at the first write, so the issue path must take
    the write lock before it reads ``active`` — otherwise a deactivation that commits in between
    is missed and the new token survives it (#415 review)."""

    def test_an_issue_waits_for_an_open_deactivation_and_is_then_refused(self, store):
        import sqlite3
        import threading
        import time

        held = sqlite3.connect(store.engine.url.database, timeout=10, isolation_level=None)
        held.execute("BEGIN IMMEDIATE")
        held.execute("UPDATE users SET active = 0 WHERE username = ?", (ALICE,))
        outcome = {}

        def issue():
            try:
                outcome["result"] = store.create_user_token(ALICE, "raced", _in(30), created_by=ALICE)
            except MlflowException as e:
                outcome["error"] = e

        thread = threading.Thread(target=issue)
        thread.start()
        try:
            time.sleep(0.5)
            assert thread.is_alive(), "expected the issue to wait for the open deactivation"
        finally:
            held.execute("COMMIT")
            held.close()
        thread.join(timeout=15)

        assert outcome.get("error") is not None and outcome["error"].error_code == "INVALID_STATE", outcome
        assert store.list_user_tokens(ALICE) == []


class TestCheckReasons:
    """``check`` says why a credential failed (#244); ``authenticate`` stays a plain bool."""

    def test_each_failure_has_its_reason(self, store):
        from mlflow_oidc_auth.repository.user_token import TokenCheck

        _, plaintext = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        record, expired = store.create_user_token(ALICE, "old", _in(30), created_by=ALICE)
        _expire(store, record.id)
        repo = store.user_token_repo
        wrong = plaintext[:-1] + ("a" if plaintext[-1] != "a" else "b")

        assert repo.check(ALICE, plaintext) is TokenCheck.OK
        assert repo.check(ALICE, wrong) is TokenCheck.MISMATCH
        assert repo.check(ALICE, expired) is TokenCheck.EXPIRED
        assert repo.check("nobody@example.com", plaintext) is TokenCheck.UNKNOWN_USER
        assert repo.check(ALICE, "mlf_00000000_" + "x" * 43) is TokenCheck.UNKNOWN  # a real account, no such token
        assert TokenCheck.UNKNOWN.account_exists and not TokenCheck.UNKNOWN_USER.account_exists and not TokenCheck.MALFORMED.account_exists
        assert repo.check(ALICE, "") is TokenCheck.MALFORMED
        assert repo.authenticate(ALICE, plaintext) is True
        assert repo.authenticate(ALICE, wrong) is False


def _write_scrypt_secret(store, username: str, secret: str, reset_flag: bool = True) -> None:
    """A carried-over pre-#189 secret as it really is: prefix-less, hashed with werkzeug's default (scrypt)."""
    from datetime import datetime, timedelta, timezone

    from werkzeug.security import generate_password_hash

    from mlflow_oidc_auth.db.models import SqlUser, SqlUserToken
    from mlflow_oidc_auth.repository import user_token

    if reset_flag:
        user_token._legacy_state.update(exists=None, checked=0.0, cost=0.0)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with store.engine.begin() as conn:
        user_id = conn.execute(SqlUser.__table__.select().where(SqlUser.__table__.c.username == username)).fetchone().id
        conn.execute(
            SqlUserToken.__table__.insert().values(
                user_id=user_id,
                name="default",
                token_prefix=None,
                token_hash=generate_password_hash(secret),
                created_at=now,
                expires_at=now + timedelta(days=30),
            )
        )


class TestEveryFailurePathCostsTheSame:
    """An unknown account, an unknown prefix and a wrong secret must not differ measurably, on either hash scheme."""

    def test_each_failure_verifies_one_hash_of_each_cost_class(self, store):
        from unittest.mock import patch

        from mlflow_oidc_auth.repository import user_token

        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        record, expired = store.create_user_token(ALICE, "old", _in(30), created_by=ALICE)
        _expire(store, record.id)
        _write_scrypt_secret(store, BOB, LEGACY_SECRET)
        store.user_token_repo.refresh_legacy_state()  # measures the legacy cost now, not inside the patched calls below
        user_token.default_method_cost()  # likewise: its first measurement verifies a hash
        user_token.stop_legacy_refresher(join=True)  # the background rescan would verify hashes inside the patched window
        wrong = good[:-1] + ("a" if good[-1] != "a" else "b")
        failures = {
            "mismatch_cheap": (ALICE, wrong),
            "mismatch_legacy": (BOB, "not-the-secret"),
            "unknown_user": ("nobody@example.com", good),
            "unknown_token": (ALICE, "mlf_00000000_" + "x" * 43),
            "malformed": (ALICE, ""),
        }
        real = user_token.check_password_hash
        kinds = {}
        for name, (user, secret) in failures.items():
            with patch.object(user_token, "check_password_hash", side_effect=real) as verify:
                assert not store.user_token_repo.check(user, secret)
            kinds[name] = sorted(user_token._hash_kind(c.args[0]) for c in verify.call_args_list)
        # No scrypt dummy is ever hashed (the legacy cost is equalised by waiting), and a mismatch
        # against a real row is that one real verification and nothing on top of it.
        mismatch_legacy = kinds.pop("mismatch_legacy")
        mismatch_cheap = kinds.pop("mismatch_cheap")
        assert mismatch_legacy == ["legacy"]
        assert mismatch_cheap == ["cheap"]
        assert all(k == ["cheap"] for k in kinds.values()), kinds  # the cheap dummy stands in where there is no row
        assert user_token.legacy_padding_seconds() > 0
        for ok in ((ALICE, good), (BOB, LEGACY_SECRET)):
            with patch.object(user_token, "check_password_hash", side_effect=real) as verify:
                assert store.user_token_repo.check(*ok)
            assert verify.call_count == 1

    def test_the_cheap_dummy_is_the_cheap_scheme(self):
        from mlflow_oidc_auth.repository import user_token

        assert user_token._DUMMY_CHEAP_HASH.startswith("pbkdf2:sha256:1000$")


class TestLegacyPaddingOnlyWhileLegacySecretsExist:
    def _scrypt_calls(self, user_token, verify):
        return [c for c in verify.call_args_list if user_token._hash_kind(c.args[0]) == "legacy"]

    def test_without_legacy_secrets_no_scrypt_dummy_runs(self, store):
        from unittest.mock import patch

        from mlflow_oidc_auth.repository import user_token

        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        store.user_token_repo.refresh_legacy_state()
        real = user_token.check_password_hash
        for user, secret in (
            (ALICE, good[:-1] + "A" if good[-1] != "A" else good[:-1] + "B"),
            ("nobody@example.com", good),
            (ALICE, ""),
            (ALICE, "mlf_00000000_" + "x" * 43),
        ):
            with patch.object(user_token, "check_password_hash", side_effect=real) as verify:
                assert not store.user_token_repo.check(user, secret)
            assert self._scrypt_calls(user_token, verify) == [], (user, secret)
            assert len(verify.call_args_list) >= 1  # the cheap verification still runs
        assert user_token._legacy_state["exists"] is False

    def test_with_legacy_secrets_no_scrypt_runs_and_the_padding_is_positive(self, store):
        from unittest.mock import patch

        from mlflow_oidc_auth.repository import user_token

        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        _write_scrypt_secret(store, BOB, LEGACY_SECRET)
        store.user_token_repo.refresh_legacy_state()
        real = user_token.check_password_hash
        for user, secret in (
            (ALICE, good[:-1] + ("A" if good[-1] != "A" else "B")),
            ("nobody@example.com", good),
            (ALICE, ""),
            (ALICE, "mlf_00000000_" + "x" * 43),
        ):
            with patch.object(user_token, "check_password_hash", side_effect=real) as verify:
                assert not store.user_token_repo.check(user, secret)
            assert self._scrypt_calls(user_token, verify) == [], (user, secret)
        assert user_token._legacy_state["exists"] is True
        assert user_token.legacy_padding_seconds() > 0

    def test_the_scan_is_retaken_in_the_background_whatever_it_found(self, store):
        from mlflow_oidc_auth.repository import user_token

        store.user_token_repo.refresh_legacy_state()
        assert user_token._legacy_state["exists"] is False
        _write_scrypt_secret(store, BOB, LEGACY_SECRET, reset_flag=False)  # an imported or restored table
        assert user_token._legacy_state["exists"] is False, "nothing on the request path rescans"
        assert store.user_token_repo.refresh_legacy_state()  # what the hourly thread runs
        assert user_token._legacy_state["exists"] is True and user_token.legacy_padding_seconds() > 0
        assert user_token.LEGACY_FLAG_TTL_SECONDS >= 3600
        assert user_token._refresher["thread"].daemon

    def test_a_failure_after_the_ttl_expires_issues_no_extra_statement(self, store):
        from mlflow_oidc_auth.repository import user_token

        _quiet_refresher(store)
        _write_scrypt_secret(store, BOB, LEGACY_SECRET)
        store.user_token_repo.refresh_legacy_state()
        with _recorded_statements(store.engine) as statements:
            store.user_token_repo.check("nobody@example.com", "x")
            first = len(statements)
            user_token._legacy_state["checked"] -= user_token.LEGACY_FLAG_TTL_SECONDS + 1  # expired
            store.user_token_repo.check("nobody@example.com", "x")
            assert len(statements) - first == first == 1, statements
            statements.clear()
            store.user_token_repo.check(ALICE, "")
            assert statements == [], "an empty secret needs no statement at all"

    def test_noting_a_written_legacy_row_pads_until_the_next_scan(self):
        from mlflow_oidc_auth.repository import user_token

        user_token._legacy_state.update(exists=False, cost=0.25)
        user_token.note_legacy_hash_written()
        assert user_token.legacy_padding_seconds() == 0.25

    def test_an_empty_secret_opens_no_session(self, store):
        from unittest.mock import patch

        from mlflow_oidc_auth.repository import user_token

        with patch.object(store.user_token_repo, "_Session", side_effect=AssertionError("a session was opened")):
            assert store.user_token_repo.check(ALICE, "") is user_token.TokenCheck.MALFORMED
            assert store.user_token_repo.check(ALICE, None) is user_token.TokenCheck.MALFORMED

    def test_a_slow_pbkdf2_legacy_row_is_detected_by_what_it_is_and_measured(self, store):
        from datetime import datetime, timezone

        from werkzeug.security import generate_password_hash

        from mlflow_oidc_auth.db.models import SqlUser, SqlUserToken
        from mlflow_oidc_auth.repository import user_token

        slow = generate_password_hash(LEGACY_SECRET, method="pbkdf2:sha256:600000")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with store.engine.begin() as conn:
            user_id = conn.execute(SqlUser.__table__.select().where(SqlUser.__table__.c.username == BOB)).fetchone().id
            conn.execute(
                SqlUserToken.__table__.insert().values(
                    user_id=user_id,
                    name="default",
                    token_prefix=None,
                    token_hash=slow,
                    created_at=now,
                    created_by=BOB,
                    expires_at=now.replace(year=now.year + 1),
                )
            )
        assert user_token._hash_kind(slow) == "cheap", "its hash looks cheap by prefix; it must still be found"
        assert store.user_token_repo.refresh_legacy_state()
        assert user_token._legacy_state["exists"] is True
        assert user_token.legacy_padding_seconds() >= user_token._measure_hash_cost(slow) * 0.5 > 0.02, "the slow pbkdf2 cost, not a fixed scrypt"


def test_init_db_scans_and_measures_nothing_on_the_calling_thread(tmp_path):
    import threading
    from unittest.mock import patch

    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    user_token.stop_legacy_refresher(join=True)
    seen = {}
    scanned = threading.Event()

    def record(name, result):
        def inner(*args, **kwargs):
            seen.setdefault(name, []).append(threading.current_thread())
            scanned.set()
            return result

        return inner

    fresh = SqlAlchemyStore()
    with (
        patch.object(user_token.UserTokenRepository, "refresh_legacy_state", record("scan", True)),
        patch.object(user_token, "default_method_cost", record("measure", 0.01)),
    ):
        fresh.init_db(f"sqlite:///{tmp_path / 'warm.db'}")
        assert scanned.wait(10)
        user_token._refresher["thread"].is_alive()
    assert threading.current_thread() not in seen.get("scan", []) + seen.get("measure", [])
    assert all(t.name == "mlflow-oidc-legacy-token-scan" for t in seen["scan"])
    user_token.stop_legacy_refresher(join=True)


def test_a_failed_credential_adds_no_statement_for_the_legacy_flag(tmp_path):
    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    fresh = SqlAlchemyStore()
    fresh.init_db(f"sqlite:///{tmp_path / 'warm.db'}")
    _quiet_refresher(fresh)  # no background scan runs while the statements are counted
    assert fresh.user_token_repo.refresh_legacy_state()
    assert user_token._legacy_state["exists"] is False
    with _recorded_statements(fresh.engine) as statements:
        assert not fresh.user_token_repo.check("nobody@example.com", "mlf_00000000_" + "x" * 43)
    assert _first_words(statements) == ["SELECT"], statements  # just the one account lookup


def test_two_init_db_calls_leave_one_live_refresher_and_the_newest_owns_the_state(tmp_path):
    import threading

    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    first = SqlAlchemyStore()
    first.init_db(f"sqlite:///{tmp_path / 'a.db'}")
    first_thread = user_token._refresher["thread"]
    second = SqlAlchemyStore()
    second.init_db(f"sqlite:///{tmp_path / 'b.db'}")
    first_thread.join(timeout=10)  # told to stop at the replacement, never joined by init_db itself
    assert not first_thread.is_alive(), "the replaced refresher is stopped"
    assert user_token._refresher["thread"].is_alive()
    assert sum(t.name == "mlflow-oidc-legacy-token-scan" and t.is_alive() for t in threading.enumerate()) == 1
    user_token._legacy_state.update(exists=False, cost=0.0)
    first.user_token_repo.refresh_legacy_state()  # a stale repository must not write the state
    assert user_token._legacy_state["exists"] is False
    user_token.stop_legacy_refresher(join=True)
    assert not any(t.name == "mlflow-oidc-legacy-token-scan" and t.is_alive() for t in threading.enumerate())


def test_an_unverifiable_hash_method_falls_back_to_a_default_cost_and_warns_once(store, caplog):
    import logging
    from datetime import datetime, timezone

    from mlflow_oidc_auth.db.models import SqlUser, SqlUserToken
    from mlflow_oidc_auth.repository import user_token

    user_token._unmeasurable_warned.clear()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with store.engine.begin() as conn:
        user_id = conn.execute(SqlUser.__table__.select().where(SqlUser.__table__.c.username == BOB)).fetchone().id
        conn.execute(
            SqlUserToken.__table__.insert().values(
                user_id=user_id,
                name="default",
                token_prefix=None,
                token_hash="argon2id$x$y",
                created_at=now,
                created_by=BOB,
                expires_at=now.replace(year=now.year + 1),
            )
        )
    with caplog.at_level(logging.WARNING):
        assert store.user_token_repo.refresh_legacy_state()
        assert store.user_token_repo.refresh_legacy_state()
    assert user_token.legacy_padding_seconds() > 0, "padding stays on"
    assert [r for r in caplog.records if "Cannot measure" in r.getMessage()].__len__() == 1


def test_noting_a_write_without_a_measured_cost_falls_back_to_the_default_and_asks_for_a_rescan():
    from mlflow_oidc_auth.repository import user_token

    user_token._legacy_state.update(exists=False, cost=0.0, rescan_soon=False)
    user_token.note_legacy_hash_written()
    assert user_token._legacy_state["rescan_soon"] is True
    # Nothing was measured by the note itself: padding fails safe with a constant, then with the default cost once known.
    assert user_token.legacy_padding_seconds() == user_token._UNMEASURED_PADDING_SECONDS
    measured = user_token.default_method_cost()
    assert user_token.legacy_padding_seconds() == measured > 0


def test_inserting_a_token_runs_no_hash_inside_the_transaction_beyond_its_own(store):
    from unittest.mock import patch

    from mlflow_oidc_auth.repository import user_token

    with (
        patch.object(user_token, "default_method_cost", side_effect=AssertionError("measured inside _insert")),
        patch.object(user_token, "_measure_hash_cost", side_effect=AssertionError("measured inside _insert")),
        patch.object(user_token, "_hash_kind", return_value=user_token._LEGACY),
    ):
        user_token.note_legacy_hash_written()
        store.create_user("insert-user@example.com", "I")
        store.create_user_token(
            "insert-user@example.com",
            "t",
            __import__("datetime").datetime.now(__import__("datetime").timezone.utc) + __import__("datetime").timedelta(days=1),
            created_by="insert-user@example.com",
        )
    assert user_token._legacy_state["exists"] is True and user_token._legacy_state["rescan_soon"] is True


def test_a_failed_first_scan_retries_soon_and_pads_conservatively_meanwhile(tmp_path):
    from unittest.mock import patch

    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    user_token.stop_legacy_refresher()
    user_token._legacy_state.update(exists=None, cost=0.0, checked=0.0)
    waits = []
    RealEvent = user_token.threading.Event

    class SpyEvent(RealEvent):
        def wait(self, timeout=None):
            if timeout in (user_token.LEGACY_RETRY_SECONDS, user_token.LEGACY_FLAG_TTL_SECONDS):
                waits.append(timeout)
                return True  # end the refresher loop after recording its first wait
            return super().wait(timeout)

    fresh = SqlAlchemyStore()
    with patch.object(user_token.UserTokenRepository, "refresh_legacy_state", return_value=False):
        with patch.object(user_token.threading, "Event", SpyEvent):
            fresh.init_db(f"sqlite:///{tmp_path / 'fail.db'}")
            user_token._refresher["thread"].join(timeout=5)
    assert waits and waits[0] == user_token.LEGACY_RETRY_SECONDS, waits
    assert user_token._legacy_state["exists"] is None
    assert user_token.legacy_padding_seconds() == user_token.default_method_cost() > 0, "fail safe: pad, do not skip"
    user_token.stop_legacy_refresher()


def test_a_replaced_repository_cannot_overwrite_the_newer_state_even_mid_scan(tmp_path):
    import threading
    from unittest.mock import patch

    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    old = SqlAlchemyStore()
    old.init_db(f"sqlite:///{tmp_path / 'old.db'}")
    reading, proceed = threading.Event(), threading.Event()
    real = user_token._read_legacy_hashes

    def slow_read(session):
        reading.set()
        assert proceed.wait(10)
        return real(session)

    result = []
    with patch.object(user_token, "_read_legacy_hashes", slow_read):
        worker = threading.Thread(target=lambda: result.append(old.user_token_repo.refresh_legacy_state()))
        worker.start()
        assert reading.wait(10)
        new = SqlAlchemyStore()
        proceed.set()  # the stale scan finishes only after the replacement below has taken ownership
        with patch.object(user_token, "_read_legacy_hashes", real):
            new.init_db(f"sqlite:///{tmp_path / 'new.db'}")
        worker.join(10)
    user_token._legacy_state.update(exists=False, cost=0.0)
    assert old.user_token_repo.refresh_legacy_state() is True
    assert user_token._legacy_state["exists"] is False
    user_token.stop_legacy_refresher()


def test_before_the_default_cost_is_measured_padding_is_a_constant_never_zero():
    from mlflow_oidc_auth.repository import user_token

    user_token._legacy_state.update(exists=None, cost=0.0)
    previous = user_token._default_cost["seconds"]
    user_token._default_cost["seconds"] = None
    try:
        assert user_token.legacy_padding_seconds() == user_token._UNMEASURED_PADDING_SECONDS > 0
    finally:
        user_token._default_cost["seconds"] = previous


def test_a_write_noted_while_a_scan_runs_is_rescanned_not_erased(tmp_path):
    import threading
    from unittest.mock import patch

    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    user_token.stop_legacy_refresher(join=True)
    in_scan, proceed, second_scan = threading.Event(), threading.Event(), threading.Event()
    scans = []

    def slow_scan(self):
        scans.append(1)
        if len(scans) == 1:
            in_scan.set()
            assert proceed.wait(10)
        else:
            second_scan.set()
        return True

    fresh = SqlAlchemyStore()
    RealEvent = user_token.threading.Event

    class FastSlices(RealEvent):
        def wait(self, timeout=None):
            return super().wait(0.01 if timeout == user_token.LEGACY_RETRY_SECONDS else timeout)

    with patch.object(user_token.UserTokenRepository, "refresh_legacy_state", slow_scan), patch.object(user_token.threading, "Event", FastSlices):
        fresh.init_db(f"sqlite:///{tmp_path / 'race.db'}")
        assert in_scan.wait(10)
        user_token.note_legacy_hash_written()  # lands mid-scan
        proceed.set()
        assert second_scan.wait(10), "the noted write was erased instead of being rescanned"
    user_token.stop_legacy_refresher(join=True)


def test_a_scan_with_no_owner_does_not_write_the_state(tmp_path):
    """Between a stop and the next owner there is no owner: a scan finishing then writes nothing."""
    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    store = SqlAlchemyStore()
    store.init_db(f"sqlite:///{tmp_path / 'o.db'}")
    user_token.stop_legacy_refresher(join=True)
    assert user_token._refresher["owner"] is None
    user_token._legacy_state.update(exists=None, checked=0.0)
    assert store.user_token_repo.refresh_legacy_state()
    assert user_token._legacy_state["exists"] is None, "a stopped scan must not write"


def test_replacing_the_refresher_installs_the_new_owner_in_the_same_critical_section(tmp_path):
    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    first = SqlAlchemyStore()
    first.init_db(f"sqlite:///{tmp_path / 'a.db'}")
    observed = []
    real_lock = user_token._refresher_lock

    class Spy:
        def __enter__(self):
            real_lock.acquire()
            observed.append(user_token._refresher["owner"] is not None)  # never None while a replacement is under way
            return self

        def __exit__(self, *exc):
            real_lock.release()

    second = SqlAlchemyStore()
    with patch.object(user_token, "_refresher_lock", Spy()):
        second.init_db(f"sqlite:///{tmp_path / 'b.db'}")
    assert observed and all(observed)
    assert user_token._refresher["owner"]() is second.user_token_repo


def test_the_refresher_is_restarted_on_first_use_after_a_fork(tmp_path):
    import os

    from mlflow_oidc_auth.repository import user_token
    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    store = SqlAlchemyStore()
    store.init_db(f"sqlite:///{tmp_path / 'f.db'}")
    first = user_token._refresher["thread"]
    assert user_token._refresher["pid"] == os.getpid()
    user_token.legacy_padding_seconds()
    assert user_token._refresher["thread"] is first, "same process: no restart"
    user_token._refresher["pid"] = os.getpid() + 1  # as inherited across a fork
    user_token.legacy_padding_seconds()
    assert user_token._refresher["thread"] is not first and user_token._refresher["pid"] == os.getpid()
    assert user_token._refresher["thread"].is_alive()


class TestTwoStageCheck:
    def test_lookup_hashes_nothing_for_junk_and_returns_a_detached_candidate_otherwise(self, store):
        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        with patch.object(user_token_module, "check_password_hash", side_effect=AssertionError("lookup must not hash")):
            assert store.user_token_repo.lookup("nobody@example.com", good) is user_token_module.TokenCheck.UNKNOWN_USER
            assert store.user_token_repo.lookup(ALICE, "mlf_00000000_" + "x" * 43) is user_token_module.TokenCheck.UNKNOWN
            assert store.user_token_repo.lookup(ALICE, "") is user_token_module.TokenCheck.MALFORMED
            candidate = store.user_token_repo.lookup(ALICE, good)
        assert isinstance(candidate, user_token_module.TokenCandidate)
        assert store.user_token_repo.verify(candidate, good) is user_token_module.TokenCheck.OK
        assert store.user_token_repo.verify(candidate, good[:-1] + ("a" if good[-1] != "a" else "b")) is user_token_module.TokenCheck.MISMATCH

    def test_no_hash_is_ever_computed_while_a_session_is_open(self, store):
        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        repo = store.user_token_repo
        real_session = repo._Session
        # Per thread: the background legacy scan uses the same sessions, and on a slow machine its
        # first scan can still be running here. Only a session held by the hashing thread counts.
        open_sessions: dict = {}

        class Tracked:
            def __init__(self, *a, **k):
                self._inner = real_session(*a, **k)

            def __enter__(self):
                me = threading.get_ident()
                open_sessions[me] = open_sessions.get(me, 0) + 1
                return self._inner.__enter__()

            def __exit__(self, *exc):
                try:
                    return self._inner.__exit__(*exc)
                finally:
                    open_sessions[threading.get_ident()] -= 1

        real_hash = user_token_module.check_password_hash

        def guarded(*a):
            assert not open_sessions.get(threading.get_ident()), "a hash was computed inside a session"
            return real_hash(*a)

        with patch.object(repo, "_Session", Tracked), patch.object(user_token_module, "check_password_hash", guarded):
            assert repo.check(ALICE, good)
            assert not repo.check(ALICE, "mlf_00000000_" + "x" * 43)
            assert not repo.check("nobody@example.com", good)

    def test_the_cheap_cost_is_a_constant_until_measured(self):
        user_token_module._cheap_cost["seconds"] = None
        assert user_token_module.cheap_verification_seconds() == user_token_module._UNMEASURED_CHEAP_SECONDS
        user_token_module._cheap_cost["seconds"] = 0.01
        try:
            assert user_token_module.cheap_verification_seconds() == 0.01
        finally:
            user_token_module._cheap_cost["seconds"] = None


class TestRevokedOrReplacedBetweenLookupAndVerify:
    def test_a_token_deleted_after_the_lookup_is_refused_when_the_use_is_recorded(self, store):
        record, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        candidate = store.user_token_repo.lookup(ALICE, good)
        store.delete_user_token(ALICE, record.id)  # revoked after the lookup, before the verify
        assert store.user_token_repo.verify(candidate, good) is user_token_module.TokenCheck.UNKNOWN

    def test_a_token_replaced_after_the_lookup_is_refused(self, store):
        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        candidate = store.user_token_repo.lookup(ALICE, good)
        store.user_token_repo.replace(ALICE, "ci", _in(30), ALICE)  # rotation: the old row goes
        assert store.user_token_repo.verify(candidate, good) is user_token_module.TokenCheck.UNKNOWN

    def test_a_row_whose_hash_changed_in_place_is_refused_too(self, store):
        from mlflow_oidc_auth.db.models import SqlUserToken

        record, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        candidate = store.user_token_repo.lookup(ALICE, good)
        with store.engine.begin() as conn:
            conn.execute(SqlUserToken.__table__.update().where(SqlUserToken.__table__.c.id == record.id).values(token_hash="pbkdf2:sha256:1000$x$y"))
        assert store.user_token_repo.verify(candidate, good) is user_token_module.TokenCheck.UNKNOWN

    def test_a_revocation_during_a_long_queue_wait_is_refused_even_with_a_fresh_last_used(self, store):
        import dataclasses
        import time as _time

        record, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        assert store.user_token_repo.verify(store.user_token_repo.lookup(ALICE, good), good) is user_token_module.TokenCheck.OK  # last_used_at is fresh now
        candidate = store.user_token_repo.lookup(ALICE, good)
        assert candidate.last_used_at is not None
        store.delete_user_token(ALICE, record.id)
        # Quick: nothing is re-read, so the unqueued path cannot see the revocation (and costs no statement).
        assert store.user_token_repo.verify(candidate, good) is user_token_module.TokenCheck.OK
        # After a 2s wait between lookup and verify the row is re-checked and the revoked token is refused.
        waited = dataclasses.replace(candidate, looked_up_at=_time.monotonic() - 2.0)
        assert store.user_token_repo.verify(waited, good) is user_token_module.TokenCheck.UNKNOWN

    def test_the_recheck_is_one_read_after_a_long_wait_and_nothing_when_unqueued(self, store):
        import dataclasses
        import time as _time

        _quiet_refresher(store)
        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        assert store.user_token_repo.verify(store.user_token_repo.lookup(ALICE, good), good) is user_token_module.TokenCheck.OK  # last_used_at fresh
        fresh = store.user_token_repo.lookup(ALICE, good)
        waited = dataclasses.replace(fresh, looked_up_at=_time.monotonic() - 2.0)
        with _recorded_statements(store.engine) as statements:
            assert store.user_token_repo.verify(fresh, good) is user_token_module.TokenCheck.OK
            unqueued = _first_words(statements)
            statements.clear()
            assert store.user_token_repo.verify(waited, good) is user_token_module.TokenCheck.OK
        assert unqueued == []
        assert _first_words(statements) == ["SELECT"], statements

    def test_a_live_token_still_verifies(self, store):
        _, good = store.create_user_token(ALICE, "ci", _in(30), created_by=ALICE)
        assert store.user_token_repo.verify(store.user_token_repo.lookup(ALICE, good), good) is user_token_module.TokenCheck.OK


def test_two_concurrent_first_uses_after_a_fork_start_one_scan_thread(tmp_path):
    import os
    import threading

    from mlflow_oidc_auth.sqlalchemy_store import SqlAlchemyStore

    fresh = SqlAlchemyStore()
    fresh.init_db(f"sqlite:///{tmp_path / 'fork.db'}")
    user_token_module._refresher["pid"] = os.getpid() + 1
    starts = []
    real = user_token_module._start_refresher
    gate = threading.Barrier(2)

    def counting(repo):
        starts.append(1)
        return real(repo)

    with patch.object(user_token_module, "_start_refresher", counting):
        workers = [threading.Thread(target=lambda: (gate.wait(5), user_token_module._restart_refresher_if_forked())) for _ in range(2)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(10)
    assert len(starts) == 1
