"""The rehearsal WORKFLOW: prove the migration on a disposable copy made from a VERIFIED BACKUP, never from the live database.

  1. the backup must pass full verification and be a schema-7 backup;
  2. the backup must not sit in the real data folder, inside the data folder, or in a Git work tree, and the report must go to a NEW file
     outside all of those;
  3. the backup's database is copied (read-only) to a temporary folder, migrated there, compared with the original, put through rollback and retry
     drills at every step, and deleted again;
  4. the backup is shown to be unchanged afterwards, and a privacy-safe report is written: counts, booleans and short codes only. No email text,
     notes, tokens, phone numbers or domain names.

Running this against a backup that contains your actual personal data needs your separate, explicit authorization: this module never decides
that for you and is never run automatically.
"""

import json
import os
from pathlib import Path

from app.backup.snapshot import DB_NAME, verify_backup
from app.rehearsal.schema8 import RehearsalError, rehearse
from app.schema_migration import common
from app.schema_migration.common import Report


def rehearse_backup(backup_dir: Path, report_path: Path, *, rollback_drill: bool = True) -> Report:
    backup_dir, report_path = Path(backup_dir), Path(report_path)
    report = Report()
    add = report.add

    unsafe_backup = common.is_production_path(backup_dir) or common.in_git_work_tree(backup_dir)
    if not add("backup_location", not unsafe_backup, "The backup is outside the real data folder and any Git work tree." if not unsafe_backup else "The backup is inside the real data folder or a Git work tree.",
               "Keep backups under your user profile, apart from the data folder and the repository."):
        return report
    unsafe_report = (report_path.exists() or common.is_production_path(report_path) or common.in_git_work_tree(report_path)
                     or common.inside(report_path, backup_dir))
    if not add("report_location", not unsafe_report, "The report goes to a new file outside the data folder, the backup and any Git work tree." if not unsafe_report else
               "The report path exists, or is inside the data folder, the backup or a Git work tree.", "Choose a new file path under your user profile."):
        return report

    verified = verify_backup(backup_dir)
    if not add("backup_verified", verified.ok, "The backup passed full verification." if verified.ok else f"The backup is NOT usable: {', '.join(verified.problems)}.",
               "Create and verify a fresh backup first (python -m app.backup create / verify)."):
        return report
    if not add("backup_schema", verified.manifest["schema_version"] == 7, "The backup is a schema-7 backup.", "Rehearse only a schema-7 backup."):
        return report

    db = backup_dir / DB_NAME
    before = common.sha256_file(db)
    try:
        outcome = rehearse(db, drill_rollback=rollback_drill)
    except RehearsalError as exc:
        add("rehearsal", False, f"The rehearsal refused the backup database ({exc.code}).", "Do not migrate. Investigate or take a new backup.")
        return report
    for name, passed in outcome.checks.items():
        add(f"rehearsal_{name}", passed, name.replace("_", " ") + (" passed." if passed else " FAILED."), "Do not migrate: the rehearsal found a problem.")
    for step, passed in outcome.rollback_drills.items():
        add(f"rollback_drill_{step}", passed, f"A failure injected after '{step}' rolled back completely and the retry succeeded." if passed else f"Rollback drill '{step}' FAILED.", "Do not migrate.")
    for warning in outcome.warnings:
        add(warning, False, warning.replace("_", " ") + ".", "Review before migrating.", warning=True)

    still_verified = verify_backup(backup_dir).ok and common.sha256_file(db) == before
    add("backup_unchanged", still_verified, "The backup is byte-for-byte unchanged by the rehearsal.", "The backup was altered: take a new one.")

    summary = {"ok": report.ok, "backup": backup_dir.name, "backup_created_at": verified.manifest["created_at"], "rehearsal": outcome.public(),
               "checks": [{"name": c.name, "ok": c.ok, "warning": c.warning} for c in report.checks]}
    report_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(report_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1, sort_keys=True)
        fh.write("\n")
    return report
