"""The one-time, explicit activation of the schema 7 -> 8 migration for a real installation.

NOT reachable by accident:
  * nothing in the application imports this module; `nt start`/`nt restart` never run it;
  * the environment-variable opt-in used for disposable test databases is NOT honoured here, so a variable left behind by testing cannot
    trigger it;
  * it needs the preflight to pass, a PLAN CODE that was printed by that preflight for exactly the current state, and, for the real
    data folder, `--production` plus the typed confirmation phrase.

What it does, in this order, stopping safely at the first failure (the database is then exactly as it was):
  1. run the complete preflight again (application stopped, healthy schema 7, a verified backup that is a faithful copy of this state);
  2. check the plan code against that state;
  3. take an exclusive lock on the database (fails if anything else is using it);
  4. confirm, under the lock, that the data still has the fingerprint the backup was verified against;
  5. apply the migration in the same transaction, verify it, and only then commit; any error or interruption rolls everything back;
  6. verify the migrated database against the backup, and write an audit record next to the backups (never inside the data folder).

It never deletes or overwrites anything, never touches credentials, and never restores automatically: if anything looks wrong afterwards, the
verified backup is the restoration path (see the README).
"""

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app import __version__
from app.backup.snapshot import DB_NAME
from app.db_schema8 import SCHEMA_VERSION, apply_schema8, check_preconditions, foreign_key_violations
from app.schema_migration import common
from app.schema_migration.common import PRODUCTION_PHRASE, Report
from app.schema_migration.preflight import run_preflight
from app.schema_migration.verify import verify_migrated


class NotAuthorized(Exception):
    """The command was not authorized for this path. `code` is a short identifier; nothing was read or changed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class ApplyResult:
    outcome: str  # refused | rolled_back | migrated_verified | migrated_but_verification_failed
    report: Report
    audit_path: Path | None = None


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}


def _audit(backup_dir: Path, record: dict) -> Path | None:
    """An audit record in the folder that holds the backups: counts, hashes and codes only. Never overwrites."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = backup_dir.parent / f"schema8-migration-{stamp}.json"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=1, sort_keys=True)
            fh.write("\n")
        return path
    except OSError:
        return None


def apply_migration(data_dir: Path, backup_dir: Path, plan_id: str, *, production: bool = False, confirmation: str = "", port: int | None = None,
                    state_dir: Path | None = None, stability_seconds: float = 1.0, on_step=None) -> ApplyResult:
    data_dir, backup_dir = Path(data_dir), Path(backup_dir)
    if common.is_production_path(data_dir) and not (production and confirmation == PRODUCTION_PHRASE):
        raise NotAuthorized("production_not_authorized")  # before anything is read: the real data needs --production and the typed phrase

    pre = run_preflight(data_dir, backup_dir, production=production, port=port, state_dir=state_dir, stability_seconds=stability_seconds)
    report = Report(list(pre.report.checks))
    if not pre.ok:
        return ApplyResult("refused", report)
    if plan_id != pre.plan_id:
        report.add("plan_code", False, "The plan code does not match the current, verified state.", "Run the preflight again and use the code it prints now.")
        return ApplyResult("refused", report)
    report.add("plan_code", True, "The plan code matches the verified state.")

    db = data_dir / DB_NAME
    conn = sqlite3.connect(db, timeout=2, isolation_level=None)
    started = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        conn.execute("PRAGMA foreign_keys = OFF")  # required by the table rebuild; cannot change inside a transaction
        try:
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            report.add("exclusive_lock", False, "The database is in use by another process.", "Stop NumberTrace and everything else that uses it, then retry.")
            return ApplyResult("refused", report)
        try:
            if common.fingerprint(conn) != pre.live_fingerprint:
                raise _Changed()
            counts_before = _table_counts(conn)
            check_preconditions(conn)
            apply_schema8(conn, on_step)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            counts_after = _table_counts(conn)
            if any(counts_after.get(t) != n for t, n in counts_before.items()) or foreign_key_violations(conn):
                raise _Changed("verification_in_transaction")
            conn.execute("COMMIT")
        except BaseException as exc:
            conn.execute("ROLLBACK")
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):  # an interruption is never swallowed, but the transaction is already rolled back
                raise
            code = exc.code if hasattr(exc, "code") else type(exc).__name__
            report.add("migration_transaction", False, f"The migration was rolled back and the database is unchanged ({code}).",
                       "Nothing was modified. Fix the cause (see the message) and run the preflight again; the backup is untouched.")
            audit = _audit(backup_dir, {"outcome": "rolled_back", "reason": code, "started": started, "app_version": __version__, "backup": backup_dir.name, "plan": plan_id})
            return ApplyResult("rolled_back", report, audit)
    finally:
        conn.close()
    report.add("migration_transaction", True, "Migrated to schema 8 in one transaction and committed.")

    post = verify_migrated(db, backup_dir / DB_NAME)
    report.checks.extend(post.checks)
    outcome = "migrated_verified" if post.ok else "migrated_but_verification_failed"
    if not post.ok:
        report.add("restore_advice", False, "Verification FAILED after the migration.", "Stop NumberTrace and restore the verified backup (README, Backups). Do not continue with this database.")
    after = common.open_readonly(db)
    try:
        record = {"outcome": outcome, "started": started, "finished": datetime.now(UTC).isoformat(timespec="seconds"), "app_version": __version__,
                  "backup": backup_dir.name, "plan": plan_id, "schema_before": 7, "schema_after": 8,
                  "fingerprint_before": pre.live_fingerprint, "fingerprint_after": common.fingerprint(after), "tables_after": _table_counts(after),
                  "checks": [{"name": c.name, "ok": c.ok} for c in report.checks]}
    finally:
        after.close()
    return ApplyResult(outcome, report, _audit(backup_dir, record))


class _Changed(Exception):
    def __init__(self, code: str = "changed_since_preflight") -> None:
        super().__init__(code)
        self.code = code
