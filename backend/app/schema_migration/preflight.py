"""The migration PREFLIGHT: every condition that must hold before a real schema 7 -> 8 migration may even be considered.

It only READS: the database is opened read-only, nothing is written, created or deleted in the data folder, and the output holds names,
counts and short codes only. A backup is never trusted because a file exists: it must pass the full backup verification, be a schema-7
backup, hold companion files identical to the live ones, and its database must have exactly the same logical content (fingerprint) as the
live database, i.e. it is a faithful copy of the state that would be migrated.

When everything passes, the preflight prints a PLAN CODE that is bound to that exact state (live fingerprint + verified backup). The
migration command only accepts that code, so it can only ever run against the state that was checked and backed up.
"""

import hashlib
import os
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from app.backup.snapshot import DB_NAME, SECRET_FILES, _companion_files, _sha256, verify_backup
from app.config import get_settings
from app.db_schema8 import Schema8Error, check_preconditions, foreign_key_violations
from app.schema_migration import common
from app.schema_migration.common import Report

MIN_FREE_BYTES = 64 * 1024 * 1024
FREE_SPACE_FACTOR = 3  # the migration rewrites parts of the database and keeps a rollback journal; leave generous room


@dataclass
class PreflightResult:
    report: Report
    plan_id: str | None = None
    live_fingerprint: str | None = None
    backup_db_sha256: str | None = None

    @property
    def ok(self) -> bool:
        return self.report.ok and self.plan_id is not None


_PRECONDITION_HELP = {
    "unsupported_schema_version": ("The database is not schema 7.", "Nothing to do if it is already schema 8; otherwise use the application version that matches it."),
    "unexpected_schema": ("The tables or columns are not those of a clean schema 7.", "Do not migrate. Restore a known-good backup or report this."),
    "inconsistent_state": ("A mailbox table or column already exists: a previous attempt may have been half applied by hand.", "Do not migrate. Restore the backup taken before that attempt."),
    "foreign_keys_must_be_off": ("Foreign-key enforcement is on for this connection.", "This is a tool defect; report it."),
    "integrity_check_failed": ("SQLite reports damage.", "Do not migrate. Restore a verified backup first."),
    "scan_running": ("A scan is still marked as running.", "Stop NumberTrace (nt stop), wait a minute, and retry."),
    "message_id_contains_separator": ("Some stored message ids already contain ':'.", "Do not migrate: the id scheme would be ambiguous. Report this."),
}


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def run_preflight(data_dir: Path, backup_dir: Path, *, production: bool = False, port: int | None = None, state_dir: Path | None = None,
                  stability_seconds: float = 1.0) -> PreflightResult:
    data_dir, backup_dir = Path(data_dir), Path(backup_dir)
    report = Report()
    result = PreflightResult(report)
    add = report.add

    # 0. authorization to even look at the real data folder
    if common.is_production_path(data_dir) and not production:
        add("production_path", False, "This is NumberTrace's real data folder.", "Add --production to confirm that you mean the real data. Nothing was read.")
        return result
    add("production_path", True, "Real data folder, explicitly confirmed." if common.is_production_path(data_dir) else "Not the real data folder (a copy or test folder).")

    # 1. paths
    db = data_dir / DB_NAME
    if not (data_dir.is_dir() and db.is_file()):
        add("database_present", False, "No numbertrace.db in the data folder.", "Check --data-dir.")
        return result
    add("database_present", True, "numbertrace.db found.")
    if not backup_dir.is_dir():
        add("backup_present", False, "The backup folder does not exist.", "Create one with: python -m app.backup create --data-dir ... --backup-dir ... (with NumberTrace stopped).")
        return result
    unsafe = common.inside(backup_dir, data_dir) or common.inside(data_dir, backup_dir) or common.is_production_path(backup_dir) or common.in_git_work_tree(backup_dir)
    if not add("backup_location", not unsafe, "The backup is outside the data folder and outside any Git work tree." if not unsafe else "The backup is inside the data folder, the real data folder or a Git work tree.",
               "Keep backups under your user profile, apart from the data folder and the repository."):
        return result

    # 2. the application is stopped and nothing is writing
    listening = common.port_in_use(port if port is not None else get_settings().port)
    add("application_stopped_port", not listening, "Nothing is listening on the NumberTrace port." if not listening else "Something is listening on the NumberTrace port.",
        "Stop NumberTrace: nt stop (and close other copies started by hand).")
    alive = common.running_launcher_pids(state_dir if state_dir is not None else common.LAUNCHER_STATE_DIR)
    add("application_stopped_launcher", not alive, "No server started by nt is running." if not alive else f"{len(alive)} server process(es) started by nt are still running.",
        "Run: nt stop")
    sidecars = [s for s in ("-wal", "-journal", "-shm") if db.with_name(db.name + s).exists()]
    add("no_pending_journal", not sidecars, "No journal or WAL files next to the database." if not sidecars else f"Found: {', '.join('numbertrace.db' + s for s in sidecars)}.",
        "A previous run did not finish cleanly. Start NumberTrace once (nt start), wait, stop it (nt stop), then retry so SQLite can recover.")
    first = (db.stat().st_mtime_ns, db.stat().st_size)
    time.sleep(stability_seconds)
    second = (db.stat().st_mtime_ns, db.stat().st_size)
    add("no_write_activity", first == second, "The database file did not change while watching it." if first == second else "The database file changed while watching it.",
        "Something is still writing. Stop NumberTrace completely and retry.")
    if not report.ok:
        return result

    # 3. the source database
    try:
        conn = common.open_readonly(db)
    except sqlite3.Error:
        add("database_readable", False, "The database cannot be opened.", "Do not migrate. Restore a verified backup.")
        return result
    try:
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.Error:
            add("database_readable", False, "The file is not a readable database.", "Do not migrate. Restore a verified backup.")
            return result
        add("integrity", integrity, "SQLite integrity check passed." if integrity else "SQLite integrity check FAILED.", "Do not migrate. Restore a verified backup first.")
        add("schema_version", version == 7, "Schema version is 7." if version == 7 else f"Schema version is {version}, not 7.",
            "Nothing to do." if version == 8 else "Only a clean schema 7 can be migrated.")
        if not (integrity and version == 7):
            return result
        violations = len(foreign_key_violations(conn))
        add("foreign_keys", violations == 0, "No foreign-key violations." if not violations else f"{violations} foreign-key violation(s).", "Do not migrate: repair or restore first.")
        try:
            check_preconditions(conn)
            add("migration_constraints", True, "The database satisfies every migration precondition.")
        except Schema8Error as exc:
            message, fix = _PRECONDITION_HELP.get(exc.code, ("A migration precondition failed.", "Do not migrate."))
            add("migration_constraints", False, f"{message} ({exc.code})", fix)
        live_fp = common.fingerprint(conn)
    finally:
        conn.close()

    # 4. space and permissions (no write probe here: the preflight creates nothing)
    need = FREE_SPACE_FACTOR * db.stat().st_size + MIN_FREE_BYTES
    free = _free_bytes(data_dir)
    add("free_space", free >= need, f"{free // (1024 * 1024)} MiB free, {need // (1024 * 1024)} MiB required.", "Free up disk space on the drive that holds the data folder.")
    add("data_dir_writable", os.access(data_dir, os.W_OK) and os.access(db, os.W_OK), "The data folder and database are writable.", "Fix the folder permissions for your Windows user.")
    if not report.ok:
        return result

    # 5. the backup: verified, a schema-7 backup, companion files equal, and a faithful copy of THIS state
    verified = verify_backup(backup_dir)
    add("backup_verified", verified.ok, "The backup passed full verification (files, hashes, integrity, row counts)." if verified.ok else f"The backup is NOT usable: {', '.join(verified.problems)}.",
        "Create a fresh backup with NumberTrace stopped, then run: python -m app.backup verify <backup>.")
    if not verified.ok:
        return result
    manifest = verified.manifest
    add("backup_schema", manifest["schema_version"] == 7, "The backup is a schema-7 backup." if manifest["schema_version"] == 7 else f"The backup is schema {manifest['schema_version']}.", "Take a new backup of the schema-7 database.")
    live_files = _companion_files(data_dir)
    listed = {f["path"]: f["sha256"] for f in manifest["files"]}
    same_files = set(live_files) == set(listed) and all(_sha256(live_files[p]) == listed[p] for p in live_files)
    add("backup_matches_encrypted_files", same_files, "The encrypted files in the backup are identical to the live ones." if same_files else "The encrypted files changed since the backup was taken (or it lacks some).",
        "Take a new backup now, with NumberTrace stopped.")
    backup_db = backup_dir / DB_NAME
    bconn = common.open_readonly(backup_db)
    try:
        backup_fp = common.fingerprint(bconn)
    finally:
        bconn.close()
    same_data = backup_fp == live_fp
    add("backup_matches_database", same_data, "The backup holds exactly the same data as the live database." if same_data else "The backup does NOT match the live database (it is older or different).",
        "Take a new backup now, with NumberTrace stopped, and use that one.")
    if not report.ok:
        return result

    result.live_fingerprint = live_fp
    result.backup_db_sha256 = manifest["database"]["sha256"]
    result.plan_id = hashlib.sha256(f"schema8-plan-v1|{live_fp}|{result.backup_db_sha256}|{backup_dir.name}".encode()).hexdigest()[:16]
    return result
