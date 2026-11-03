"""M4c: the controlled schema 7 -> 8 migration process: preflight, rehearsal from a backup, one-time activation, post-migration checks.

Synthetic data and temporary folders only. The real data folder, real backups, real tokens and real Gmail are never touched; tests that need
a "production path" fake it by pointing the production-path detector at a temporary folder."""

import ast
import hashlib
import json
import os
import socket
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import db as dbmod
from app.backup import create_backup, verify_backup
from app.db import SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE, init_db
from app.schema_migration import __main__ as cli_module
from app.schema_migration import activate, common, preflight, verify
from app.schema_migration.activate import NotAuthorized, apply_migration
from app.schema_migration.common import PRODUCTION_PHRASE
from app.schema_migration.preflight import run_preflight
from app.schema_migration.verify import verify_migrated
from app.schema_migration.workflow import rehearse_backup
from tests.conftest import make_app
from tests.m2_scenarios import fake_google
from tests.schema7_fixture import SERVICES, build_schema7

TOKENS = b"\x01SYNTHETIC-ENCRYPTED-TOKEN" + bytes(range(60))
PHONE = b"\x02SYNTHETIC-ENCRYPTED-PHONE" + bytes(range(60, 120))
NOW = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)
SENSITIVE = ("google.com", "paypal", "sparkasse", "whatsapp", "check the app first", "no access to the old SIM", "Subject of", "SYNTHETIC")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    build_schema7(data / "numbertrace.db")
    (data / "tokens.bin").write_bytes(TOKENS)
    (data / "phone.bin").write_bytes(PHONE)
    backups = tmp_path / "backups"
    made = create_backup(data, backups, now=NOW)
    return SimpleNamespace(data=data, db=data / "numbertrace.db", backup=made.path, backups=backups, state=tmp_path / ".nt", port=free_port(), tmp=tmp_path)


def pre(env, **kw):
    return run_preflight(env.data, env.backup, port=env.port, state_dir=env.state, stability_seconds=0, **kw)


def apply(env, plan, **kw):
    return apply_migration(env.data, env.backup, plan, port=env.port, state_dir=env.state, stability_seconds=0, **kw)


def failed(result) -> set:
    report = result.report if hasattr(result, "report") else result
    return {c.name for c in report.checks if not c.ok and not c.warning}


def version(db: Path) -> int:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def retake_backup(env):
    """A fresh backup of the CURRENT state (what a user does after changing something)."""
    env.backup = create_backup(env.data, env.backups, now=datetime.now(UTC)).path


def as_production(monkeypatch, folder: Path):
    monkeypatch.setattr(common, "_real_data_folders", lambda: [folder.resolve()])


# =====================================================================================================================================
# Preflight
# =====================================================================================================================================
def test_the_preflight_passes_on_a_healthy_stopped_installation_with_a_verified_backup_and_changes_nothing(env):
    before = tree(env.data)
    result = pre(env)
    assert result.ok and failed(result) == set() and len(result.plan_id) == 16
    names = {c.name for c in result.report.checks}
    assert {"application_stopped_port", "application_stopped_launcher", "no_pending_journal", "no_write_activity", "integrity", "schema_version", "foreign_keys",
            "migration_constraints", "free_space", "backup_verified", "backup_matches_database", "backup_matches_encrypted_files"} <= names
    assert tree(env.data) == before  # nothing written, created or deleted in the data folder
    assert not [p for p in env.data.iterdir() if p.name not in ("numbertrace.db", "tokens.bin", "phone.bin")]
    text = json.dumps(result.report.public())
    assert not [s for s in SENSITIVE if s in text]  # no domain, note or content in the output


def test_the_plan_code_is_bound_to_the_exact_state_and_changes_with_it(env):
    first = pre(env).plan_id
    assert pre(env).plan_id == first  # stable for the same state
    conn = sqlite3.connect(env.db)
    conn.execute("INSERT INTO settings (key, value) VALUES ('x', '1')")
    conn.commit()
    conn.close()
    retake_backup(env)
    assert pre(env).plan_id != first


def test_the_real_data_folder_is_not_even_read_without_the_production_flag(env, monkeypatch):
    as_production(monkeypatch, env.data)
    monkeypatch.setattr(common, "open_readonly", lambda p: (_ for _ in ()).throw(AssertionError("the database must not be opened")))
    result = pre(env)
    assert not result.ok and failed(result) == {"production_path"} and "--production" in result.report.checks[0].fix
    monkeypatch.undo()
    as_production(monkeypatch, env.data)
    assert pre(env, production=True).ok  # with the explicit flag the same checks run


@pytest.mark.parametrize("case", ["missing", "no_manifest", "partial", "tampered_file", "tampered_database", "missing_file"])
def test_a_missing_or_invalid_backup_is_never_accepted(env, case):
    if case == "missing":
        env.backup = env.tmp / "nowhere"
    elif case == "no_manifest":
        (env.backup / "manifest.json").unlink()
    elif case == "partial":
        env.backup = env.backup.rename(env.backup.with_name(env.backup.name + ".partial"))
    elif case == "tampered_file":
        (env.backup / "tokens.bin").write_bytes(b"tampered")
    elif case == "tampered_database":
        raw = (env.backup / "numbertrace.db").read_bytes()
        (env.backup / "numbertrace.db").write_bytes(raw[:-40] + b"x" * 40)
    else:
        (env.backup / "phone.bin").unlink()
    result = pre(env)
    assert not result.ok and result.plan_id is None
    assert failed(result) & {"backup_present", "backup_verified"}
    assert all(c.fix for c in result.report.checks if not c.ok)  # every failure says what to do


def test_a_file_that_merely_exists_is_not_a_verified_backup(env):
    fake = env.tmp / "backups" / "numbertrace-backup-fake"
    fake.mkdir()
    (fake / "numbertrace.db").write_bytes((env.db).read_bytes())
    (fake / "manifest.json").write_text(json.dumps({"format": 1, "complete": True}))
    env.backup = fake
    assert "backup_verified" in failed(pre(env))


def test_an_outdated_backup_of_the_database_or_of_the_encrypted_files_is_rejected(env):
    conn = sqlite3.connect(env.db)
    conn.execute("UPDATE services SET notes = 'changed after the backup' WHERE id = 3")
    conn.commit()
    conn.close()
    assert "backup_matches_database" in failed(pre(env))
    retake_backup(env)
    assert pre(env).ok
    (env.data / "tokens.bin").write_bytes(b"\x01REFRESHED" + bytes(range(50)))  # the app refreshed its token after the backup
    assert "backup_matches_encrypted_files" in failed(pre(env))


def test_backups_inside_the_data_folder_or_a_git_work_tree_are_refused(env):
    inside = env.data / "backups-here"
    inside.mkdir()
    moved = Path(env.backup).rename(inside / env.backup.name)
    env.backup = moved
    assert "backup_location" in failed(pre(env))
    repo_backup = env.tmp / "repo" / "backups"
    (env.tmp / "repo" / ".git").mkdir(parents=True)
    env.backup = Path(moved).rename(env.tmp / "repo" / "moved-backup")
    assert "backup_location" in failed(pre(env))


@pytest.mark.parametrize("other", [8, 6])
def test_only_a_schema_7_database_passes(env, other, monkeypatch):
    if other == 8:
        monkeypatch.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)
        init_db(env.db, target_version=8)
    else:
        conn = sqlite3.connect(env.db)
        conn.execute("PRAGMA user_version = 6")
        conn.close()
    result = pre(env)
    assert "schema_version" in failed(result) and not result.ok


def test_a_corrupted_source_is_refused(env):
    env.db.write_bytes(b"this is not a database" * 200)
    result = pre(env)
    assert not result.ok and failed(result) & {"database_readable", "integrity"} and result.plan_id is None


def test_foreign_key_violations_block_the_migration(env):
    conn = sqlite3.connect(env.db)
    conn.execute("INSERT INTO findings (message_id, service_id, version, kind, level, rule, subject) VALUES ('orph0001', 4242, 6, 'security', 'exact', 'x', 's')")
    conn.commit()
    conn.close()
    retake_backup(env)  # a faithful backup of the damaged state still must not lead to a migration
    result = pre(env)
    assert "foreign_keys" in failed(result) and "Do not migrate" in next(c.fix for c in result.report.checks if c.name == "foreign_keys")


def test_a_running_application_is_detected_by_its_port_its_launcher_record_and_leftover_journals(env):
    with socket.socket() as listener:  # (a) something is listening on the NumberTrace port
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        busy = run_preflight(env.data, env.backup, port=listener.getsockname()[1], state_dir=env.state, stability_seconds=0)
        assert "application_stopped_port" in failed(busy) and "nt stop" in next(c.fix for c in busy.report.checks if c.name == "application_stopped_port")
    env.state.mkdir()
    (env.state / "state.json").write_text(json.dumps({"backend": {"pid": os.getpid(), "listenPid": 0}}))  # (b) nt recorded a live server
    assert "application_stopped_launcher" in failed(pre(env))
    (env.state / "state.json").write_text(json.dumps({"backend": {"pid": 2_000_000_000, "listenPid": 0}}))  # a dead one is fine
    assert "application_stopped_launcher" not in failed(pre(env))
    journal = env.data / "numbertrace.db-journal"
    journal.write_bytes(b"x")  # (c) an unfinished write
    result = pre(env)
    assert "no_pending_journal" in failed(result) and "nt start" in next(c.fix for c in result.report.checks if c.name == "no_pending_journal")


def test_write_activity_during_the_check_is_detected(env, monkeypatch):
    def touch(seconds):
        with open(env.db, "ab") as fh:
            fh.write(b"\0")  # something appended to the file while we were watching

    monkeypatch.setattr(preflight.time, "sleep", touch)
    assert "no_write_activity" in failed(pre(env))


def test_an_active_scan_blocks_the_migration(env):
    conn = sqlite3.connect(env.db)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    conn.execute("INSERT INTO scans (status, started_at, sample_size, heartbeat_at) VALUES ('running', ?, 25, ?)", (now, now))
    conn.commit()
    conn.close()  # (the backup tool itself refuses to back up during a scan, so the existing backup is simply older)
    result = pre(env)
    constraint = next(c for c in result.report.checks if c.name == "migration_constraints")
    assert not result.ok and not constraint.ok and "scan_running" in constraint.message and "nt stop" in constraint.fix


def test_too_little_free_space_or_an_unwritable_folder_blocks_the_migration(env, monkeypatch):
    monkeypatch.setattr(preflight, "_free_bytes", lambda path: 1024)
    result = pre(env)
    assert "free_space" in failed(result) and "Free up disk space" in next(c.fix for c in result.report.checks if c.name == "free_space")
    monkeypatch.undo()
    monkeypatch.setattr(preflight.os, "access", lambda *a, **k: False)
    assert "data_dir_writable" in failed(pre(env))


# =====================================================================================================================================
# Rehearsal from a verified backup
# =====================================================================================================================================
def test_the_rehearsal_reads_only_the_verified_backup_and_writes_a_privacy_safe_report(env):
    report_path = env.tmp / "reports" / "rehearsal.json"
    live_before, backup_before = tree(env.data), tree(env.backup)
    report = rehearse_backup(env.backup, report_path)
    assert report.ok and report_path.is_file()
    assert tree(env.data) == live_before and tree(env.backup) == backup_before  # neither the live data nor the backup was modified
    assert verify_backup(env.backup).ok
    names = {c.name for c in report.checks}
    assert {"rollback_drill_mailboxes", "rollback_drill_services_rebuilt", "rollback_drill_mailbox_columns", "rollback_drill_verified", "backup_unchanged"} <= names
    text = report_path.read_text(encoding="utf-8")
    assert not [s for s in SENSITIVE if s in text] and json.loads(text)["rehearsal"]["tables_after"]["mailboxes"] == 1


def test_the_rehearsal_refuses_unsafe_inputs_and_outputs_and_writes_nothing(env, monkeypatch):
    existing = env.tmp / "exists.json"
    existing.write_text("precious")
    assert "report_location" in failed(rehearse_backup(env.backup, existing)) and existing.read_text() == "precious"
    (env.tmp / "repo" / ".git").mkdir(parents=True)
    assert "report_location" in failed(rehearse_backup(env.backup, env.tmp / "repo" / "report.json"))
    assert "report_location" in failed(rehearse_backup(env.backup, env.backup / "report.json"))
    (env.backup / "tokens.bin").write_bytes(b"tampered")
    target = env.tmp / "never.json"
    assert "backup_verified" in failed(rehearse_backup(env.backup, target)) and not target.exists()
    as_production(monkeypatch, env.backups)
    assert "backup_location" in failed(rehearse_backup(env.backup, env.tmp / "also-never.json"))


def test_a_schema_8_backup_is_not_rehearsed(env, monkeypatch):
    monkeypatch.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)
    init_db(env.db, target_version=8)
    retake_backup(env)
    assert "backup_schema" in failed(rehearse_backup(env.backup, env.tmp / "r.json"))


# =====================================================================================================================================
# Activation
# =====================================================================================================================================
def test_the_full_process_migrates_verifies_and_leaves_a_restoration_path(env):
    plan = pre(env).plan_id
    tokens_before, phone_before = sha(env.data / "tokens.bin"), sha(env.data / "phone.bin")
    backup_before = tree(env.backup)
    result = apply(env, plan)
    assert result.outcome == "migrated_verified" and result.report.ok
    assert version(env.db) == 8
    assert sha(env.data / "tokens.bin") == tokens_before and sha(env.data / "phone.bin") == phone_before  # credentials untouched
    assert tree(env.backup) == backup_before and verify_backup(env.backup).ok  # the backup is untouched and still verified
    assert not [p for p in env.data.iterdir() if p.name not in ("numbertrace.db", "tokens.bin", "phone.bin")]  # nothing else in the data folder
    assert result.audit_path.parent == env.backups and result.audit_path.is_file()  # the audit record lives with the backups
    audit = result.audit_path.read_text(encoding="utf-8")
    assert not [s for s in SENSITIVE if s in audit] and json.loads(audit)["outcome"] == "migrated_verified"
    checks = {c.name for c in result.report.checks}
    assert {"service_ids_preserved", "decisions_and_data_preserved", "legacy_mailbox", "foreign_keys"} <= checks


def test_the_migrated_database_equals_the_backup_apart_from_the_mailbox_structure(env):
    result = apply(env, pre(env).plan_id)
    assert result.outcome == "migrated_verified"
    conn, orig = sqlite3.connect(env.db), sqlite3.connect(env.backup / "numbertrace.db")
    assert [r[0] for r in conn.execute("SELECT id FROM services ORDER BY id")] == [r[0] for r in orig.execute("SELECT id FROM services ORDER BY id")]
    cols = "id, domain, service_name, source, migration_status, notes, dismissed, created_at, updated_at, importance_override, confirmed"
    assert conn.execute(f"SELECT {cols} FROM services ORDER BY id").fetchall() == orig.execute(f"SELECT {cols} FROM services ORDER BY id").fetchall()
    assert conn.execute("SELECT COUNT(*) FROM mailboxes").fetchone() == (1,) and len(SERVICES) - 1 == conn.execute("SELECT COUNT(*) FROM services").fetchone()[0]


def test_a_wrong_or_stale_plan_code_is_refused_and_the_database_is_untouched(env):
    before = sha(env.db)
    assert apply(env, "0000000000000000").outcome == "refused" and sha(env.db) == before
    plan = pre(env).plan_id
    conn = sqlite3.connect(env.db)
    conn.execute("INSERT INTO settings (key, value) VALUES ('later', '1')")
    conn.commit()
    conn.close()
    changed = sha(env.db)
    result = apply(env, plan)  # the state changed after the preflight and the backup
    assert result.outcome == "refused" and "backup_matches_database" in failed(result) and sha(env.db) == changed and version(env.db) == 7


def test_a_change_between_the_preflight_and_the_lock_is_caught_under_the_lock(env, monkeypatch):
    real = activate.run_preflight

    def preflight_then_someone_writes(*args, **kwargs):
        result = real(*args, **kwargs)
        conn = sqlite3.connect(env.db)
        conn.execute("INSERT INTO settings (key, value) VALUES ('race', '1')")
        conn.commit()
        conn.close()
        return result

    monkeypatch.setattr(activate, "run_preflight", preflight_then_someone_writes)
    result = apply(env, pre(env).plan_id)
    assert result.outcome == "rolled_back" and version(env.db) == 7
    conn = sqlite3.connect(env.db)
    assert "mailboxes" not in {r[0] for r in conn.execute("SELECT name FROM sqlite_master")} and conn.execute("SELECT COUNT(*) FROM settings WHERE key='race'").fetchone()[0] == 1


def test_an_exclusive_lock_that_cannot_be_taken_stops_the_migration(env):
    plan = pre(env).plan_id
    holder = sqlite3.connect(env.db, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # something else is writing right now
    try:
        result = apply_migration(env.data, env.backup, plan, port=env.port, state_dir=env.state, stability_seconds=0)
        assert result.outcome == "refused" and "exclusive_lock" in failed(result)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert version(env.db) == 7


@pytest.mark.parametrize("fail_at", ["mailboxes", "services_rebuilt", "mailbox_columns", "verified"])
def test_an_interrupted_migration_rolls_back_completely_and_a_retry_succeeds(env, fail_at):
    plan = pre(env).plan_id
    before = sha(env.db)

    def boom(step):
        if step == fail_at:
            raise RuntimeError("injected")

    result = apply(env, plan, on_step=boom)
    assert result.outcome == "rolled_back" and sha(env.db) == before and version(env.db) == 7
    assert json.loads(result.audit_path.read_text())["outcome"] == "rolled_back"
    assert verify_backup(env.backup).ok
    assert apply(env, pre(env).plan_id).outcome == "migrated_verified"  # the same backup still applies: nothing was consumed


@pytest.mark.parametrize("signal", [KeyboardInterrupt, SystemExit])
def test_a_hard_interruption_also_rolls_back(env, signal):
    plan = pre(env).plan_id
    before = sha(env.db)

    def interrupt(step):
        if step == "services_rebuilt":
            raise signal()

    with pytest.raises(signal):  # an interruption is never swallowed ...
        apply(env, plan, on_step=interrupt)
    assert sha(env.db) == before and version(env.db) == 7  # ... and it always rolls the transaction back first


def test_repeating_the_migration_is_refused_and_changes_nothing(env):
    plan = pre(env).plan_id
    assert apply(env, plan).outcome == "migrated_verified"
    after = sha(env.db)
    again = apply(env, plan)
    assert again.outcome == "refused" and "schema_version" in failed(again) and sha(env.db) == after


def test_insufficient_space_or_a_running_application_refuses_the_activation(env, monkeypatch):
    plan = pre(env).plan_id
    before = sha(env.db)
    monkeypatch.setattr(preflight, "_free_bytes", lambda path: 10)
    assert apply(env, plan).outcome == "refused" and sha(env.db) == before
    monkeypatch.undo()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        busy = apply_migration(env.data, env.backup, plan, port=listener.getsockname()[1], state_dir=env.state, stability_seconds=0)
        assert busy.outcome == "refused" and "application_stopped_port" in failed(busy)
    assert sha(env.db) == before


def test_an_active_scan_refuses_the_activation(env):
    conn = sqlite3.connect(env.db)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    conn.execute("INSERT INTO scans (status, started_at, sample_size, heartbeat_at) VALUES ('running', ?, 25, ?)", (now, now))
    conn.commit()
    conn.close()
    before = sha(env.db)
    result = apply(env, "0" * 16)
    assert result.outcome == "refused" and "migration_constraints" in failed(result) and sha(env.db) == before


# --- authorization of the real data folder -----------------------------------------------------------------------------------------------
def test_the_real_data_folder_needs_the_production_flag_and_the_typed_phrase(env, monkeypatch):
    as_production(monkeypatch, env.data)
    plan = None
    monkeypatch.setattr(common, "open_readonly", lambda p: (_ for _ in ()).throw(AssertionError("nothing may be read before authorization")))
    for kwargs in ({}, {"production": True}, {"confirmation": PRODUCTION_PHRASE}, {"production": True, "confirmation": "yes"}):
        with pytest.raises(NotAuthorized) as e:
            apply(env, "0" * 16, **kwargs)
        assert e.value.code == "production_not_authorized"
    monkeypatch.undo()
    as_production(monkeypatch, env.data)
    plan = pre(env, production=True).plan_id
    assert apply(env, plan, production=True, confirmation=PRODUCTION_PHRASE).outcome == "migrated_verified"


def test_a_leftover_test_variable_cannot_trigger_or_bypass_anything(env, monkeypatch):
    monkeypatch.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)
    before = sha(env.db)
    assert apply(env, "0" * 16).outcome == "refused"  # the variable does not replace the plan code
    assert sha(env.db) == before
    as_production(monkeypatch, env.data)
    with pytest.raises(NotAuthorized):
        apply(env, "0" * 16)  # nor the production authorization
    for path in Path(activate.__file__).parent.glob("*.py"):  # no module of the migration package reads the environment or imports the opt-in
        tree_ = ast.parse(path.read_text(encoding="utf-8"))
        reads = [n for n in ast.walk(tree_) if (isinstance(n, ast.Attribute) and n.attr in ("environ", "getenv")) or (isinstance(n, ast.Name) and n.id in ("SCHEMA8_GATE_ENV", "SCHEMA8_GATE_VALUE"))]
        imports = [a.name for n in ast.walk(tree_) if isinstance(n, ast.ImportFrom) for a in n.names if a.name in ("SCHEMA8_GATE_ENV", "SCHEMA8_GATE_VALUE", "_authorize_schema8")]
        assert reads == [] and imports == [], path.name


def test_normal_startup_never_migrates_even_with_the_variable_set_and_the_tools_present(tmp_path, settings, monkeypatch):
    monkeypatch.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)
    settings.data_dir.mkdir(parents=True)
    build_schema7(settings.db_path)
    before = sha(settings.db_path)
    app, client = make_app(settings, fake_google)
    client.get("/api/health")
    client.get("/api/accounts")
    assert sha(settings.db_path) == before and version(settings.db_path) == 7


def test_nothing_in_the_application_or_the_launcher_can_start_the_migration():
    root = Path(dbmod.__file__).parents[2]
    app_dir = root / "backend" / "app"
    importers = []
    for path in app_dir.rglob("*.py"):
        if "schema_migration" in path.parts or "rehearsal" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            if any(n.startswith("app.schema_migration") or n.startswith("app.rehearsal") for n in names):
                importers.append(str(path.relative_to(app_dir)))
    assert importers == []
    for script in [*(root / "scripts").glob("nt.ps1"), root / "bin" / "nt.cmd", root / "nt.cmd"]:
        text = script.read_text(encoding="utf-8")
        assert "schema_migration" not in text and "rehearsal" not in text and "schema8" not in text.lower(), script.name


def test_the_new_package_never_deletes_or_overwrites_anything():
    package = Path(activate.__file__).parent
    for path in package.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for forbidden in (".unlink(", "rmtree(", "os.remove(", "shutil.move(", "os.rename(", "os.replace("):
            assert forbidden not in source, f"{path.name} uses {forbidden}"


# =====================================================================================================================================
# Post-migration verification
# =====================================================================================================================================
@pytest.fixture
def migrated(env):
    assert apply(env, pre(env).plan_id).outcome == "migrated_verified"
    return env


def test_verification_of_a_good_migration_passes_including_the_application_smoke_test(migrated):
    before = sha(migrated.db)
    report = verify_migrated(migrated.db, migrated.backup / "numbertrace.db", smoke=True)
    assert report.ok, [c.message for c in report.checks if not c.ok]
    names = {c.name for c in report.checks}
    assert {"smoke_health", "smoke_accounts_api", "smoke_other_apis", "smoke_quick_review_and_undo", "smoke_wizard_statuses", "no_duplicate_services",
            "autoincrement_counter", "service_ids_preserved", "decisions_and_data_preserved", "row_counts_preserved"} <= names
    assert sha(migrated.db) == before  # the smoke test worked on a temporary copy
    assert not [s for s in SENSITIVE if s in json.dumps(report.public())]


@pytest.mark.parametrize("damage, expected", [
    ("UPDATE services SET notes = 'tampered' WHERE id = 3", "decisions_and_data_preserved"),
    ("UPDATE services SET migration_status = 'updated' WHERE id = 4", "decisions_and_data_preserved"),
    ("UPDATE services SET importance_override = NULL WHERE id = 1", "decisions_and_data_preserved"),
    ("DELETE FROM findings WHERE message_id = '0000000a'", "row_counts_preserved"),
    ("DELETE FROM services WHERE id = 5", "row_counts_preserved"),
    ("UPDATE findings SET mailbox_id = NULL WHERE message_id = '0000000b'", "unassigned_rows"),
    ("UPDATE findings SET message_id = 'x:namespaced' WHERE message_id = '0000000c'", "no_namespaced_legacy_ids"),
])
def test_verification_detects_any_loss_or_change_after_the_migration(migrated, damage, expected):
    conn = sqlite3.connect(migrated.db)
    conn.execute(damage)
    conn.commit()
    conn.close()
    report = verify_migrated(migrated.db, migrated.backup / "numbertrace.db")
    assert not report.ok and expected in {c.name for c in report.checks if not c.ok}


def test_verification_rejects_a_database_that_is_not_schema_8(env):
    report = verify_migrated(env.db, env.backup / "numbertrace.db")
    assert not report.ok and report.checks[0].name == "schema_version"


# =====================================================================================================================================
# Command line
# =====================================================================================================================================
def run_cli(env, *argv):
    return cli_module.main(list(argv))


def test_the_command_line_runs_the_whole_process_without_printing_any_content(env, capsys):
    base = ["--data-dir", str(env.data), "--backup", str(env.backup)]
    assert run_cli(env, "preflight", *base, "--port", str(env.port)) in (0, 1)
    out = capsys.readouterr().out
    assert "PREFLIGHT OK" in out and "Plan code" in out
    plan = out.split("Plan code for exactly this verified state: ")[1].split()[0]
    assert run_cli(env, "rehearse", "--backup", str(env.backup), "--report", str(env.tmp / "cli-report.json")) == 0
    assert "REHEARSAL OK" in capsys.readouterr().out
    assert run_cli(env, "apply", *base, "--plan", "wrong-plan-code", "--port", str(env.port)) == 1
    assert "MIGRATION REFUSED" in capsys.readouterr().out and version(env.db) == 7
    assert run_cli(env, "apply", *base, "--plan", plan, "--port", str(env.port)) == 0
    applied = capsys.readouterr().out
    assert "MIGRATED AND VERIFIED" in applied and "Audit record" in applied
    assert run_cli(env, "verify", "--data-dir", str(env.data), "--backup", str(env.backup), "--smoke") == 0
    verified = capsys.readouterr().out
    assert "VERIFICATION OK" in verified
    assert not [s for s in SENSITIVE if s in out + applied + verified]


def test_the_command_line_refuses_the_real_data_folder_without_authorization_and_says_how(env, capsys, monkeypatch):
    as_production(monkeypatch, env.data)
    base = ["--data-dir", str(env.data), "--backup", str(env.backup)]
    assert run_cli(env, "apply", *base, "--plan", "x", "--production") == 2
    err = capsys.readouterr().err
    assert "Refused" in err and PRODUCTION_PHRASE in err and version(env.db) == 7
    assert run_cli(env, "verify", "--data-dir", str(env.data)) == 2
    assert "--production" in capsys.readouterr().err
    assert run_cli(env, "preflight", *base) == 1 and "production_path" in capsys.readouterr().out


def test_a_failing_preflight_prints_what_to_fix_and_no_plan_code(env, capsys):
    (env.data / "numbertrace.db-journal").write_bytes(b"x")
    assert run_cli(env, "preflight", "--data-dir", str(env.data), "--backup", str(env.backup), "--port", str(env.port)) == 1
    out = capsys.readouterr().out
    assert "[FAIL] no_pending_journal" in out and "->" in out and "Plan code" not in out and "nothing was changed" in out
