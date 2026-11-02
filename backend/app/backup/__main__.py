"""Command line for the backup tools. Every path is explicit: nothing defaults to the real data folder.

    python -m app.backup create  --data-dir <data folder> --backup-dir <where backups go>
    python -m app.backup verify  <backup folder>
    python -m app.backup restore <backup folder> --target <new, empty folder>

Output is limited to names, counts and short codes. Stop the application first (`nt stop`) when you can: the database snapshot is
consistent either way, but a stopped application also guarantees that the encrypted companion files cannot change meanwhile.
"""

import argparse
import sys
from pathlib import Path

from app.backup.snapshot import BackupError, create_backup, restore_backup, verify_backup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.backup", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create")
    c.add_argument("--data-dir", required=True, type=Path)
    c.add_argument("--backup-dir", required=True, type=Path)
    v = sub.add_parser("verify")
    v.add_argument("backup", type=Path)
    r = sub.add_parser("restore")
    r.add_argument("backup", type=Path)
    r.add_argument("--target", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            result = create_backup(args.data_dir, args.backup_dir)
            tables = result.manifest["database"]["tables"]
            print(f"Backup created: {result.path}")
            print(f"  schema {result.manifest['schema_version']}, {len(result.manifest['files'])} encrypted file(s) copied unchanged, "
                  f"{sum(tables.values())} database rows in {len(tables)} tables")
            report = verify_backup(result.path)
            print("  verified: " + ("OK" if report.ok else "FAILED " + ", ".join(report.problems)))
            return 0 if report.ok else 1
        if args.command == "verify":
            report = verify_backup(args.backup)
            print("OK" if report.ok else "NOT USABLE: " + ", ".join(report.problems))
            for w in report.warnings:
                print("  note: " + w)
            return 0 if report.ok else 1
        target = restore_backup(args.backup, args.target)
        print(f"Restored into {target}. Swap it in yourself while NumberTrace is stopped (see README, Backups).")
        return 0
    except BackupError as exc:
        print(f"Refused: {exc.code}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
