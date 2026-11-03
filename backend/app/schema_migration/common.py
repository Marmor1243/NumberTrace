"""Shared building blocks for the controlled schema 7 -> 8 migration (NumberTrace 1.0, milestone M4c).

Everything here is READ-ONLY with respect to the databases it is pointed at, and every output is limited to names, counts, hashes and short
codes: no email text, notes, tokens, phone numbers or domain names ever reach a report or the terminal.
"""

import hashlib
import json
import os
import socket
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from app.db import _real_data_folders

PRODUCTION_PHRASE = "MIGRATE-MY-REAL-DATA-TO-SCHEMA-8"  # typed by the user, deliberately; never the default of anything
LAUNCHER_STATE_DIR = Path(__file__).resolve().parents[3] / ".nt"  # where `nt` records the servers it started


@dataclass
class Check:
    name: str
    ok: bool
    message: str  # short and free of content; says what was found
    fix: str = ""  # what to do about it when ok is False
    warning: bool = False  # a failed warning does not block


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, ok: bool, message: str, fix: str = "", warning: bool = False) -> bool:
        self.checks.append(Check(name, ok, message, fix, warning))
        return ok

    @property
    def ok(self) -> bool:
        return all(c.ok or c.warning for c in self.checks)

    def public(self) -> dict:
        return {"ok": self.ok, "checks": [{"name": c.name, "ok": c.ok, "message": c.message, "fix": c.fix, "warning": c.warning} for c in self.checks]}


def is_production_path(path: Path) -> bool:
    """Is this path the application's real data folder (the default one or the configured one), or inside it?"""
    resolved = Path(path).resolve()
    return any(folder == resolved or folder in resolved.parents or resolved in folder.parents for folder in _real_data_folders())


def inside(child: Path, parent: Path) -> bool:
    child, parent = Path(child).resolve(), Path(parent).resolve()
    return child == parent or parent in child.parents


def in_git_work_tree(path: Path) -> bool:
    p = Path(path).resolve()
    return any((q / ".git").exists() for q in [p, *p.parents])


def open_readonly(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True, timeout=5)


def fingerprint(conn: sqlite3.Connection) -> str:
    """A hash of the complete logical content (schema version, every table's rows in a fixed order, the AUTOINCREMENT counters).
    Two databases with the same fingerprint hold the same data. Only the hash leaves this function, never content."""
    h = hashlib.sha256()
    h.update(f"user_version={conn.execute('PRAGMA user_version').fetchone()[0]}".encode())
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    for name in names:
        h.update(f"\n#{name}".encode())
        for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid' if name != "sqlite_sequence" else 'SELECT * FROM "sqlite_sequence" ORDER BY name'):
            h.update(repr(row).encode("utf-8", errors="replace"))
    return h.hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- is the application running? -------------------------------------------------------------------------------------------------
def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """Something is listening there. Any listener counts: NumberTrace's backend must not be running during a migration."""
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE: enough to ask "has it exited?"; cannot terminate anything
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # signal 0 only tests for existence on POSIX
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def launcher_pids(state_dir: Path) -> list[int]:
    """Process ids the `nt` launcher recorded as started by it (empty if there is no readable record)."""
    state = Path(state_dir) / "state.json"
    if not state.is_file():
        return []
    try:
        data = json.loads(state.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    found: list[int] = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("pid", "listenPid") and isinstance(value, int):
                    found.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return sorted({p for p in found if p > 0})


def running_launcher_pids(state_dir: Path) -> list[int]:
    return [p for p in launcher_pids(state_dir) if _process_alive(p)]
