"""M4a: safe local backups of the data folder. Synthetic data and temporary directories only: no real data folder, token, phone number
or database is ever read, and nothing is backed up automatically."""

import hashlib
import json
import logging
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.backup import BackupError, create_backup, list_backups, restore_backup, verify_backup
from app.backup import snapshot as snapshot_module
from app.backup.__main__ import main as cli
from app.db import init_db
from app.services.repository import Repository
from tests.schema7_fixture import build_schema7

TOKENS = b"\x01SYNTHETIC-ENCRYPTED-TOKEN-BLOB\xfe" + bytes(range(64))
PHONE = b"\x02SYNTHETIC-ENCRYPTED-PHONE-BLOB\xfd" + bytes(range(64, 128))
SECRET2 = b"\x03SYNTHETIC-ENCRYPTED-MAILBOX-SECRET" + bytes(range(128, 192))
NOW = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)


def make_data(tmp_path, *, wal=False, tokens=True, phone=True, secrets=True) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    facts = build_schema7(data / "numbertrace.db", wal=wal)
    if tokens:
        (data / "tokens.bin").write_bytes(TOKENS)
    if phone:
        (data / "phone.bin").write_bytes(PHONE)
    if secrets:
        (data / "mailbox-secrets" / "outlook" / "box-2").mkdir(parents=True)
        (data / "mailbox-secrets" / "outlook" / "box-2" / "credentials.bin").write_bytes(SECRET2)
    make_data.facts = facts
    return data


def tree_hashes(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


def dump(db: Path) -> list[str]:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


@pytest.fixture
def dirs(tmp_path):
    return make_data(tmp_path), tmp_path / "backups"


def backup(dirs, **kw):
    data, root = dirs
    return create_backup(data, root, now=NOW, **kw)


# --- a normal backup ----------------------------------------------------------------------------------------------------------
def test_a_synthetic_database_is_backed_up_verified_and_complete(dirs):
    result = backup(dirs)
    report = verify_backup(result.path)
    assert report.ok and report.problems == []
    m = result.manifest
    assert m["complete"] is True and m["schema_version"] == 7 and m["database"]["integrity"] == "ok"
    assert m["database"]["tables"]["services"] == 9 and m["database"]["tables"]["findings"] == 16
    assert m["absent"] == [] and {f["path"] for f in m["files"]} == {"tokens.bin", "phone.bin", "mailbox-secrets/outlook/box-2/credentials.bin"}
    assert [b["complete"] for b in list_backups(dirs[1])] == [True]
    assert not [p for p in dirs[1].iterdir() if p.name.endswith(".partial")]


def test_the_backup_database_holds_exactly_the_source_content(dirs):
    result = backup(dirs)
    assert dump(result.path / "numbertrace.db") == dump(dirs[0] / "numbertrace.db")


def test_encrypted_files_are_copied_byte_for_byte_and_never_decrypted(dirs):
    result = backup(dirs)
    assert (result.path / "tokens.bin").read_bytes() == TOKENS
    assert (result.path / "phone.bin").read_bytes() == PHONE
    assert (result.path / "mailbox-secrets/outlook/box-2/credentials.bin").read_bytes() == SECRET2
    source = Path(snapshot_module.__file__).read_text(encoding="utf-8")
    assert "unprotect" not in source and "DpapiProtector" not in source and "app.gmail" not in source and "app.security" not in source


def test_the_manifest_and_logs_contain_no_content_or_secrets(dirs, caplog):
    caplog.set_level(logging.DEBUG)
    result = backup(dirs)
    text = (result.path / "manifest.json").read_text(encoding="utf-8")
    for sentinel in ("SYNTHETIC", "Subject of", "check the app first", "no access to the old SIM", "google.com", "+49"):
        assert sentinel not in text and sentinel not in caplog.text
    assert set(json.loads(text)) == {"format", "complete", "created_at", "app_version", "schema_version", "database", "files", "absent",
                                     "stale_running_scans"}
    assert set(json.loads(text)["files"][0]) == {"path", "bytes", "sha256"}  # names, sizes, hashes: nothing else


def test_the_source_data_folder_is_not_modified_by_a_backup(dirs):
    before = tree_hashes(dirs[0])
    backup(dirs)
    assert tree_hashes(dirs[0]) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_backup_files_are_owner_only(dirs):
    result = backup(dirs)
    for p in [result.path, *result.path.rglob("*")]:
        assert (p.stat().st_mode & 0o077) == 0, p


# --- WAL mode ------------------------------------------------------------------------------------------------------------------
def test_wal_mode_data_that_only_lives_in_the_wal_file_is_included(tmp_path):
    data = make_data(tmp_path, wal=True)
    live = make_data.facts["wal_connection"]  # an open writer: the rows sit in numbertrace.db-wal, not yet in the main file
    try:
        assert (data / "numbertrace.db-wal").exists()
        naive = tmp_path / "naive.db"
        naive.write_bytes((data / "numbertrace.db").read_bytes())  # what a blind file copy would capture
        c = sqlite3.connect(naive)
        naive_rows = c.execute("SELECT COUNT(*) FROM services").fetchone()[0]
        c.close()
        assert naive_rows != 9  # the premise: a plain copy of the .db file loses committed data
        result = create_backup(data, tmp_path / "backups", now=NOW)
        assert result.manifest["database"]["tables"]["services"] == 9 and verify_backup(result.path).ok
        copy = sqlite3.connect(result.path / "numbertrace.db")
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"  # the backup is one self-contained file
        copy.close()
        assert not (result.path / "numbertrace.db-wal").exists()
    finally:
        live.close()


def test_a_writer_that_commits_during_the_backup_cannot_corrupt_it(tmp_path):
    data = make_data(tmp_path, wal=True)
    live = make_data.facts["wal_connection"]
    try:
        live.execute("INSERT INTO settings (key, value) VALUES ('late', '1')")
        live.commit()
        result = create_backup(data, tmp_path / "backups", now=NOW)
        assert verify_backup(result.path).ok
        copy = sqlite3.connect(result.path / "numbertrace.db")
        assert copy.execute("SELECT COUNT(*) FROM settings WHERE key='late'").fetchone()[0] == 1  # a consistent point in time
        copy.close()
    finally:
        live.close()


# --- refusals ------------------------------------------------------------------------------------------------------------------
def test_missing_data_folder_and_database_are_refused(tmp_path):
    with pytest.raises(BackupError) as e:
        create_backup(tmp_path / "nope", tmp_path / "b", now=NOW)
    assert e.value.code == "data_dir_missing"
    (tmp_path / "empty").mkdir()
    with pytest.raises(BackupError) as e:
        create_backup(tmp_path / "empty", tmp_path / "b", now=NOW)
    assert e.value.code == "database_missing" and not (tmp_path / "b").exists()


def test_missing_optional_files_are_recorded_not_invented(tmp_path):
    data = make_data(tmp_path, tokens=False, phone=False, secrets=False)  # a user who never connected Gmail or set a number
    result = create_backup(data, tmp_path / "b", now=NOW)
    assert result.manifest["absent"] == ["tokens.bin", "phone.bin"] and result.manifest["files"] == []
    assert verify_backup(result.path).ok
    assert not (result.path / "tokens.bin").exists() and not (result.path / "phone.bin").exists()


def test_a_corrupted_or_foreign_database_is_refused_and_leaves_nothing_behind(tmp_path):
    data = make_data(tmp_path)
    (data / "numbertrace.db").write_bytes(b"this is not a database" * 100)
    with pytest.raises(BackupError) as e:
        create_backup(data, tmp_path / "b", now=NOW)
    assert e.value.code in ("database_unreadable", "database_corrupted")
    assert not [p for p in (tmp_path / "b").glob("*")]
    other = tmp_path / "other"
    other.mkdir()
    sqlite3.connect(other / "numbertrace.db").execute("CREATE TABLE unrelated (x)").connection.close()
    with pytest.raises(BackupError) as e:
        create_backup(other, tmp_path / "b2", now=NOW)
    assert e.value.code == "database_unreadable"  # not a NumberTrace database


def test_a_running_scan_blocks_the_backup_but_a_stale_one_does_not(dirs):
    data, _ = dirs
    conn = sqlite3.connect(data / "numbertrace.db")
    fresh = (NOW - timedelta(seconds=5)).isoformat(timespec="seconds")
    conn.execute("INSERT INTO scans (status, started_at, sample_size, heartbeat_at) VALUES ('running', ?, 25, ?)", (fresh, fresh))
    conn.commit()
    with pytest.raises(BackupError) as e:
        backup(dirs)
    assert e.value.code == "scan_running" and not list(dirs[1].glob("*"))
    stale = (NOW - timedelta(minutes=30)).isoformat(timespec="seconds")
    conn.execute("UPDATE scans SET heartbeat_at=?, started_at=? WHERE status='running'", (stale, stale))
    conn.commit()
    conn.close()
    assert backup(dirs).manifest["stale_running_scans"] == 1  # an app that died mid-scan must not block backups forever


def test_unsafe_destinations_are_refused(tmp_path):
    data = make_data(tmp_path)
    for destination in (data / "backups", data, tmp_path):  # inside the data, or containing it
        with pytest.raises(BackupError) as e:
            create_backup(data, destination, now=NOW)
        assert e.value.code == "unsafe_destination"
    repo = tmp_path / "work" / "repo"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(BackupError) as e:
        create_backup(data, repo / "backups", now=NOW)
    assert e.value.code == "unsafe_destination" and not (repo / "backups").exists()  # never into a Git work tree
    assert tree_hashes(data)  # and the data folder is intact


def test_an_existing_backup_is_never_overwritten(dirs):
    first = backup(dirs, name_token="same")
    before = tree_hashes(first.path)
    with pytest.raises(BackupError) as e:
        backup(dirs, name_token="same")
    assert e.value.code == "backup_exists" and tree_hashes(first.path) == before
    assert backup(dirs).path != first.path  # a normal second backup gets its own folder


# --- interruption and consistency -------------------------------------------------------------------------------------------------
def test_a_failure_while_backing_up_leaves_no_backup_and_no_partial_folder(dirs):
    def boom(attempt):
        raise OSError("disk full")

    with pytest.raises(BackupError) as e:
        backup(dirs, _during_snapshot=boom)
    assert e.value.code == "backup_failed" and list(dirs[1].glob("*")) == []
    assert tree_hashes(dirs[0])  # the data is untouched


def test_leftovers_of_a_crashed_backup_are_recognised_as_incomplete(dirs):
    result = backup(dirs)
    crashed = dirs[1] / ("numbertrace-backup-crashed" + ".partial")
    crashed.mkdir()
    (crashed / "numbertrace.db").write_bytes(b"half")
    assert verify_backup(crashed).problems == ["incomplete_partial"]
    no_manifest = dirs[1] / "numbertrace-backup-nomanifest"
    no_manifest.mkdir()
    (no_manifest / "numbertrace.db").write_bytes(b"half")
    assert verify_backup(no_manifest).problems == ["incomplete_no_manifest"]
    manifest = json.loads((result.path / "manifest.json").read_text())
    manifest["complete"] = False
    (result.path / "manifest.json").write_text(json.dumps(manifest))
    assert verify_backup(result.path).problems == ["incomplete_manifest"]
    flags = {b["name"]: b["complete"] for b in list_backups(dirs[1])}
    assert flags["numbertrace-backup-crashed.partial"] is False and flags["numbertrace-backup-nomanifest"] is False


def test_a_file_that_changes_during_the_snapshot_is_retried_and_the_backup_is_consistent(dirs):
    data, _ = dirs

    def rotate_once(attempt):
        if attempt == 0:
            (data / "tokens.bin").write_bytes(b"\x01REFRESHED-ENCRYPTED-TOKEN" + bytes(range(40)))  # the app refreshed its token

    result = backup(dirs, _during_snapshot=rotate_once)
    assert (result.path / "tokens.bin").read_bytes() == (data / "tokens.bin").read_bytes()  # the NEW token, not a stale mix
    assert verify_backup(result.path).ok


def test_a_file_that_keeps_changing_makes_the_backup_refuse_rather_than_mix_states(dirs):
    data, _ = dirs
    counter = {"n": 0}

    def always(attempt):
        counter["n"] += 1
        (data / "phone.bin").write_bytes(PHONE + bytes([counter["n"]]))

    with pytest.raises(BackupError) as e:
        backup(dirs, _during_snapshot=always)
    assert e.value.code == "data_changed_during_backup" and list(dirs[1].glob("*")) == []


# --- verification detects damage ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("damage, expected", [
    (lambda p: (p / "tokens.bin").write_bytes(b"tampered"), "file_changed"),
    (lambda p: (p / "phone.bin").unlink(), "file_missing"),
    (lambda p: (p / "extra.txt").write_text("surprise"), "unexpected_file"),
    (lambda p: (p / "numbertrace.db").write_bytes((p / "numbertrace.db").read_bytes()[:-50] + b"x" * 50), "database_changed"),
    (lambda p: (p / "numbertrace.db").unlink(), "database_missing"),
])
def test_verification_detects_damage(dirs, damage, expected):
    result = backup(dirs)
    damage(result.path)
    report = verify_backup(result.path)
    assert not report.ok and expected in report.problems


def test_verification_detects_a_manifest_that_disagrees_with_the_database(dirs):
    result = backup(dirs)
    manifest = json.loads((result.path / "manifest.json").read_text())
    manifest["schema_version"] = 6
    (result.path / "manifest.json").write_text(json.dumps(manifest))
    assert "schema_version_mismatch" in verify_backup(result.path).problems
    manifest["schema_version"] = 7
    manifest["database"]["tables"]["services"] += 1
    (result.path / "manifest.json").write_text(json.dumps(manifest))
    assert "row_counts_mismatch" in verify_backup(result.path).problems
    (result.path / "manifest.json").write_text("not json")
    assert verify_backup(result.path).problems == ["manifest_invalid"]
    assert verify_backup(dirs[1] / "does-not-exist").problems == ["backup_missing"]


# --- restore -----------------------------------------------------------------------------------------------------------------------
def test_a_backup_restores_exactly_and_the_restored_database_works_with_the_current_app(dirs, tmp_path):
    data, _ = dirs
    result = backup(dirs)
    target = restore_backup(result.path, tmp_path / "restored")
    assert (target / "tokens.bin").read_bytes() == TOKENS and (target / "phone.bin").read_bytes() == PHONE
    assert (target / "mailbox-secrets/outlook/box-2/credentials.bin").read_bytes() == SECRET2
    assert dump(target / "numbertrace.db") == dump(data / "numbertrace.db")
    init_db(target / "numbertrace.db")  # the production migrations leave a schema-7 database alone
    conn = sqlite3.connect(target / "numbertrace.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7 and conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
    restored, original = Repository(target / "numbertrace.db"), Repository(data / "numbertrace.db")
    assert [(s["domain"], s["migration_status"], s["notes"], s["importance_override"]) for s in restored.list_services(include_dismissed=True)] == \
           [(s["domain"], s["migration_status"], s["notes"], s["importance_override"]) for s in original.list_services(include_dismissed=True)]
    assert not [p for p in tmp_path.iterdir() if ".restoring-" in p.name]


def test_restore_never_overwrites_and_refuses_unverified_backups(dirs, tmp_path):
    result = backup(dirs)
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("important")
    with pytest.raises(BackupError) as e:
        restore_backup(result.path, occupied)
    assert e.value.code == "restore_target_not_empty" and (occupied / "keep.txt").read_text() == "important"
    with pytest.raises(BackupError) as e:
        restore_backup(result.path, dirs[0])  # restoring over the live data folder is not possible
    assert e.value.code in ("restore_target_not_empty", "unsafe_destination")
    (result.path / "tokens.bin").write_bytes(b"tampered")
    with pytest.raises(BackupError) as e:
        restore_backup(result.path, tmp_path / "fresh")
    assert e.value.code == "backup_invalid" and not (tmp_path / "fresh").exists()
    with pytest.raises(BackupError):
        restore_backup(result.path, result.path / "inside")


def test_restoring_into_an_existing_empty_folder_is_allowed(dirs, tmp_path):
    result = backup(dirs)
    (tmp_path / "empty-target").mkdir()
    assert (restore_backup(result.path, tmp_path / "empty-target") / "numbertrace.db").is_file()


# --- command line ------------------------------------------------------------------------------------------------------------------
def test_the_command_line_needs_explicit_paths_and_prints_no_content(dirs, tmp_path, capsys):
    data, root = dirs
    assert cli(["create", "--data-dir", str(data), "--backup-dir", str(root)]) == 0
    out = capsys.readouterr().out
    assert "verified: OK" in out and "SYNTHETIC" not in out and "google.com" not in out
    (made,) = [p for p in root.iterdir()]
    assert cli(["verify", str(made)]) == 0
    assert cli(["restore", str(made), "--target", str(tmp_path / "cli-restored")]) == 0
    assert cli(["restore", str(made), "--target", str(tmp_path / "cli-restored")]) == 2  # target now occupied: refused, not overwritten
    assert "restore_target_not_empty" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli(["create"])  # no default location: the real data folder is never chosen for you


def test_a_wal_database_left_behind_by_a_crashed_application_is_backed_up_with_its_recovered_content(tmp_path):
    import shutil
    live = tmp_path / "live"
    live.mkdir()
    facts = build_schema7(live / "numbertrace.db", wal=True)
    crashed = tmp_path / "crashed"
    crashed.mkdir()
    for f in live.iterdir():  # what a crash leaves: the database file plus its -wal (and -shm)
        shutil.copy2(f, crashed / f.name)
    facts["wal_connection"].close()
    assert (crashed / "numbertrace.db-wal").exists()
    result = create_backup(crashed, tmp_path / "b", now=NOW)
    assert result.manifest["database"]["tables"]["services"] == 9 and verify_backup(result.path).ok
