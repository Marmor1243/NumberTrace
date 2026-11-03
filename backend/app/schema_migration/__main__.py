"""Command line for the controlled schema 7 -> 8 migration. Every path is explicit; nothing defaults to the real data folder.

    python -m app.schema_migration preflight --data-dir <data> --backup <verified backup> [--production]
    python -m app.schema_migration rehearse  --backup <verified backup> --report <new file>
    python -m app.schema_migration apply     --data-dir <data> --backup <verified backup> --plan <code from preflight>
                                             [--production --confirm MIGRATE-MY-REAL-DATA-TO-SCHEMA-8]
    python -m app.schema_migration verify    --data-dir <data> [--backup <verified backup>] [--smoke] [--production]

The real data folder is only touched with --production, and `apply` additionally needs the typed phrase. Nothing here runs automatically,
and output is limited to check names, counts, hashes and short messages.
"""

import argparse
import sys
from pathlib import Path

from app.backup.snapshot import DB_NAME
from app.schema_migration import common
from app.schema_migration.activate import NotAuthorized, apply_migration
from app.schema_migration.common import PRODUCTION_PHRASE, Report
from app.schema_migration.preflight import run_preflight
from app.schema_migration.verify import verify_migrated
from app.schema_migration.workflow import rehearse_backup


def _print(report: Report) -> None:
    for c in report.checks:
        mark = "pass" if c.ok else ("warn" if c.warning else "FAIL")
        print(f"[{mark}] {c.name}: {c.message}")
        if not c.ok and c.fix:
            print(f"       -> {c.fix}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.schema_migration", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("--data-dir", required=True, type=Path)
    p.add_argument("--backup", required=True, type=Path)
    p.add_argument("--production", action="store_true")
    p.add_argument("--port", type=int)
    r = sub.add_parser("rehearse")
    r.add_argument("--backup", required=True, type=Path)
    r.add_argument("--report", required=True, type=Path)
    r.add_argument("--no-rollback-drill", action="store_true")
    a = sub.add_parser("apply")
    a.add_argument("--data-dir", required=True, type=Path)
    a.add_argument("--backup", required=True, type=Path)
    a.add_argument("--plan", required=True)
    a.add_argument("--production", action="store_true")
    a.add_argument("--confirm", default="")
    a.add_argument("--port", type=int)
    v = sub.add_parser("verify")
    v.add_argument("--data-dir", required=True, type=Path)
    v.add_argument("--backup", type=Path)
    v.add_argument("--smoke", action="store_true")
    v.add_argument("--production", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "preflight":
        result = run_preflight(args.data_dir, args.backup, production=args.production, port=args.port)
        _print(result.report)
        if not result.ok:
            print("\nPREFLIGHT FAILED: nothing was changed. Fix the items marked FAIL and run it again.")
            return 1
        print(f"\nPREFLIGHT OK. Plan code for exactly this verified state: {result.plan_id}")
        print("To migrate (only after your separate authorization), run: python -m app.schema_migration apply --data-dir ... --backup ... --plan " + result.plan_id
              + (f" --production --confirm {PRODUCTION_PHRASE}" if common.is_production_path(args.data_dir) else ""))
        return 0

    if args.command == "rehearse":
        report = rehearse_backup(args.backup, args.report, rollback_drill=not args.no_rollback_drill)
        _print(report)
        print("\nREHEARSAL " + ("OK" if report.ok else "FAILED") + (f" (report: {args.report})" if report.ok else ": nothing was changed."))
        return 0 if report.ok else 1

    if args.command == "apply":
        try:
            result = apply_migration(args.data_dir, args.backup, args.plan, production=args.production, confirmation=args.confirm, port=args.port)
        except NotAuthorized as exc:
            print(f"Refused: {exc.code}. The real data folder needs --production and --confirm {PRODUCTION_PHRASE}. Nothing was read or changed.", file=sys.stderr)
            return 2
        _print(result.report)
        messages = {
            "refused": "MIGRATION REFUSED: the database was not changed.",
            "rolled_back": "MIGRATION FAILED AND WAS ROLLED BACK: the database is exactly as before. The backup is untouched.",
            "migrated_verified": "MIGRATED AND VERIFIED: schema 8 is active. Keep the backup. Start NumberTrace with nt start.",
            "migrated_but_verification_failed": "MIGRATED, BUT VERIFICATION FAILED: stop NumberTrace and restore the verified backup (README, Backups).",
        }
        print("\n" + messages[result.outcome] + (f"\nAudit record: {result.audit_path}" if result.audit_path else ""))
        return 0 if result.outcome == "migrated_verified" else (1 if result.outcome in ("refused", "rolled_back") else 3)

    if common.is_production_path(args.data_dir) and not args.production:
        print("Refused: this is NumberTrace's real data folder; add --production to confirm. Nothing was read.", file=sys.stderr)
        return 2
    backup_db = args.backup / DB_NAME if args.backup else None
    report = verify_migrated(args.data_dir / DB_NAME, backup_db, smoke=args.smoke)
    _print(report)
    print("\nVERIFICATION " + ("OK" if report.ok else "FAILED"))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
