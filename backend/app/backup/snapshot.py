"""Safe local backup of the NumberTrace data folder (NumberTrace 1.0, milestone M4a).

Nothing in the application calls this yet: it is the safety net that a future database migration must take first. It never
chooses a location by itself: both the data folder and the backup folder are passed in explicitly.

Design rules, each enforced here and covered by tests:
  * The SQLite database is copied with SQLite's own online-backup API, never by copying the file. That yields a consistent
    snapshot even while the application is running, and also when the database is in WAL mode (committed data that still
    lives in the -wal file is included; a plain file copy would silently lose it). The snapshot is verified before it is kept.
  * Encrypted files (Gmail tokens, phone number, per-mailbox secrets) are copied BYTE FOR BYTE and are never decrypted: this
    module does not import or call any protector. Backups therefore contain exactly what is on disk, no more and no less.
  * One backup is one consistent set. The companion files are read before and after the database snapshot; if any of them
    changed in between, the attempt is repeated, and after the last attempt the backup is refused rather than risking a
    mixed state.
  * A backup is built in `<name>.partial` and only renamed to its final name once everything, including the manifest (written
    last), is on disk and verified. A crash leaves a `.partial` folder, which is recognisably incomplete, never a half backup.
  * An existing backup is never overwritten. A backup folder inside the data folder or inside a Git work tree is refused, so
    backups cannot end up in the repository or in a place the application itself might delete.
  * Unsafe situations are refused, not guessed at: no data folder, no database, an unreadable or corrupted database, a scan that
    is actively running.
  * The manifest holds only file names, sizes, hashes and per-table ROW COUNTS: no content, no email text, no secrets.

Restoring is deliberately conservative: a backup is restored into a NEW, empty folder, after it passed verification; the current data
folder is never overwritten by this module. See `docs` in the README ("Backups") for the stopped-application procedure.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app import __version__

FORMAT = 1
DB_NAME = "numbertrace.db"
SECRET_FILES = ("tokens.bin", "phone.bin")  # encrypted at rest by the application; copied as opaque bytes
SECRET_DIR = "mailbox-secrets"  # the neutral SecretStore's folder (M3); same treatment
MANIFEST = "manifest.json"
PARTIAL_SUFFIX = ".partial"
NAME_PREFIX = "numbertrace-backup-"
ACTIVE_SCAN_SECONDS = 60  # a "running" scan with a heartbeat this recent has a live worker


class BackupError(Exception):
    """`code` is a short, safe identifier; `str(error)` is just the code. Never contains file contents or secrets."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class BackupResult:
    path: Path
    manifest: dict


@dataclass
class VerifyReport:
    ok: bool
    problems: list[str] = field(default_factory=list)  # short codes; any entry means the backup must not be trusted
    warnings: list[str] = field(default_factory=list)  # worth knowing, not disqualifying
    manifest: dict | None = None


# --- helpers ----------------------------------------------------------------------------------------------------------
def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_inside(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


def _in_git_work_tree(path: Path) -> bool:
    return any((p / ".git").exists() for p in [path.resolve(), *path.resolve().parents])


def _tighten(path: Path, directory: bool) -> None:
    """Owner-only permissions where the platform supports them. On Windows the folder inherits the access rights of its parent:
    keep backups under your own user profile (see README)."""
    try:
        os.chmod(path, 0o700 if directory else 0o600)
    except OSError:
        pass


def _write_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _companion_files(data_dir: Path) -> dict[str, bytes]:
    """The opaque files that belong with the database, read as raw bytes (never decrypted)."""
    found: dict[str, bytes] = {}
    for name in SECRET_FILES:
        p = data_dir / name
        if p.is_file():
            found[name] = p.read_bytes()
    folder = data_dir / SECRET_DIR
    if folder.is_dir():
        for p in sorted(folder.rglob("*")):
            if p.is_file() and not p.name.endswith(".tmp"):
                found[f"{SECRET_DIR}/{p.relative_to(folder).as_posix()}"] = p.read_bytes()
    return found


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}


def _open_source(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True, timeout=10)


def _check_source(conn: sqlite3.Connection, now: datetime) -> tuple[int, int]:
    """Refuses a database that is unreadable, corrupted or in the middle of a scan. Returns (schema version, stale running scans)."""
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("database_corrupted")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        running = conn.execute("SELECT heartbeat_at, started_at FROM scans WHERE status='running'").fetchall()
    except sqlite3.Error:
        raise BackupError("database_unreadable") from None
    cutoff = (now - timedelta(seconds=ACTIVE_SCAN_SECONDS)).isoformat(timespec="seconds")
    live = [r for r in running if (r[0] or r[1] or "") >= cutoff]
    if live:
        raise BackupError("scan_running")  # evidence and the message cache are mid-update: wait for the scan or stop the app
    return version, len(running) - len(live)


# --- create -----------------------------------------------------------------------------------------------------------
def check_destination(data_dir: Path, backup_root: Path) -> None:
    if _is_inside(backup_root, data_dir) or _is_inside(data_dir, backup_root):
        raise BackupError("unsafe_destination")  # a backup must live apart from the data it protects
    if _in_git_work_tree(backup_root):
        raise BackupError("unsafe_destination")  # never inside a Git work tree: it could be committed or pushed


def create_backup(data_dir: Path, backup_root: Path, *, now: datetime | None = None, name_token: str | None = None,
                  attempts: int = 3, _during_snapshot=None) -> BackupResult:
    """Takes one consistent, verified backup of `data_dir` into a new folder under `backup_root`. Read-only for `data_dir`."""
    data_dir, backup_root = Path(data_dir), Path(backup_root)
    now = now or datetime.now(UTC)
    if not data_dir.is_dir():
        raise BackupError("data_dir_missing")
    check_destination(data_dir, backup_root)
    db = data_dir / DB_NAME
    if not db.is_file():
        raise BackupError("database_missing")

    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    name = f"{NAME_PREFIX}{stamp}-{name_token or uuid.uuid4().hex[:8]}"
    final, partial = backup_root / name, backup_root / (name + PARTIAL_SUFFIX)
    if final.exists() or partial.exists():
        raise BackupError("backup_exists")  # never overwrite
    backup_root.mkdir(parents=True, exist_ok=True)
    _tighten(backup_root, True)

    src = None
    try:
        src = _open_source(db)
        version, stale_running = _check_source(src, now)
        partial.mkdir(mode=0o700)
        _tighten(partial, True)

        for attempt in range(max(attempts, 1)):
            before = _companion_files(data_dir)
            target = partial / DB_NAME
            target.unlink(missing_ok=True)
            dest = sqlite3.connect(target)
            try:
                src.backup(dest)  # SQLite's online backup: consistent, includes WAL content
                dest.execute("PRAGMA journal_mode=DELETE")
            finally:
                dest.close()
            if _during_snapshot:
                _during_snapshot(attempt)  # test hook: lets a test change a file mid-backup
            after = _companion_files(data_dir)
            if before == after:
                break
        else:
            raise BackupError("data_changed_during_backup")

        copy = sqlite3.connect(f"file:{(partial / DB_NAME).as_posix()}?mode=ro", uri=True)
        try:
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or copy.execute("PRAGMA user_version").fetchone()[0] != version:
                raise BackupError("snapshot_invalid")
            counts = _table_counts(copy)
        finally:
            copy.close()

        files = []
        for rel, data in before.items():
            dest_path = partial / rel
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            _tighten(dest_path.parent, True)
            _write_file(dest_path, data)
            files.append({"path": rel, "bytes": len(data), "sha256": _sha256(data)})
        db_bytes = (partial / DB_NAME).read_bytes()
        manifest = {
            "format": FORMAT, "complete": True, "created_at": now.isoformat(timespec="seconds"), "app_version": __version__,
            "schema_version": version,
            "database": {"path": DB_NAME, "bytes": len(db_bytes), "sha256": _sha256(db_bytes), "integrity": "ok", "tables": counts},
            "files": sorted(files, key=lambda f: f["path"]),
            "absent": [n for n in SECRET_FILES if n not in before],
            "stale_running_scans": stale_running,
        }
        _write_file(partial / MANIFEST, json.dumps(manifest, indent=1, sort_keys=True).encode("utf-8"))  # written LAST
        for p in partial.rglob("*"):
            _tighten(p, p.is_dir())
        if final.exists():
            raise BackupError("backup_exists")
        os.rename(partial, final)  # the atomic step: before it there is no backup, after it a complete one
        return BackupResult(final, manifest)
    except BackupError:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    except (OSError, sqlite3.Error):
        shutil.rmtree(partial, ignore_errors=True)
        raise BackupError("backup_failed") from None
    finally:
        if src is not None:
            src.close()


# --- verify -----------------------------------------------------------------------------------------------------------
def verify_backup(path: Path) -> VerifyReport:
    """Checks a backup folder without trusting it: complete, every file present with the recorded size and hash, nothing
    unexpected, and a database that passes SQLite's integrity check with the recorded schema version and row counts."""
    path = Path(path)
    if not path.is_dir():
        return VerifyReport(False, ["backup_missing"])
    if path.name.endswith(PARTIAL_SUFFIX):
        return VerifyReport(False, ["incomplete_partial"])
    manifest_path = path / MANIFEST
    if not manifest_path.is_file():
        return VerifyReport(False, ["incomplete_no_manifest"])
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        listed = {f["path"]: f for f in manifest["files"]}
        db_info, schema = manifest["database"], manifest["schema_version"]
        if manifest.get("format") != FORMAT or manifest.get("complete") is not True:
            return VerifyReport(False, ["incomplete_manifest"], manifest=manifest)
    except (ValueError, KeyError, TypeError):
        return VerifyReport(False, ["manifest_invalid"])
    problems, warnings = [], []
    for rel, info in listed.items():
        p = path / rel
        if not p.is_file():
            problems.append("file_missing")
        else:
            data = p.read_bytes()
            if len(data) != info["bytes"] or _sha256(data) != info["sha256"]:
                problems.append("file_changed")
    db = path / DB_NAME
    if not db.is_file():
        problems.append("database_missing")
    else:
        data = db.read_bytes()
        if len(data) != db_info["bytes"] or _sha256(data) != db_info["sha256"]:
            problems.append("database_changed")
        else:
            try:
                conn = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)
                try:
                    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        problems.append("database_corrupted")
                    if conn.execute("PRAGMA user_version").fetchone()[0] != schema:
                        problems.append("schema_version_mismatch")
                    if _table_counts(conn) != db_info["tables"]:
                        problems.append("row_counts_mismatch")
                    if conn.execute("PRAGMA foreign_key_check").fetchall():
                        warnings.append("foreign_key_violations_present")  # as in the source: informational, not a backup defect
                finally:
                    conn.close()
            except sqlite3.Error:
                problems.append("database_unreadable")
    expected = set(listed) | {DB_NAME, MANIFEST}
    present = {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()}
    if present - expected:
        problems.append("unexpected_file")
    return VerifyReport(not problems, sorted(set(problems)), warnings, manifest)


# --- restore ----------------------------------------------------------------------------------------------------------
def restore_backup(backup_dir: Path, target_dir: Path) -> Path:
    """Restores a verified backup into a NEW (or empty) folder. Never overwrites an existing data folder: swapping the restored
    folder in is a deliberate, manual step done while the application is stopped. Returns the target folder."""
    backup_dir, target_dir = Path(backup_dir), Path(target_dir)
    report = verify_backup(backup_dir)
    if not report.ok:
        raise BackupError("backup_invalid")
    if _is_inside(target_dir, backup_dir) or _is_inside(backup_dir, target_dir):
        raise BackupError("unsafe_destination")
    if target_dir.exists() and (not target_dir.is_dir() or any(target_dir.iterdir())):
        raise BackupError("restore_target_not_empty")
    staging = target_dir.with_name(target_dir.name + ".restoring-" + uuid.uuid4().hex[:6])
    try:
        staging.mkdir(parents=True, mode=0o700)
        manifest = report.manifest
        for rel in [DB_NAME, *[f["path"] for f in manifest["files"]]]:
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            _write_file(dest, (backup_dir / rel).read_bytes())
        for rel, expected in [(DB_NAME, manifest["database"]["sha256"]), *[(f["path"], f["sha256"]) for f in manifest["files"]]]:
            if _sha256((staging / rel).read_bytes()) != expected:
                raise BackupError("restore_verification_failed")
        if target_dir.exists():
            target_dir.rmdir()
        os.rename(staging, target_dir)
        return target_dir
    except BackupError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        raise BackupError("restore_failed") from None


def list_backups(backup_root: Path) -> list[dict]:
    """What is in a backup folder, newest first, with a cheap completeness flag (use verify_backup for the real check)."""
    root = Path(backup_root)
    if not root.is_dir():
        return []
    out = []
    for p in sorted((x for x in root.iterdir() if x.is_dir() and x.name.startswith(NAME_PREFIX)), reverse=True):
        out.append({"name": p.name, "complete": not p.name.endswith(PARTIAL_SUFFIX) and (p / MANIFEST).is_file()})
    return out
