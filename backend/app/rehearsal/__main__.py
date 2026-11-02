"""Command line for the schema 8 rehearsal. It only ever works on a COPY and never touches the source.

    python -m app.rehearsal --source <schema-7 database file> --report <new report file> [--keep-copy <new file>] [--rollback-drill]

Every path is explicit; nothing defaults to the real data folder, and a source inside it is refused (it would need a separate
authorization). Existing report or copy files are never overwritten. The report contains counts and short codes only.
"""

import argparse
import shutil
import sys
from pathlib import Path

from app.rehearsal.schema8 import RehearsalError, rehearse, write_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.rehearsal", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--keep-copy", type=Path, help="also keep the migrated COPY at this new path")
    parser.add_argument("--rollback-drill", action="store_true", help="inject a failure at every migration step and verify rollback and retry")
    parser.add_argument("--allow-live-data-dir", action="store_true", help="ONLY with separate authorization: allow a source inside the data folder")
    args = parser.parse_args(argv)
    for out in (args.report, args.keep_copy):
        if out is not None and out.exists():
            print("Refused: output_exists", file=sys.stderr)  # never overwrite
            return 2
    try:
        report = rehearse(args.source, keep_copy=args.keep_copy is not None, drill_rollback=args.rollback_drill,
                          allow_live_data_dir=args.allow_live_data_dir)
    except RehearsalError as exc:
        print(f"Refused: {exc.code}", file=sys.stderr)
        return 2
    args.report.parent.mkdir(parents=True, exist_ok=True)
    write_report(report, args.report)
    if args.keep_copy is not None and report.copy_path is not None:
        args.keep_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(report.copy_path), str(args.keep_copy))
        shutil.rmtree(report.copy_path.parent, ignore_errors=True)
    print(("REHEARSAL OK" if report.ok else "REHEARSAL FAILED") + f" (report: {args.report})")
    for name, passed in report.checks.items():
        print(f"  {'pass' if passed else 'FAIL'}  {name}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
