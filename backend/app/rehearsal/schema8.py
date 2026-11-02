"""Specification and DRY-RUN prototype of the mailbox-aware database (NumberTrace 1.0, milestone M4a).

NOT PART OF THE APPLICATION. Nothing here is imported by the app, `db.py` still ends at schema 7, and the production database is
never touched: `rehearse()` first copies the source with SQLite's backup API and only ever changes that copy. The real migration
(M4b) is meant to be this code, promoted into `db.py` as migration 8 after a verified backup.

Schema 7 -> 8, in one transaction, additive for everything the application reads:

  mailboxes            NEW. id, provider, mailbox_key (opaque; "default" for the existing Gmail), native_account_id (the provider's
                       own stable id once verified; NULL until then), display_address (a label), legacy flag, status, timestamps.
                       UNIQUE(provider, mailbox_key) and a partial UNIQUE(provider, native_account_id): a verified account can
                       never exist twice. One row is created: id 1, gmail/default, legacy.
  services             REBUILT (the only rebuild): + mailbox_id NOT NULL, UNIQUE(domain) becomes UNIQUE(mailbox_id, domain). Every
                       existing row keeps its id (so findings, feedback and every saved link still point at it), all of its
                       columns, and goes to mailbox 1. AUTOINCREMENT's counter is preserved so no id is ever reused.
  findings, scans      + mailbox_id (backfilled to 1; ALTER cannot add NOT NULL, so a trigger fills any row written without one with 1,
                       the legacy mailbox, which keeps today's code writing correct rows until it is taught about mailboxes).
  seen_messages, message_failures, finding_feedback, reanalysis_issues
                       UNCHANGED: they are keyed by the message key, which already separates mailboxes (below).
  accounts, evidence   UNCHANGED (read-only archive of v0.1).

Message identity: a message KEY is what the database stores in `message_id`.
  * the existing Gmail mailbox keeps its raw Gmail ids, unchanged (they never contain ":");
  * every other mailbox uses `provider:mailbox_key:native_id`. A native id may contain ":", the first two parts never do, so the
    key splits unambiguously. The same native id in two mailboxes therefore yields two different keys and cannot collide;
  * a migration precondition aborts if any existing id already contains ":".

Grouping and decisions are mailbox-scoped: a vendor group is `(mailbox_id, vendor)`. A migration decision, note or priority belongs to
one service row, which belongs to one mailbox. Nothing is ever merged across mailboxes automatically; linking two rows is an explicit,
reversible user action designed later.

Reconciliation: the existing Gmail mailbox has no verified native id. When one becomes known, `plan_reconciliation` never creates a
duplicate and never merges silently: it says SAME_MAILBOX (already known), ADOPT_CANDIDATE (one unverified mailbox could be the same
account: needs the user's explicit confirmation), or NEW_MAILBOX; `confirm_adoption` then records the id on the existing mailbox.
"""

import hashlib
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from app.db import utcnow_iso
from app.services.views import group_key

SCHEMA_FROM, SCHEMA_TO = 7, 8
LEGACY_PROVIDER, LEGACY_KEY = "gmail", "default"
_PART = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_KEYED_TABLES = ("findings", "seen_messages", "message_failures", "finding_feedback", "reanalysis_issues")
_SERVICE_COLUMNS = ["domain", "service_name", "source", "migration_status", "notes", "dismissed", "created_at", "updated_at",
                    "importance_override", "confirmed"]

CREATE_MAILBOXES = """
CREATE TABLE mailboxes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    mailbox_key TEXT NOT NULL,
    native_account_id TEXT,
    display_address TEXT,
    legacy INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (provider, mailbox_key)
)"""
CREATE_NATIVE_INDEX = "CREATE UNIQUE INDEX uq_mailboxes_native ON mailboxes(provider, native_account_id) WHERE native_account_id IS NOT NULL"
CREATE_SERVICES_8 = """
CREATE TABLE services_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox_id INTEGER NOT NULL DEFAULT 1 REFERENCES mailboxes(id),
    domain TEXT NOT NULL,
    service_name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'scan',
    migration_status TEXT NOT NULL DEFAULT 'not_reviewed',
    notes TEXT NOT NULL DEFAULT '',
    dismissed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    importance_override TEXT,
    confirmed INTEGER NOT NULL DEFAULT 0,
    UNIQUE (mailbox_id, domain)
)"""


class RehearsalError(Exception):
    """`code` is a short identifier; never contains row content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --- identity helpers (the design, as code) -------------------------------------------------------------------------------
def message_key(provider: str, mailbox_key: str, native_id: str) -> str:
    if not _PART.match(provider) or not _PART.match(mailbox_key) or not native_id:
        raise ValueError("invalid message reference")
    if (provider, mailbox_key) == (LEGACY_PROVIDER, LEGACY_KEY):
        if ":" in native_id:
            raise ValueError("legacy Gmail ids never contain ':'")
        return native_id  # unchanged: existing rows stay valid
    return f"{provider}:{mailbox_key}:{native_id}"


def split_message_key(key: str) -> tuple[str, str, str] | None:
    """None for a legacy raw Gmail id; otherwise (provider, mailbox_key, native_id)."""
    if ":" not in key:
        return None
    provider, mailbox_key, native = key.split(":", 2)
    return provider, mailbox_key, native


def scoped_group_key(service: dict) -> str:
    """The vendor group of a service INSIDE its mailbox. Today's `group_key` knows only the vendor; this adds the mailbox so a
    decision applied to a group can never reach another mailbox's rows."""
    return f"mailbox:{service['mailbox_id']}|{group_key(service)}"


# --- reconciliation ---------------------------------------------------------------------------------------------------------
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


# --- the migration ----------------------------------------------------------------------------------------------------------
def _foreign_key_violations(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]


def migrate_to_schema8(conn: sqlite3.Connection, on_step=None) -> str:
    """Migrates a connection that is opened with isolation_level=None. Returns "migrated" or "already_schema_8". All or nothing:
    any error rolls back and leaves the database exactly as it was. `on_step(name)` is called after each step (tests inject failures)."""
    step = on_step or (lambda name: None)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_TO:
        return "already_schema_8"
    if version != SCHEMA_FROM:
        raise RehearsalError("unsupported_schema_version")
    conn.execute("PRAGMA foreign_keys = OFF")  # required for a table rebuild; cannot be changed inside a transaction
    for table in _KEYED_TABLES:
        if conn.execute(f"SELECT 1 FROM {table} WHERE message_id LIKE '%:%' LIMIT 1").fetchone():
            raise RehearsalError("message_id_contains_separator")
    violations_before = len(_foreign_key_violations(conn))
    old_seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='services'").fetchone()
    now = utcnow_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(CREATE_MAILBOXES)
        conn.execute(CREATE_NATIVE_INDEX)
        conn.execute("INSERT INTO mailboxes (id, provider, mailbox_key, legacy, status, created_at, updated_at) VALUES (1, ?, ?, 1, 'legacy', ?, ?)",
                     (LEGACY_PROVIDER, LEGACY_KEY, now, now))
        step("mailboxes")

        conn.execute(CREATE_SERVICES_8)
        cols = ", ".join(_SERVICE_COLUMNS)
        conn.execute(f"INSERT INTO services_new (id, mailbox_id, {cols}) SELECT id, 1, {cols} FROM services ORDER BY id")
        conn.execute("DROP TABLE services")
        conn.execute("ALTER TABLE services_new RENAME TO services")
        if old_seq is not None:  # AUTOINCREMENT must never hand out an id that was used before, even by a deleted row
            conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name='services'", (old_seq[0],))
            conn.execute("INSERT INTO sqlite_sequence (name, seq) SELECT 'services', ? WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name='services')", (old_seq[0],))
        step("services_rebuilt")

        for table in ("findings", "scans"):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN mailbox_id INTEGER")
            conn.execute(f"UPDATE {table} SET mailbox_id = 1")
        for table in ("findings", "scans"):
            conn.execute(f"CREATE TRIGGER {table}_default_mailbox AFTER INSERT ON {table} WHEN NEW.mailbox_id IS NULL "
                         f"BEGIN UPDATE {table} SET mailbox_id = 1 WHERE rowid = NEW.rowid; END")
        conn.execute("CREATE INDEX idx_findings_mailbox ON findings(mailbox_id)")
        conn.execute("CREATE INDEX idx_services_mailbox ON services(mailbox_id)")
        step("mailbox_columns")

        if len(_foreign_key_violations(conn)) > violations_before:
            raise RehearsalError("migration_created_foreign_key_violations")
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RehearsalError("integrity_check_failed")
        conn.execute(f"PRAGMA user_version = {SCHEMA_TO}")
        step("verified")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return "migrated"


# --- comparing before and after ---------------------------------------------------------------------------------------------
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
    """Differences that matter: nothing the user decided or the scans found may change. Empty list = identical."""
    diffs: list[str] = []
    for table, rows in before.items():
        if table == "services":
            keep = ["id", *_SERVICE_COLUMNS]
        elif table in ("findings", "scans"):
            keep = list(rows[0].keys()) if rows else None
        else:
            keep = list(rows[0].keys()) if rows else None
        if table not in after:
            diffs.append(f"{table}: table missing after")
        elif len(rows) != len(after[table]):
            diffs.append(f"{table}: row count {len(rows)} -> {len(after[table])}")
        elif keep and _project(rows, keep) != _project(after[table], keep):
            diffs.append(f"{table}: existing columns changed")
    for table in ("findings", "scans", "services"):
        if any(r["mailbox_id"] != 1 for r in after.get(table, [])):
            diffs.append(f"{table}: not every row assigned to the legacy mailbox")
    if [r["mailbox_key"] for r in after.get("mailboxes", [])] != [LEGACY_KEY]:
        diffs.append("mailboxes: expected exactly the legacy mailbox")
    return diffs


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
    copy_path: Path | None = None


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rehearse(source_db: Path, *, keep_copy: bool = False, on_step=None) -> RehearsalReport:
    """Dry run on a COPY. The source is opened read-only, copied with the backup API, and proven unchanged afterwards."""
    source_db = Path(source_db)
    sha_before = _sha(source_db)
    workdir = Path(tempfile.mkdtemp(prefix="numbertrace-rehearsal-"))
    copy = workdir / "copy.db"
    try:
        src = sqlite3.connect(f"file:{source_db.resolve().as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        conn = sqlite3.connect(copy, isolation_level=None)
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            before = _dump(conn)
            fk_before = len(_foreign_key_violations(conn))
            migrate_to_schema8(conn, on_step)
            after = _dump(conn)
            idem = migrate_to_schema8(conn) == "already_schema_8" and _dump(conn) == after
            report = RehearsalReport(
                ok=False, source_version=version, copy_version=conn.execute("PRAGMA user_version").fetchone()[0],
                tables_before={t: len(r) for t, r in before.items()}, tables_after={t: len(r) for t, r in after.items()},
                differences=compare(before, after), foreign_key_violations_before=fk_before,
                foreign_key_violations_after=len(_foreign_key_violations(conn)), idempotent=idem,
            )
        finally:
            conn.close()
        report.source_unchanged = _sha(source_db) == sha_before
        report.ok = (not report.differences and report.idempotent and report.source_unchanged and report.copy_version == SCHEMA_TO
                     and report.foreign_key_violations_after <= report.foreign_key_violations_before)
        if keep_copy:
            report.copy_path = copy
        return report
    finally:
        if not keep_copy:
            shutil.rmtree(workdir, ignore_errors=True)
