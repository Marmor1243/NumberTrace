"""M4b: the production schema 8 migration and the gate that keeps it OFF for normal use. Synthetic, disposable databases only; the
real data folder is never read, created or modified (the gate tests only assert that a path inside it is REFUSED)."""

import hashlib
import sqlite3
from pathlib import Path

import pytest

from app import db as dbmod
from app import db_schema8
from app.config import BACKEND_DIR
from app.db import LATEST_VERSION, SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE, Schema8NotAuthorized, init_db
from app.rehearsal.schema8 import _dump, compare
from tests.conftest import make_app
from tests.m2_scenarios import fake_google
from tests.schema7_fixture import FINDING_ROWS, SERVICES, build_schema7


@pytest.fixture
def optin(monkeypatch):
    monkeypatch.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def dump_of(path: Path) -> dict:
    conn = sqlite3.connect(path)
    try:
        return _dump(conn)
    finally:
        conn.close()


@pytest.fixture
def v7(tmp_path) -> Path:
    path = tmp_path / "work" / "numbertrace.db"
    path.parent.mkdir()
    build_schema7(path)
    return path


# --- the gate: normal startup can never reach schema 8 ----------------------------------------------------------------------------
def test_production_still_targets_schema_7():
    assert LATEST_VERSION == 7 and dbmod.SCHEMA8_VERSION == 8


def test_normal_startup_leaves_a_schema_7_database_alone_even_when_the_opt_in_is_set(settings, optin):
    settings.data_dir.mkdir(parents=True)
    build_schema7(settings.db_path)
    before = sha(settings.db_path)
    app, client = make_app(settings, fake_google)  # create_app -> init_db(path): the default target, 7
    assert client.get("/api/health").json()["schema_version"] == 7
    assert sha(settings.db_path) == before and version(settings.db_path) == 7
    assert not list(settings.data_dir.glob("*.bak*"))
    assert "mailbox_id" not in {r[1] for r in sqlite3.connect(settings.db_path).execute("PRAGMA table_info(services)")}


def test_a_fresh_installation_also_stays_at_schema_7(settings, optin):
    app, client = make_app(settings, fake_google)
    assert version(settings.db_path) == 7 and client.get("/api/health").json()["schema_version"] == 7


def test_no_application_code_requests_schema_8():
    """No call to init_db in the application passes a target version: only tests and the opt-in tooling ever do."""
    import ast
    app_dir = Path(dbmod.__file__).parent
    offenders = []
    for path in app_dir.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "init_db"                     and any(k.arg == "target_version" for k in node.keywords):
                offenders.append(str(path.relative_to(app_dir)))
    assert offenders == []


def test_without_the_opt_in_schema_8_is_refused_and_nothing_is_created(tmp_path, monkeypatch):
    monkeypatch.delenv(SCHEMA8_GATE_ENV, raising=False)
    path = tmp_path / "x" / "numbertrace.db"
    with pytest.raises(Schema8NotAuthorized) as e:
        init_db(path, target_version=8)
    assert e.value.code == "schema8_not_enabled" and not path.parent.exists()
    monkeypatch.setenv(SCHEMA8_GATE_ENV, "1")  # a casual value is not the opt-in
    with pytest.raises(Schema8NotAuthorized):
        init_db(path, target_version=8)
    assert not path.parent.exists()


def test_a_database_inside_the_real_data_folder_is_refused_even_with_the_opt_in(optin):
    real = BACKEND_DIR / ".data" / "gate-test.db"  # never created: the gate refuses before touching the file system
    with pytest.raises(Schema8NotAuthorized) as e:
        init_db(real, target_version=8)
    assert e.value.code == "real_data_folder_refused" and not real.exists()


def test_the_configured_data_folder_is_refused_too(tmp_path, monkeypatch, optin):
    monkeypatch.setattr(dbmod, "_real_data_folders", lambda: [(tmp_path / "configured-real").resolve()])
    with pytest.raises(Schema8NotAuthorized):
        init_db(tmp_path / "configured-real" / "sub" / "n.db", target_version=8)
    init_db(tmp_path / "disposable" / "n.db", target_version=8)  # anywhere else is fine
    assert version(tmp_path / "disposable" / "n.db") == 8


def test_unsupported_target_versions_are_rejected(tmp_path, optin):
    for bad in (6, 9, 0):
        with pytest.raises(ValueError):
            init_db(tmp_path / "n.db", target_version=bad)


# --- fresh and existing installations ----------------------------------------------------------------------------------------------------
def test_a_fresh_database_opted_in_to_schema_8_gets_the_legacy_mailbox_and_is_idempotent(tmp_path, optin):
    path = tmp_path / "fresh.db"
    init_db(path, target_version=8)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
    assert conn.execute("SELECT id, provider, mailbox_key, legacy FROM mailboxes").fetchall() == [(1, "gmail", "default", 1)]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == [] and conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
    before = sha(path)
    init_db(path, target_version=8)
    init_db(path)  # the default target never downgrades or touches a schema-8 database
    assert sha(path) == before


def test_an_existing_installation_migrates_with_a_restore_point_and_loses_nothing(v7, optin):
    original_bytes = v7.read_bytes()
    before = dump_of(v7)
    init_db(v7, target_version=8)
    assert version(v7) == 8
    assert v7.with_name(v7.name + ".bak-v7").read_bytes() == original_bytes  # the restore point is the exact schema-7 file
    after = dump_of(v7)
    assert compare(before, after) == []
    conn = sqlite3.connect(v7)
    assert {r[0] for r in conn.execute("SELECT message_id FROM findings")} == {row[0] for row in FINDING_ROWS}  # Gmail ids unchanged
    assert conn.execute("SELECT COUNT(*) FROM services").fetchone()[0] == len(SERVICES) - 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    (idx_sql,) = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='services'").fetchone()
    assert "UNIQUE (mailbox_id, domain)" in idx_sql and "UNIQUE (domain)" not in idx_sql  # uniqueness is per mailbox now


def test_the_migration_keeps_ids_dismissed_services_and_the_autoincrement_counter(v7, optin):
    init_db(v7, target_version=8)
    conn = sqlite3.connect(v7)
    assert dict(conn.execute("SELECT id, dismissed FROM services")) == {sid: dismissed for sid, *_r, dismissed, _o, _c in
                                                                         [(s[0], 0, 0, s[6], 0, 0) for s in SERVICES if s[0] != 10]}
    cur = conn.execute("INSERT INTO services (domain, service_name, created_at, updated_at) VALUES ('later.example', 'Later', 't', 't')")
    assert cur.lastrowid == 11  # id 10 belonged to a deleted service and is never reused


def test_running_the_opt_in_twice_changes_nothing(v7, optin):
    init_db(v7, target_version=8)
    again = sha(v7)
    init_db(v7, target_version=8)
    assert sha(v7) == again


# --- rollback and retry ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fail_at", ["mailboxes", "services_rebuilt", "mailbox_columns", "verified"])
def test_a_failure_rolls_the_real_migration_back_completely_and_a_retry_succeeds(v7, optin, monkeypatch, fail_at):
    before_bytes, before = v7.read_bytes(), dump_of(v7)
    real = list(dbmod.FUTURE_MIGRATIONS)

    def failing(conn):
        db_schema8.check_preconditions(conn)

        def boom(step):
            if step == fail_at:
                raise RuntimeError("injected failure")

        db_schema8.apply_schema8(conn, boom)

    monkeypatch.setattr(dbmod, "FUTURE_MIGRATIONS", [failing])
    with pytest.raises(RuntimeError):
        init_db(v7, target_version=8)
    assert version(v7) == 7 and dump_of(v7) == before  # exactly the schema-7 database again
    assert v7.with_name(v7.name + ".bak-v7").read_bytes() == before_bytes
    monkeypatch.setattr(dbmod, "FUTURE_MIGRATIONS", real)
    init_db(v7, target_version=8)  # retry
    assert version(v7) == 8 and compare(before, dump_of(v7)) == []


# --- unsafe or inconsistent databases are refused before anything changes -----------------------------------------------------------------------
def _add_mailboxes_table(c):
    c.execute("CREATE TABLE mailboxes (id INTEGER)")


def _scans_already_have_mailbox(c):
    c.execute("ALTER TABLE scans ADD COLUMN mailbox_id INTEGER")


def _missing_table(c):
    c.execute("DROP TABLE seen_messages")


def _missing_column(c):
    c.execute("ALTER TABLE services DROP COLUMN confirmed")


def _scan_in_progress(c):
    from datetime import UTC, datetime
    now = datetime.now(UTC).isoformat(timespec="seconds")
    c.execute("INSERT INTO scans (status, started_at, sample_size, heartbeat_at) VALUES ('running', ?, 25, ?)", (now, now))


def _namespaced_id(c):
    c.execute("INSERT INTO message_failures (message_id, stage, code, attempts, updated_at) VALUES ('already:namespaced', 'full', 'x', 1, 't')")


@pytest.mark.parametrize("damage, code", [
    (_add_mailboxes_table, "inconsistent_state"), (_scans_already_have_mailbox, "inconsistent_state"),
    (_missing_table, "unexpected_schema"), (_missing_column, "unexpected_schema"),
    (_scan_in_progress, "scan_running"), (_namespaced_id, "message_id_contains_separator"),
])
def test_unsafe_or_inconsistent_databases_are_refused_and_left_untouched(v7, optin, damage, code):
    conn = sqlite3.connect(v7)
    damage(conn)
    conn.commit()
    conn.close()
    before = dump_of(v7)
    with pytest.raises(db_schema8.Schema8Error) as e:
        init_db(v7, target_version=8)
    assert e.value.code == code and version(v7) == 7 and dump_of(v7) == before
    assert not {r[0] for r in sqlite3.connect(v7).execute("SELECT name FROM sqlite_master WHERE name='services_new'")}


def test_a_stale_running_scan_from_a_crashed_app_does_not_block_the_migration(v7, optin):
    conn = sqlite3.connect(v7)
    conn.execute("INSERT INTO scans (status, started_at, sample_size, heartbeat_at) VALUES ('running', '2026-01-01T00:00:00+00:00', 25, '2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()
    init_db(v7, target_version=8)
    assert version(v7) == 8


def test_a_database_that_is_not_a_database_fails_loudly_and_is_not_changed(tmp_path, optin):
    path = tmp_path / "broken.db"
    path.write_bytes(b"not a database" * 50)
    before = sha(path)
    with pytest.raises(sqlite3.DatabaseError):
        init_db(path, target_version=8)
    assert sha(path) == before


def test_foreign_keys_must_be_off_for_the_rebuild(v7):
    conn = sqlite3.connect(v7, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    with pytest.raises(db_schema8.Schema8Error) as e:
        db_schema8.check_preconditions(conn)
    assert e.value.code == "foreign_keys_must_be_off"
