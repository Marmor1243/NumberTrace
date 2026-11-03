"""SQLite access and versioned migrations (PRAGMA user_version).

v1 = the original v0.1 schema. v2 = v0.2: persistent services + migration tracking, per-message findings
(doubles as the incremental-scan cache) and richer scan progress. Migrations never drop or rewrite user data;
the old `accounts`/`evidence` tables are kept as a read-only archive.
"""

import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    sample_size INTEGER NOT NULL,
    messages_examined INTEGER NOT NULL DEFAULT 0,
    accounts_found INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_message TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    service_name TEXT NOT NULL,
    level TEXT NOT NULL,
    kinds TEXT NOT NULL,
    email_count INTEGER NOT NULL,
    first_seen TEXT,
    last_seen TEXT,
    UNIQUE (scan_id, domain)
);
CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    message_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    sent_at TEXT,
    kind TEXT NOT NULL,
    level TEXT NOT NULL,
    rule TEXT NOT NULL,
    hint TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SCHEMA_V2 = """
ALTER TABLE scans ADD COLUMN mode TEXT NOT NULL DEFAULT 'quick';
ALTER TABLE scans ADD COLUMN period TEXT;
ALTER TABLE scans ADD COLUMN phase TEXT;
ALTER TABLE scans ADD COLUMN messages_listed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN messages_cached INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN messages_failed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN full_fetched INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN matching_enabled INTEGER NOT NULL DEFAULT 0;

CREATE TABLE services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain TEXT NOT NULL UNIQUE,
    service_name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'scan',
    migration_status TEXT NOT NULL DEFAULT 'not_reviewed',
    notes TEXT NOT NULL DEFAULT '',
    dismissed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE findings (
    message_id TEXT PRIMARY KEY,
    service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    scan_id INTEGER REFERENCES scans(id) ON DELETE SET NULL,
    version INTEGER NOT NULL,
    kind TEXT NOT NULL,
    level TEXT NOT NULL,
    rule TEXT NOT NULL,
    hint TEXT,
    detail TEXT,
    subject TEXT NOT NULL,
    sent_at TEXT
);
CREATE INDEX idx_findings_service ON findings(service_id);
CREATE TABLE seen_messages (
    message_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL
);
"""


SCHEMA_V3 = """
ALTER TABLE scans ADD COLUMN comprehensive INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN discovered INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN estimate_hits INTEGER;
ALTER TABLE scans ADD COLUMN mailbox_total INTEGER;
ALTER TABLE scans ADD COLUMN metadata_only INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN skipped_limit INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN pending_retry INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN full_failed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN new_services INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN updated_services INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN services_total INTEGER;
ALTER TABLE scans ADD COLUMN queries_total INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN queries_done INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN warnings TEXT;
CREATE TABLE message_failures (
    message_id TEXT PRIMARY KEY,
    stage TEXT NOT NULL,
    code TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    last_scan_id INTEGER,
    updated_at TEXT NOT NULL
)
"""


SCHEMA_V4 = """
ALTER TABLE findings ADD COLUMN context TEXT;
CREATE TABLE finding_feedback (
    message_id TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
ALTER TABLE scans ADD COLUMN heartbeat_at TEXT
"""


SCHEMA_V6 = """
ALTER TABLE services ADD COLUMN importance_override TEXT;
ALTER TABLE services ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 0;
CREATE TABLE reanalysis_issues (
    message_id TEXT PRIMARY KEY,
    service_id INTEGER,
    code TEXT NOT NULL,
    detail TEXT,
    job_id INTEGER,
    updated_at TEXT NOT NULL
)
"""


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _run(conn: sqlite3.Connection, script: str) -> None:
    """Statement-by-statement (executescript would silently COMMIT our migration transaction)."""
    for statement in script.split(";"):
        if statement.strip():
            conn.execute(statement)


def _m1(conn: sqlite3.Connection) -> None:
    _run(conn, SCHEMA_V1)  # IF NOT EXISTS: a no-op on a v0.1 database


def _m2(conn: sqlite3.Connection) -> None:
    _run(conn, SCHEMA_V2)
    # Carry the latest completed v0.1 scan forward. Old "explicit"/"possible" labels were never compared with a
    # configured number, so they are demoted to "phone related"; the unmatched hint is dropped so it can't mislead.
    latest = conn.execute("SELECT id FROM scans WHERE status='completed' ORDER BY id DESC LIMIT 1").fetchone()
    if not latest:
        return
    now = utcnow_iso()
    for acc in conn.execute("SELECT * FROM accounts WHERE scan_id=?", (latest[0],)).fetchall():
        conn.execute(
            "INSERT OR IGNORE INTO services (domain, service_name, source, created_at, updated_at) VALUES (?,?,?,?,?)",
            (acc[2], acc[3], "scan", now, now),
        )
        sid = conn.execute("SELECT id FROM services WHERE domain=?", (acc[2],)).fetchone()[0]
        for ev in conn.execute("SELECT message_id, subject, sent_at, kind, level FROM evidence WHERE account_id=?", (acc[0],)):
            phoney = ev[4] in ("explicit", "possible")
            conn.execute(
                "INSERT OR IGNORE INTO findings (message_id, service_id, scan_id, version, kind, level, rule, subject, sent_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (ev[0], sid, latest[0], 1, ev[3], "phone_related" if phoney else "discovered",
                 "legacy_phone_related" if phoney else "account_email", ev[1], ev[2]),
            )


def _m3(conn: sqlite3.Connection) -> None:
    """v0.3: honest coverage statistics and a ledger of messages that could not be processed."""
    _run(conn, SCHEMA_V3)
    # Backfill from what v0.2 recorded. For finished scans, unique candidates = checked + reused + unreadable
    # (verified against Gmail for the real deep scans). Old scans never exposed per-scan failure detail.
    conn.execute("UPDATE scans SET discovered = messages_examined + messages_cached + messages_failed WHERE mode != 'quick' OR status = 'completed'")
    conn.execute("UPDATE scans SET services_total = (SELECT COUNT(*) FROM services WHERE dismissed = 0) WHERE status IN ('completed','cancelled')")
    conn.execute("UPDATE scans SET warnings = '[\"unreadable\"]' WHERE status = 'completed' AND messages_failed > 0")


def _m4(conn: sqlite3.Connection) -> None:
    """v0.3.1: association context per finding (NULL = classified before contexts existed, i.e. needs re-analysis),
    user feedback on findings (kept apart from findings so rescans never overwrite it), scan heartbeat."""
    _run(conn, SCHEMA_V4)


def _m5(conn: sqlite3.Connection) -> None:
    """v0.3.3: marketing-aware classification (analyzer version 5). Rules only got stricter, so mail already judged
    "not account related" stays that way, and security findings are carried forward. Findings whose kind marketing could
    have corrupted (registration / verification / account activity) keep their older version and are therefore
    marked "needs re-analysis" instead of being silently reclassified. Nothing is deleted."""
    conn.execute("UPDATE seen_messages SET version = 5 WHERE version = 4")
    conn.execute("UPDATE findings SET version = 5 WHERE version = 4 AND kind = 'security' AND context IS NOT NULL")


def _m6(conn: sqlite3.Connection) -> None:
    """v0.4.0: user-managed priority override and "this is my account" flag on services (NULL / 0 = automatic, so every
    existing row keeps behaving as before), plus the reason a finding is still stale after a re-analysis. Statuses, notes,
    feedback and findings are untouched."""
    _run(conn, SCHEMA_V6)


SCHEMA_V7 = """
ALTER TABLE findings ADD COLUMN meta TEXT
"""


def _m7(conn: sqlite3.Connection) -> None:
    """v0.4.4: how a finding was attributed (privacy-relay sender, display name, signals) and whether SMS security is
    mentioned, kept apart from the resolved service. Analyzer version 6 widens phone-linking wording, so only findings that
    could now be classified differently (a plain "discovered" account email) keep version 5 and are flagged "needs
    re-analysis". Findings that already carry phone evidence, and promotional mail, are carried forward unchanged
    because the new rules cannot lower them. The message cache is carried forward too, so no full rescan is forced.
    Nothing is deleted, moved or reclassified here."""
    _run(conn, SCHEMA_V7)
    conn.execute("UPDATE seen_messages SET version = 6 WHERE version = 5")
    conn.execute(
        "UPDATE findings SET version = 6 WHERE version = 5 AND context IS NOT NULL "
        "AND (level != 'discovered' OR context = 'marketing' OR kind = 'marketing')"
    )


MIGRATIONS = [_m1, _m2, _m3, _m4, _m5, _m6, _m7]
LATEST_VERSION = len(MIGRATIONS)  # what normal startup migrates to. Deliberately still 7: see the schema 8 gate below.


def _m8(conn: sqlite3.Connection) -> None:
    """v8 (NumberTrace 1.0): mailbox-aware services, findings and scans. GATED, see `init_db` and `app.db_schema8`."""
    from app import db_schema8

    db_schema8.check_preconditions(conn)
    db_schema8.apply_schema8(conn)


FUTURE_MIGRATIONS = [_m8]  # implemented and tested, but NOT part of normal startup
SCHEMA8_VERSION = LATEST_VERSION + 1
SCHEMA8_GATE_ENV = "NUMBERTRACE_ALLOW_SCHEMA8_MIGRATION"
SCHEMA8_GATE_VALUE = "disposable-database-only"


class Schema8NotAuthorized(Exception):
    """Raised instead of migrating when the schema 8 opt-in is missing or the database is in the application's real data folder."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _real_data_folders() -> list[Path]:
    from app.config import BACKEND_DIR, get_settings

    folders = [BACKEND_DIR / ".data"]
    try:
        folders.append(get_settings().data_dir)
    except Exception:  # noqa: BLE001 - an unreadable configuration must never weaken the gate
        pass
    return [f.resolve() for f in folders]


def _authorize_schema8(path: Path) -> None:
    """Two independent conditions, both required: an explicit opt-in in the environment, AND a file that is not inside the real data
    folder (the default one or the configured one). Normal startup passes neither, so it can never reach schema 8."""
    if os.environ.get(SCHEMA8_GATE_ENV) != SCHEMA8_GATE_VALUE:
        raise Schema8NotAuthorized("schema8_not_enabled")
    resolved = Path(path).resolve()
    if any(folder == resolved or folder in resolved.parents for folder in _real_data_folders()):
        raise Schema8NotAuthorized("real_data_folder_refused")


def init_db(path: Path, *, target_version: int = LATEST_VERSION) -> None:
    """Creates or upgrades the database to `target_version` (default: the current production version, 7).

    `target_version=8` exists for rehearsals on DISPOSABLE databases only and is refused unless the opt-in environment variable is
    set and `path` is outside the application's data folder. A database that is already at (or above) the target is left alone."""
    if target_version not in (LATEST_VERSION, SCHEMA8_VERSION):
        raise ValueError("unsupported target schema version")
    if target_version > LATEST_VERSION:
        _authorize_schema8(path)
    migrations = MIGRATIONS + FUTURE_MIGRATIONS[: target_version - LATEST_VERSION]
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")  # explicit: the table rebuild in migration 8 needs it, whatever SQLite was compiled with
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= target_version:
            return
        has_data = conn.execute("SELECT 1 FROM sqlite_master WHERE name='scans'").fetchone() is not None
        if has_data:  # never touch real data without a restore point
            conn.close()
            backup = path.with_name(f"{path.name}.bak-v{version}")
            if not backup.exists():
                shutil.copy2(path, backup)
            conn = sqlite3.connect(path, timeout=10, isolation_level=None)
            conn.execute("PRAGMA foreign_keys = OFF")  # a NEW connection: the setting above belonged to the one that was closed for the backup copy
        for number, migrate in enumerate(migrations, start=1):
            if version < number:
                conn.execute("BEGIN")
                try:
                    migrate(conn)
                    conn.execute(f"PRAGMA user_version = {number}")
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
    finally:
        conn.close()


@contextmanager
def connection(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
