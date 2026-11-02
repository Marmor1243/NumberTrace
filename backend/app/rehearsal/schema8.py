"""Dry-run tooling for the schema 7 -> 8 migration (NumberTrace 1.0, milestones M4a and M4b).

The migration itself lives in `app.db_schema8` (the single implementation, also used by `init_db(target_version=8)`). This module proves
it on COPIES before anyone trusts it: `rehearse()` copies the source with SQLite's backup API, migrates only the copy, and reports what
changed. It never modifies the source (proven by a hash), never overwrites a file, and its report holds counts and short codes only:
no email text, no tokens, no phone numbers, no row content.

Refused up front, before anything is copied: a source inside the application's real data folder (that needs separate authorization,
`allow_live_data_dir`), a source with a pending journal/WAL (copy from a stopped application or a backup instead), and anything that is not
exactly a clean, healthy schema 7 (see `db_schema8.check_preconditions`).

Design rules this implements (see `app.db_schema8` for the schema itself):
  * Existing Gmail ids stay raw; other mailboxes use namespaced keys (`app.mail.keys`). A mailbox identity is never an email address.
  * Grouping and decisions are mailbox-scoped; nothing is ever merged between mailboxes automatically.
  * A verified native account id is recorded on an EXISTING mailbox only after the user confirms (`plan_reconciliation`, `confirm_adoption`).
"""

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from app.db import _real_data_folders, utcnow_iso
from app.db_schema8 import SCHEMA_VERSION as SCHEMA_TO
from app.db_schema8 import SERVICE_COLUMNS as _SERVICE_COLUMNS
from app.db_schema8 import Schema8Error, apply_schema8, check_preconditions, foreign_key_violations
from app.mail.keys import LEGACY_MAILBOX_KEY, message_key, split_message_key  # noqa: F401 - re-exported for callers and tests
from app.services.views import group_key

SCHEMA_FROM = 7
RehearsalError = Schema8Error
DRILL_STEPS = ("mailboxes", "services_rebuilt", "mailbox_columns", "verified")


def scoped_group_key(service: dict) -> str:
    """The vendor group of a service INSIDE its mailbox (the production `group_key` is mailbox-scoped since M4b)."""
    return group_key(service)


# --- reconciliation of a later verified account id ---------------------------------------------------------------------------
class Decision(StrEnum):
    SAME_MAILBOX = "same_mailbox"
    ADOPT_CANDIDATE = "adopt_candidate"  # needs the user's explicit confirmation
    NEW_MAILBOX = "new_mailbox"


@dataclass(frozen=True)
class Reconciliation:
    decision: Decision
    mailbox_id: int | None
    needs_confirmation: bool
    candidates: tuple[int, ...] = ()


def plan_reconciliation(conn: sqlite3.Connection, provider: str, native_account_id: str, display_address: str | None) -> Reconciliation:
    row = conn.execute("SELECT id FROM mailboxes WHERE provider=? AND native_account_id=?", (provider, native_account_id)).fetchone()
    if row:
        return Reconciliation(Decision.SAME_MAILBOX, row[0], False)
    unverified = conn.execute("SELECT id, display_address FROM mailboxes WHERE provider=? AND native_account_id IS NULL ORDER BY id", (provider,)).fetchall()
    same_address = [r[0] for r in unverified if display_address and r[1] and r[1].casefold() == display_address.casefold()]
    unknown_address = [r[0] for r in unverified if r[1] is None]
    possible = same_address or unknown_address
    if len(possible) == 1:  # never a guess between several, never automatic
        return Reconciliation(Decision.ADOPT_CANDIDATE, possible[0], True, tuple(possible))
    return Reconciliation(Decision.NEW_MAILBOX, None, False, tuple(possible))


def confirm_adoption(conn: sqlite3.Connection, mailbox_id: int, native_account_id: str, display_address: str | None = None) -> None:
    """Records a verified native id on an EXISTING mailbox, after the user confirmed it is the same account."""
    row = conn.execute("SELECT provider, native_account_id FROM mailboxes WHERE id=?", (mailbox_id,)).fetchone()
    if row is None:
        raise RehearsalError("mailbox_missing")
    if row[1] == native_account_id:
        return  # idempotent
    if row[1] is not None:
        raise RehearsalError("mailbox_already_verified")  # a verified identity is never rewritten
    if conn.execute("SELECT 1 FROM mailboxes WHERE provider=? AND native_account_id=?", (row[0], native_account_id)).fetchone():
        raise RehearsalError("native_id_in_use")  # that account is already a different mailbox: this would duplicate it
    conn.execute("UPDATE mailboxes SET native_account_id=?, display_address=COALESCE(?, display_address), updated_at=? WHERE id=?",
                 (native_account_id, display_address, utcnow_iso(), mailbox_id))


# --- the migration on a connection you own ------------------------------------------------------------------------------------------
def migrate_to_schema8(conn: sqlite3.Connection, on_step=None) -> str:
    """Migrates a connection opened with isolation_level=None, in one transaction. Returns "migrated" or "already_schema_8".
    All or nothing: any error rolls back and leaves the database exactly as it was."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_TO:
        return "already_schema_8"
    conn.execute("PRAGMA foreign_keys = OFF")  # required for a table rebuild; cannot be changed inside a transaction
    conn.execute("BEGIN IMMEDIATE")
    try:
        check_preconditions(conn)
        apply_schema8(conn, on_step)
        conn.execute(f"PRAGMA user_version = {SCHEMA_TO}")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return "migrated"


# --- comparing before and after -----------------------------------------------------------------------------------------------------
def _dump(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    conn.row_factory = sqlite3.Row
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    out = {}
    for t in tables:
        order = "id" if t in ("services", "scans", "accounts", "evidence", "mailboxes") else "rowid"
        out[t] = [dict(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY {order}')]
    return out


def _project(rows: list[dict], columns: list[str]) -> list[tuple]:
    return [tuple(r[c] for c in columns) for r in rows]


def compare(before: dict, after: dict) -> list[str]:
    """Differences that matter: nothing the user decided or the scans found may change. Table names and counts only; no content."""
    diffs: list[str] = []
    for table, rows in before.items():
        keep = ["id", *_SERVICE_COLUMNS] if table == "services" else (list(rows[0].keys()) if rows else None)
        if table not in after:
            diffs.append(f"{table}: table missing after")
        elif len(rows) != len(after[table]):
            diffs.append(f"{table}: row count {len(rows)} -> {len(after[table])}")
        elif keep and _project(rows, keep) != _project(after[table], keep):
            diffs.append(f"{table}: existing columns changed")
    for table in ("findings", "scans", "services"):
        if any(r["mailbox_id"] != 1 for r in after.get(table, [])):
            diffs.append(f"{table}: not every row assigned to the legacy mailbox")
    if [r["mailbox_key"] for r in after.get("mailboxes", [])] != [LEGACY_MAILBOX_KEY]:
        diffs.append("mailboxes: expected exactly the legacy mailbox")
    return diffs


# --- the rehearsal ------------------------------------------------------------------------------------------------------------------------
@dataclass
class RehearsalReport:
    ok: bool
    source_version: int
    copy_version: int
    tables_before: dict[str, int]
    tables_after: dict[str, int]
    differences: list[str] = field(default_factory=list)
    foreign_key_violations_before: int = 0
    foreign_key_violations_after: int = 0
    idempotent: bool = False
    source_unchanged: bool = False
    integrity_ok: bool = False
    rollback_drills: dict[str, bool] = field(default_factory=dict)
    checks: dict[str, bool] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    source_sha256: str = ""
    copy_path: Path | None = None

    def public(self) -> dict:
        """What may be written to a report file: counts, booleans and short codes. Never content."""
        return {"ok": self.ok, "source_schema_version": self.source_version, "copy_schema_version": self.copy_version,
                "tables_before": self.tables_before, "tables_after": self.tables_after, "differences": self.differences,
                "foreign_key_violations": {"before": self.foreign_key_violations_before, "after": self.foreign_key_violations_after},
                "idempotent": self.idempotent, "source_unchanged": self.source_unchanged, "integrity_ok": self.integrity_ok,
                "rollback_drills": self.rollback_drills, "checks": self.checks, "warnings": self.warnings,
                "source_sha256": self.source_sha256}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_database(source: Path, dest: Path) -> None:
    src = sqlite3.connect(f"file:{source.resolve().as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def check_source(source: Path, *, allow_live_data_dir: bool = False) -> None:
    """Refusals that need no database access."""
    source = Path(source)
    if not source.is_file():
        raise RehearsalError("source_missing")
    resolved = source.resolve()
    if not allow_live_data_dir and any(f == resolved or f in resolved.parents for f in _real_data_folders()):
        raise RehearsalError("real_data_folder_refused")  # needs a separate, explicit authorization
    for suffix in ("-wal", "-journal", "-shm"):
        if source.with_name(source.name + suffix).exists():
            raise RehearsalError("source_has_pending_journal")  # not a clean copy: use a stopped application or a verified backup


def _drill(pre_migration: Path, workdir: Path, step_name: str) -> bool:
    """Injects a failure at one step on a fresh copy: everything must roll back to the identical schema-7 database, and a retry must work."""
    drill = workdir / f"drill-{step_name}.db"
    shutil.copy2(pre_migration, drill)
    conn = sqlite3.connect(drill, isolation_level=None)
    try:
        before = list(conn.iterdump())

        def boom(step):
            if step == step_name:
                raise RuntimeError("injected")

        try:
            migrate_to_schema8(conn, boom)
            return False
        except RuntimeError:
            pass
        rolled_back = list(conn.iterdump()) == before and conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_FROM
        retried = migrate_to_schema8(conn) == "migrated" and conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_TO
        return rolled_back and retried
    finally:
        conn.close()


def rehearse(source_db: Path, *, keep_copy: bool = False, on_step=None, drill_rollback: bool = False,
             allow_live_data_dir: bool = False) -> RehearsalReport:
    """Dry run on a COPY. The source is opened read-only, copied with the backup API, and proven unchanged afterwards."""
    source_db = Path(source_db)
    check_source(source_db, allow_live_data_dir=allow_live_data_dir)
    sha_before = _sha(source_db)
    workdir = Path(tempfile.mkdtemp(prefix="numbertrace-rehearsal-"))
    copy = workdir / "copy.db"
    try:
        try:
            _copy_database(source_db, copy)
        except sqlite3.Error:
            raise RehearsalError("source_unreadable") from None
        drills: dict[str, bool] = {}
        if drill_rollback:
            pristine = workdir / "pristine.db"
            shutil.copy2(copy, pristine)
            drills = {name: _drill(pristine, workdir, name) for name in DRILL_STEPS}
        conn = sqlite3.connect(copy, isolation_level=None)
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_FROM:  # only a clean schema 7 is rehearsed: an already-migrated or older source is refused
                raise RehearsalError("unsupported_schema_version")
            before = _dump(conn)
            fk_before = len(foreign_key_violations(conn))
            migrate_to_schema8(conn, on_step)
            after = _dump(conn)
            idempotent = migrate_to_schema8(conn) == "already_schema_8" and _dump(conn) == after
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            report = RehearsalReport(
                ok=False, source_version=version, copy_version=conn.execute("PRAGMA user_version").fetchone()[0],
                tables_before={t: len(r) for t, r in before.items()}, tables_after={t: len(r) for t, r in after.items()},
                differences=compare(before, after), foreign_key_violations_before=fk_before,
                foreign_key_violations_after=len(foreign_key_violations(conn)), idempotent=idempotent, integrity_ok=integrity,
                rollback_drills=drills, source_sha256=sha_before,
            )
        finally:
            conn.close()
        report.source_unchanged = _sha(source_db) == sha_before
        if report.foreign_key_violations_before:
            report.warnings.append("source_has_foreign_key_violations_before_migration")
        report.checks = {
            "source_is_schema_7": report.source_version == SCHEMA_FROM,
            "copy_is_schema_8": report.copy_version == SCHEMA_TO,
            "no_differences_in_existing_data": not report.differences,
            "idempotent": report.idempotent,
            "integrity_ok": report.integrity_ok,
            "no_new_foreign_key_violations": report.foreign_key_violations_after <= report.foreign_key_violations_before,
            "source_unchanged": report.source_unchanged,
            **({"rollback_drills_passed": all(drills.values())} if drill_rollback else {}),
        }
        report.ok = all(report.checks.values())
        if keep_copy:
            report.copy_path = copy
        return report
    finally:
        if not keep_copy:
            shutil.rmtree(workdir, ignore_errors=True)


def write_report(report: RehearsalReport, path: Path) -> None:
    """Writes the public report to a NEW file; refuses to overwrite anything."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(report.public(), fh, indent=1, sort_keys=True)
        fh.write("\n")
