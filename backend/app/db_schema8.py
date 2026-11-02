"""Schema 8: the mailbox-aware database (NumberTrace 1.0, milestone M4b).

THIS MIGRATION IS GATED. `LATEST_VERSION` in `db.py` is still 7, so normal application startup never runs it, on any database. It
only runs through `init_db(path, target_version=8)`, which refuses unless an explicit opt-in is set and the file is not inside the
application's real data folder (see `db.py`). Authorizing it for real use is a separate, deliberate step.

What it does, in the caller's single transaction (all or nothing; the caller sets `user_version`):

  mailboxes       NEW. id, provider, mailbox_key (opaque; "default" for the existing Gmail), native_account_id (the provider's own
                  stable id once verified, else NULL), display_address (a label only), legacy flag, status, timestamps.
                  UNIQUE(provider, mailbox_key) and a partial UNIQUE(provider, native_account_id). One row is created: id 1, gmail/default.
  services        REBUILT: + mailbox_id NOT NULL DEFAULT 1 (REFERENCES mailboxes), and UNIQUE(domain) becomes UNIQUE(mailbox_id, domain).
                  Every row keeps its id and every column; all go to mailbox 1. AUTOINCREMENT's counter is preserved so a retired id is
                  never handed out again.
  findings, scans + mailbox_id, backfilled to 1; a trigger fills any row written without one (so code that does not know about
                  mailboxes yet keeps writing correct rows).
  everything else UNCHANGED (message-keyed tables are separated by their keys, see `app.mail.keys`).

Nothing is merged, nothing is deleted, no credential is touched. The preconditions below reject any database that is not exactly a clean
schema 7 (unknown layout, a scan in progress, ids that already look namespaced, damage) BEFORE anything is changed.
"""

import sqlite3
from datetime import UTC, datetime, timedelta

from app.mail.keys import LEGACY_MAILBOX_KEY, LEGACY_MAILBOX_ROW_ID, LEGACY_PROVIDER

SCHEMA_VERSION = 8
_KEYED_TABLES = ("findings", "seen_messages", "message_failures", "finding_feedback", "reanalysis_issues")
SERVICE_COLUMNS = ["domain", "service_name", "source", "migration_status", "notes", "dismissed", "created_at", "updated_at",
                   "importance_override", "confirmed"]
_EXPECTED_COLUMNS = {
    "services": {"id", *SERVICE_COLUMNS},
    "findings": {"message_id", "service_id", "scan_id", "version", "kind", "level", "rule", "hint", "detail", "subject", "sent_at", "context", "meta"},
}
_REQUIRED_TABLES = ("scans", "services", "findings", "seen_messages", "message_failures", "finding_feedback", "reanalysis_issues", "settings")
ACTIVE_SCAN_SECONDS = 60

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


class Schema8Error(Exception):
    """`code` is a short identifier. Never contains row content, ids or secrets."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def foreign_key_violations(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}


def check_preconditions(conn: sqlite3.Connection, now: datetime | None = None) -> None:
    """Rejects anything that is not a clean schema 7. Reads only; raises Schema8Error with a short code."""
    if conn.execute("PRAGMA user_version").fetchone()[0] != 7:
        raise Schema8Error("unsupported_schema_version")
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if any(t not in tables for t in _REQUIRED_TABLES):
        raise Schema8Error("unexpected_schema")
    if "mailboxes" in tables or "services_new" in tables:
        raise Schema8Error("inconsistent_state")  # half-applied or hand-edited: never guess
    for table, expected in _EXPECTED_COLUMNS.items():
        if _columns(conn, table) != expected:
            raise Schema8Error("unexpected_schema")
    if "mailbox_id" in _columns(conn, "scans"):
        raise Schema8Error("inconsistent_state")
    if conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise Schema8Error("foreign_keys_must_be_off")  # a table rebuild requires it, and it cannot change inside a transaction
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise Schema8Error("integrity_check_failed")
    cutoff = ((now or datetime.now(UTC)) - timedelta(seconds=ACTIVE_SCAN_SECONDS)).isoformat(timespec="seconds")
    for heartbeat, started in conn.execute("SELECT heartbeat_at, started_at FROM scans WHERE status='running'"):
        if (heartbeat or started or "") >= cutoff:
            raise Schema8Error("scan_running")
    for table in _KEYED_TABLES:
        if conn.execute(f"SELECT 1 FROM {table} WHERE message_id LIKE '%:%' LIMIT 1").fetchone():
            raise Schema8Error("message_id_contains_separator")


def apply_schema8(conn: sqlite3.Connection, on_step=None, now_iso: str | None = None) -> None:
    """The migration steps. The CALLER owns the transaction (BEGIN ... COMMIT/ROLLBACK) and sets `user_version`, so a failure here
    leaves nothing behind. `on_step(name)` is called after each step; tests use it to inject failures."""
    step = on_step or (lambda name: None)
    from app.db import utcnow_iso

    now = now_iso or utcnow_iso()
    violations_before = len(foreign_key_violations(conn))
    old_seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='services'").fetchone()

    conn.execute(CREATE_MAILBOXES)
    conn.execute(CREATE_NATIVE_INDEX)
    conn.execute("INSERT INTO mailboxes (id, provider, mailbox_key, legacy, status, created_at, updated_at) VALUES (?, ?, ?, 1, 'legacy', ?, ?)",
                 (LEGACY_MAILBOX_ROW_ID, LEGACY_PROVIDER, LEGACY_MAILBOX_KEY, now, now))
    step("mailboxes")

    conn.execute(CREATE_SERVICES_8)
    cols = ", ".join(SERVICE_COLUMNS)
    conn.execute(f"INSERT INTO services_new (id, mailbox_id, {cols}) SELECT id, {LEGACY_MAILBOX_ROW_ID}, {cols} FROM services ORDER BY id")
    conn.execute("DROP TABLE services")
    conn.execute("ALTER TABLE services_new RENAME TO services")
    if old_seq is not None:  # AUTOINCREMENT must never hand out an id that was used before, even by a deleted row
        conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name='services'", (old_seq[0],))
        conn.execute("INSERT INTO sqlite_sequence (name, seq) SELECT 'services', ? WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name='services')",
                     (old_seq[0],))
    step("services_rebuilt")

    for table in ("findings", "scans"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN mailbox_id INTEGER")
        conn.execute(f"UPDATE {table} SET mailbox_id = {LEGACY_MAILBOX_ROW_ID}")
        conn.execute(f"CREATE TRIGGER {table}_default_mailbox AFTER INSERT ON {table} WHEN NEW.mailbox_id IS NULL "
                     f"BEGIN UPDATE {table} SET mailbox_id = {LEGACY_MAILBOX_ROW_ID} WHERE rowid = NEW.rowid; END")
    conn.execute("CREATE INDEX idx_findings_mailbox ON findings(mailbox_id)")
    conn.execute("CREATE INDEX idx_services_mailbox ON services(mailbox_id)")
    step("mailbox_columns")

    if len(foreign_key_violations(conn)) > violations_before:
        raise Schema8Error("migration_created_foreign_key_violations")
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise Schema8Error("integrity_check_failed")
    step("verified")
