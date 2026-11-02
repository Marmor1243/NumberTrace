"""M4a: the schema 7 -> 8 migration REHEARSAL (mailbox-aware database). Everything runs on temporary synthetic databases and on
copies of them; production `db.py` still ends at schema 7 and no real data is touched."""

import hashlib
import sqlite3
from pathlib import Path

import pytest

from app.db import LATEST_VERSION, init_db
from app.rehearsal import schema8
from app.rehearsal.schema8 import (Decision, RehearsalError, compare, confirm_adoption, message_key, migrate_to_schema8,
                                   plan_reconciliation, rehearse, scoped_group_key, split_message_key)
from app.services.repository import Repository
from tests.schema7_fixture import FINDING_ROWS, SERVICES, build_schema7


@pytest.fixture
def source(tmp_path) -> Path:
    path = tmp_path / "numbertrace.db"
    build_schema7(path)
    return path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_of(source: Path, tmp_path: Path, name="copy.db") -> sqlite3.Connection:
    """A private working copy (never the source), opened the way the migration expects."""
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp_path / name)
    src.backup(dst)
    dst.close()
    src.close()
    return sqlite3.connect(tmp_path / name, isolation_level=None)


def rows(conn, sql, *args):
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(sql, args)]


# --- the fixture really is schema 7 -----------------------------------------------------------------------------------------------
def test_the_fixture_is_a_real_schema_7_database_and_the_application_still_ends_at_7(source):
    assert LATEST_VERSION == 7  # M4a changes nothing in production
    conn = sqlite3.connect(source)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    statuses = {r[0] for r in conn.execute("SELECT migration_status FROM services")}
    assert statuses >= {"updated", "not_reviewed", "needs_update", "not_linked", "unable_to_verify", "no_longer_used"}
    assert {r[0] for r in conn.execute("SELECT importance_override FROM services")} >= {"critical", "high", "medium", "low", None}
    init_db(source)  # production code leaves it alone
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert len(Repository(source).list_services(include_dismissed=True)) == len(SERVICES) - 1  # service 10 was deleted
    assert not source.with_name(source.name + ".bak-v7").exists()


# --- the rehearsal ------------------------------------------------------------------------------------------------------------------
def test_the_rehearsal_succeeds_and_never_touches_the_source(source):
    before = sha(source)
    report = rehearse(source)
    assert report.ok and report.differences == [] and report.idempotent and report.source_unchanged
    assert (report.source_version, report.copy_version) == (7, 8)
    assert report.foreign_key_violations_before == report.foreign_key_violations_after == 0
    assert sha(source) == before
    assert not list(source.parent.glob("*.bak*")) and not list(source.parent.glob("*-journal"))
    assert report.tables_before == {t: n for t, n in report.tables_after.items() if t != "mailboxes"}
    assert report.tables_after["mailboxes"] == 1


def test_every_migration_decision_note_priority_and_flag_survives_with_the_same_id(source):
    report = rehearse(source, keep_copy=True)
    conn = sqlite3.connect(report.copy_path)
    after = {r[0]: r[1:] for r in conn.execute("SELECT id, domain, service_name, source, migration_status, notes, dismissed, "
                                               "importance_override, confirmed, mailbox_id FROM services")}
    expected = {sid: (domain, name, source_, status, notes, dismissed, override, confirmed, 1)
                for sid, domain, name, source_, status, notes, dismissed, override, confirmed in SERVICES if sid != 10}
    assert after == expected  # status, notes, dismissed, override, confirmed: all identical, all in mailbox 1
    assert conn.execute("SELECT id FROM services WHERE migration_status='needs_update'").fetchall() == [(3,)]


def test_findings_feedback_issues_failures_cache_scans_settings_and_archive_are_identical(source):
    report = rehearse(source, keep_copy=True)
    old, new = sqlite3.connect(source), sqlite3.connect(report.copy_path)
    for table in ("finding_feedback", "reanalysis_issues", "message_failures", "seen_messages", "settings", "accounts", "evidence"):
        assert new.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() == old.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall(), table
    cols = ",".join(r[1] for r in old.execute("PRAGMA table_info(findings)"))
    assert new.execute(f"SELECT {cols} FROM findings ORDER BY message_id").fetchall() == old.execute(f"SELECT {cols} FROM findings ORDER BY message_id").fetchall()
    assert {r[0] for r in new.execute("SELECT mailbox_id FROM findings")} == {1}
    assert new.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == len(FINDING_ROWS)
    scols = ",".join(r[1] for r in old.execute("PRAGMA table_info(scans)"))
    assert new.execute(f"SELECT {scols} FROM scans ORDER BY id").fetchall() == old.execute(f"SELECT {scols} FROM scans ORDER BY id").fetchall()
    assert {r[0] for r in new.execute("SELECT mailbox_id FROM scans")} == {1}
    assert new.execute("PRAGMA foreign_key_check").fetchall() == [] and new.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_ids_are_never_reused_after_the_services_table_is_rebuilt(source):
    conn = sqlite3.connect(rehearse(source, keep_copy=True).copy_path)
    cur = conn.execute("INSERT INTO services (domain, service_name, created_at, updated_at) VALUES ('fresh.example', 'Fresh', 't', 't')")
    assert cur.lastrowid == 11  # service 10 existed and was deleted before the migration: its id stays retired


def test_the_legacy_mailbox_is_the_only_one_and_has_no_guessed_identity(source):
    conn = sqlite3.connect(rehearse(source, keep_copy=True).copy_path)
    (box,) = rows(conn, "SELECT * FROM mailboxes")
    assert (box["id"], box["provider"], box["mailbox_key"], box["legacy"]) == (1, "gmail", "default", 1)
    assert box["native_account_id"] is None and box["display_address"] is None  # unknown stays unknown: nothing is invented


# --- multiple mailboxes stay separate --------------------------------------------------------------------------------------------------
def test_the_same_vendor_can_exist_once_per_mailbox_but_never_twice_in_one(source):
    conn = sqlite3.connect(rehearse(source, keep_copy=True).copy_path)
    conn.execute("INSERT INTO mailboxes (id, provider, mailbox_key, created_at, updated_at) VALUES (2, 'outlook', 'box-2', 't', 't')")
    conn.execute("INSERT INTO services (mailbox_id, domain, service_name, created_at, updated_at) VALUES (2, 'paypal.de', 'PayPal', 't', 't')")
    assert conn.execute("SELECT COUNT(*) FROM services WHERE domain='paypal.de'").fetchone()[0] == 2
    first = conn.execute("SELECT migration_status, notes FROM services WHERE domain='paypal.de' AND mailbox_id=1").fetchone()
    assert first == ("needs_update", "check the app first")  # the first mailbox's decision is not touched by the second
    assert conn.execute("SELECT migration_status FROM services WHERE domain='paypal.de' AND mailbox_id=2").fetchone() == ("not_reviewed",)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO services (mailbox_id, domain, service_name, created_at, updated_at) VALUES (1, 'paypal.de', 'Dup', 't', 't')")


def test_a_native_message_id_can_never_collide_across_mailboxes(source):
    conn = sqlite3.connect(rehearse(source, keep_copy=True).copy_path)
    conn.execute("INSERT INTO mailboxes (id, provider, mailbox_key, created_at, updated_at) VALUES (2, 'outlook', 'box-2', 't', 't')")
    conn.execute("INSERT INTO mailboxes (id, provider, mailbox_key, created_at, updated_at) VALUES (3, 'gmail', 'second', 't', 't')")
    conn.execute("INSERT INTO services (id, mailbox_id, domain, service_name, created_at, updated_at) VALUES (50, 2, 'paypal.de', 'PayPal', 't', 't')")
    conn.execute("INSERT INTO services (id, mailbox_id, domain, service_name, created_at, updated_at) VALUES (51, 3, 'paypal.de', 'PayPal', 't', 't')")
    native = "0000000a"  # the SAME native id as an existing legacy Gmail finding
    keys = [message_key("outlook", "box-2", native), message_key("gmail", "second", native), message_key("gmail", "default", native)]
    assert len(set(keys)) == 3 and keys[2] == native  # the legacy mailbox keeps its raw id
    for key, service, mailbox in zip(keys[:2], (50, 51), (2, 3)):
        conn.execute("INSERT INTO findings (message_id, service_id, version, kind, level, rule, subject, mailbox_id) "
                     "VALUES (?, ?, 6, 'security', 'discovered', 'account_email', 's', ?)", (key, service, mailbox))
    assert conn.execute("SELECT COUNT(*) FROM findings WHERE message_id LIKE '%0000000a'").fetchone()[0] == 3
    with pytest.raises(sqlite3.IntegrityError):  # and a true duplicate in the same mailbox is still rejected
        conn.execute("INSERT INTO findings (message_id, service_id, version, kind, level, rule, subject) "
                     "VALUES (?, 50, 6, 'security', 'discovered', 'x', 's')", (keys[0],))


@pytest.mark.parametrize("provider, mailbox, native", [("outlook", "box-2", "AAMkAD=="), ("imap", "gmx-1", "INBOX:1234567:42"), ("gmail", "second", "18c3f")])
def test_message_keys_split_back_unambiguously(provider, mailbox, native):
    assert split_message_key(message_key(provider, mailbox, native)) == (provider, mailbox, native)


def test_legacy_ids_are_raw_and_invalid_references_are_rejected():
    assert message_key("gmail", "default", "18c3f0a1b2") == "18c3f0a1b2" and split_message_key("18c3f0a1b2") is None
    for bad in (("gmail", "default", "a:b"), ("Gmail", "x", "1"), ("gmail", "a:b", "1"), ("gmail", "", "1"), ("outlook", "box-2", "")):
        with pytest.raises(ValueError):
            message_key(*bad)


def test_vendor_groups_never_cross_a_mailbox_boundary():
    def svc(domain, mailbox):
        return {"domain": domain, "mailbox_id": mailbox}

    assert scoped_group_key(svc("paypal.de", 1)) == scoped_group_key(svc("paypal.com", 1))  # same vendor, same mailbox: grouped as today
    assert scoped_group_key(svc("google.com", 1)) == scoped_group_key(svc("gmail.com", 1))
    assert scoped_group_key(svc("paypal.de", 1)) != scoped_group_key(svc("paypal.de", 2))  # same vendor, other mailbox: separate
    assert scoped_group_key(svc("paypal.de", 1)) != scoped_group_key(svc("paypal.com", 2))
    assert scoped_group_key(svc("unknown.example", 1)) != scoped_group_key(svc("unknown.example", 2))
    everything = [svc("paypal.de", 1), svc("paypal.com", 1), svc("paypal.de", 2), svc("paypal.com", 2)]
    mine = scoped_group_key(everything[0])
    assert [s for s in everything if scoped_group_key(s) == mine] == everything[:2]  # "apply to group" reaches only this mailbox


# --- safety: rollback, retry, idempotency ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fail_at", ["mailboxes", "services_rebuilt", "mailbox_columns", "verified"])
def test_a_failure_at_any_step_rolls_everything_back_and_a_retry_succeeds(source, tmp_path, fail_at):
    conn = copy_of(source, tmp_path)
    before = list(conn.iterdump())

    def boom(step):
        if step == fail_at:
            raise RuntimeError("injected failure")

    with pytest.raises(RuntimeError):
        migrate_to_schema8(conn, boom)
    assert list(conn.iterdump()) == before  # exactly the schema-7 database again
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert conn.execute("SELECT name FROM sqlite_master WHERE name IN ('mailboxes', 'services_new')").fetchall() == []
    assert migrate_to_schema8(conn) == "migrated"  # the retry works
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
    assert conn.execute("SELECT COUNT(*) FROM services").fetchone()[0] == len(SERVICES) - 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_failed_rehearsal_changes_nothing(source):
    before = sha(source)

    def boom(step):
        if step == "services_rebuilt":
            raise RuntimeError("injected")

    with pytest.raises(RuntimeError):
        rehearse(source, on_step=boom)
    assert sha(source) == before


def test_running_the_migration_twice_changes_nothing_the_second_time(source, tmp_path):
    conn = copy_of(source, tmp_path)
    assert migrate_to_schema8(conn) == "migrated"
    once = list(conn.iterdump())
    assert migrate_to_schema8(conn) == "already_schema_8"
    assert list(conn.iterdump()) == once


def test_only_schema_7_is_accepted(source, tmp_path):
    conn = copy_of(source, tmp_path)
    conn.execute("PRAGMA user_version = 6")
    before = list(conn.iterdump())
    with pytest.raises(RehearsalError) as e:
        migrate_to_schema8(conn)
    assert e.value.code == "unsupported_schema_version" and list(conn.iterdump()) == before


def test_ids_that_already_contain_the_separator_stop_the_migration_before_anything_changes(source, tmp_path):
    conn = copy_of(source, tmp_path)
    conn.execute("INSERT INTO seen_messages (message_id, version) VALUES ('looks:namespaced', 6)")
    before = list(conn.iterdump())
    with pytest.raises(RehearsalError) as e:
        migrate_to_schema8(conn)
    assert e.value.code == "message_id_contains_separator" and list(conn.iterdump()) == before


# --- compatibility of today's code with a schema-8 database (what M4b must handle) --------------------------------------------------------------
def test_todays_read_paths_work_on_a_migrated_copy_and_return_the_same_decisions(source):
    report = rehearse(source, keep_copy=True)
    fields = ("domain", "migration_status", "notes", "importance_override", "confirmed", "email_count")
    old = [tuple(s[f] for f in fields) for s in Repository(source).list_services(include_dismissed=True)]
    new = [tuple(s[f] for f in fields) for s in Repository(report.copy_path).list_services(include_dismissed=True)]
    assert new == old


def test_todays_plain_inserts_keep_working_and_land_in_the_legacy_mailbox(source):
    report = rehearse(source, keep_copy=True)
    repo = Repository(report.copy_path)
    sid = repo.create_scan("quick", None, 25, False)
    conn = sqlite3.connect(report.copy_path)
    assert conn.execute("SELECT mailbox_id FROM scans WHERE id=?", (sid,)).fetchone() == (1,)  # the trigger filled it
    repo.add_manual_service("added.example", "Added")
    assert conn.execute("SELECT mailbox_id FROM services WHERE domain='added.example'").fetchone() == (1,)


def test_the_one_statement_that_must_change_in_m4b_is_documented_by_this_test(source):
    """`save_findings` upserts services with ON CONFLICT(domain). On schema 8 the uniqueness is (mailbox_id, domain), so SQLite
    refuses that conflict target. M4b must change it (and the domain lookups) to be mailbox-aware. This test records the fact."""
    conn = sqlite3.connect(rehearse(source, keep_copy=True).copy_path)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO services (domain, service_name, source, created_at, updated_at) VALUES ('google.com', 'G', 'scan', 't', 't') "
                     "ON CONFLICT(domain) DO NOTHING")
    conn.execute("INSERT INTO services (mailbox_id, domain, service_name, source, created_at, updated_at) VALUES (1, 'google.com', 'G', 'scan', 't', 't') "
                 "ON CONFLICT(mailbox_id, domain) DO NOTHING")  # the mailbox-aware form works


# --- reconciliation of a later verified account id ----------------------------------------------------------------------------------------------------
@pytest.fixture
def migrated(source, tmp_path):
    conn = copy_of(source, tmp_path)
    migrate_to_schema8(conn)
    return conn


def test_a_verified_id_for_the_legacy_mailbox_is_proposed_never_applied_automatically(migrated):
    plan = plan_reconciliation(migrated, "gmail", "native-123", "me@example.org")
    assert plan.decision is Decision.ADOPT_CANDIDATE and plan.mailbox_id == 1 and plan.needs_confirmation
    assert migrated.execute("SELECT native_account_id FROM mailboxes WHERE id=1").fetchone() == (None,)  # planning changed nothing
    confirm_adoption(migrated, 1, "native-123", "me@example.org")  # only after the user confirmed
    assert plan_reconciliation(migrated, "gmail", "native-123", "ME@example.org").decision is Decision.SAME_MAILBOX
    confirm_adoption(migrated, 1, "native-123")  # idempotent
    assert migrated.execute("SELECT COUNT(*) FROM mailboxes").fetchone() == (1,)  # no duplicate mailbox was ever created


def test_a_different_account_becomes_a_new_mailbox_and_a_verified_identity_is_never_rewritten_or_duplicated(migrated):
    confirm_adoption(migrated, 1, "native-123", "me@example.org")
    other = plan_reconciliation(migrated, "gmail", "native-999", "someone-else@example.org")
    assert other.decision is Decision.NEW_MAILBOX and other.mailbox_id is None
    migrated.execute("INSERT INTO mailboxes (id, provider, mailbox_key, created_at, updated_at) VALUES (2, 'gmail', 'second', 't', 't')")
    with pytest.raises(RehearsalError) as e:
        confirm_adoption(migrated, 2, "native-123")  # that account already is mailbox 1: adopting it again would duplicate it
    assert e.value.code == "native_id_in_use"
    with pytest.raises(RehearsalError) as e:
        confirm_adoption(migrated, 1, "native-777")  # a verified identity is not rewritten
    assert e.value.code == "mailbox_already_verified"
    with pytest.raises(sqlite3.IntegrityError):  # and the database itself refuses a second mailbox with the same verified id
        migrated.execute("INSERT INTO mailboxes (provider, mailbox_key, native_account_id, created_at, updated_at) "
                         "VALUES ('gmail', 'x', 'native-123', 't', 't')")


def test_ambiguity_is_never_resolved_by_guessing(migrated):
    migrated.execute("INSERT INTO mailboxes (id, provider, mailbox_key, created_at, updated_at) VALUES (2, 'gmail', 'second', 't', 't')")
    plan = plan_reconciliation(migrated, "gmail", "native-1", None)
    assert plan.decision is Decision.NEW_MAILBOX and set(plan.candidates) == {1, 2} and not plan.needs_confirmation
    migrated.execute("UPDATE mailboxes SET display_address='a@example.org' WHERE id=1")
    migrated.execute("UPDATE mailboxes SET display_address='c@example.org' WHERE id=2")
    assert plan_reconciliation(migrated, "gmail", "native-1", "b@example.org").decision is Decision.NEW_MAILBOX  # other address: no match
    assert plan_reconciliation(migrated, "gmail", "native-1", "A@Example.org").mailbox_id == 1  # same address (any case): only a candidate
    assert plan_reconciliation(migrated, "outlook", "native-1", "a@example.org").decision is Decision.NEW_MAILBOX  # other provider: never
    assert len(rows(migrated, "SELECT * FROM mailboxes")) == 2


def test_compare_flags_real_differences():
    cols = {c: "x" for c in schema8._SERVICE_COLUMNS}
    before = {"services": [{"id": 1, **cols}]}
    after = {"services": [{"id": 1, **cols, "mailbox_id": 1}], "mailboxes": [{"mailbox_key": "default"}]}
    assert compare(before, after) == []
    after["services"][0]["notes"] = "changed"
    assert compare(before, after) == ["services: existing columns changed"]
    after["services"][0].update(notes="x", mailbox_id=2)
    assert "services: not every row assigned to the legacy mailbox" in compare(before, after)
