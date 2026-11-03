"""Post-migration verification: is a migrated database exactly the schema-7 data it came from, now mailbox-aware?

Read-only on the database it checks. The optional smoke test never touches it: it copies the database to a temporary folder (no tokens, no
phone number, no network: every outgoing HTTP call is refused) and drives the real application API there, including the Migration Wizard
statuses, Quick Review and the atomic Undo. Output: names, counts and short codes only.
"""

import sqlite3
import tempfile
from pathlib import Path

from app.rehearsal.schema8 import _dump, compare
from app.schema_migration import common
from app.schema_migration.common import Report

REQUIRED_ACCOUNT_KEYS = {"id", "domain", "service_name", "migration_status", "notes", "importance", "importance_override", "confirmed",
                         "in_queue", "grouped_under", "group_members", "evidence", "queue_position"}


def verify_migrated(db: Path, backup_db: Path | None = None, *, smoke: bool = False) -> Report:
    report = Report()
    add = report.add
    conn = common.open_readonly(db)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        add("schema_version", version == 8, "Schema version is 8." if version == 8 else f"Schema version is {version}, expected 8.", "Restore the backup if this was not intended.")
        if version != 8:
            return report
        add("integrity", conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite integrity check passed.", "Restore the verified backup.")
        add("foreign_keys", not conn.execute("PRAGMA foreign_key_check").fetchall(), "No foreign-key violations.", "Restore the verified backup.")
        boxes = conn.execute("SELECT id, provider, mailbox_key, legacy FROM mailboxes ORDER BY id").fetchall()
        add("legacy_mailbox", bool(boxes) and boxes[0] == (1, "gmail", "default", 1), "The existing Gmail data belongs to the legacy mailbox gmail/default.", "Restore the verified backup.")
        add("unassigned_rows", not any(conn.execute(f"SELECT 1 FROM {t} WHERE mailbox_id IS NULL OR mailbox_id NOT IN (SELECT id FROM mailboxes) LIMIT 1").fetchone() for t in ("services", "findings", "scans")),
            "Every service, finding and scan belongs to an existing mailbox.", "Restore the verified backup.")
        duplicates = conn.execute("SELECT COUNT(*) FROM (SELECT mailbox_id, domain FROM services GROUP BY mailbox_id, domain HAVING COUNT(*) > 1)").fetchone()[0]
        add("no_duplicate_services", duplicates == 0, "No duplicate service within a mailbox.", "Restore the verified backup.")
        max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM services").fetchone()[0]
        seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='services'").fetchone()
        add("autoincrement_counter", (seq[0] if seq else 0) >= max_id, "The service id counter is at or above the highest id.", "Restore the verified backup.")
        add("no_namespaced_legacy_ids", not conn.execute("SELECT 1 FROM findings WHERE mailbox_id = 1 AND message_id LIKE '%:%' LIMIT 1").fetchone(),
            "Existing Gmail message ids are unchanged raw ids.", "Restore the verified backup.")
        after = _dump(conn)
    finally:
        conn.close()

    if backup_db is not None:
        bconn = common.open_readonly(backup_db)
        try:
            before = _dump(bconn)
            backup_version = bconn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            bconn.close()
        add("backup_is_schema_7", backup_version == 7, "The reference backup is schema 7.", "Use the schema-7 backup taken before the migration.")
        counts = {t: (len(rows), len(after.get(t, []))) for t, rows in before.items()}
        add("row_counts_preserved", all(a == b for a, b in counts.values()),
            "Services, findings, scans, feedback and every other table keep their row counts: " + ", ".join(f"{t} {a}" for t, (a, _b) in sorted(counts.items())) + ".", "Restore the verified backup.")
        add("service_ids_preserved", [r["id"] for r in before["services"]] == [r["id"] for r in after["services"]], "Every service keeps its id.", "Restore the verified backup.")
        differences = compare(before, after)
        add("decisions_and_data_preserved", not differences,
            "Statuses, confirmations, notes, priorities, dismissals, findings, scan history, feedback and archive are identical to the backup." if not differences else "Differences: " + "; ".join(differences),
            "Restore the verified backup.")
    if smoke:
        _smoke(db, report)
    return report


def _smoke(db: Path, report: Report) -> None:
    """Drives the real API on a TEMPORARY COPY of the database: nothing is written to the real one, and no network request can leave."""
    import httpx
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    with tempfile.TemporaryDirectory(prefix="numbertrace-verify-") as tmp:
        data = Path(tmp) / "data"
        data.mkdir()
        src = common.open_readonly(db)
        dst = sqlite3.connect(data / "numbertrace.db")
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        settings = Settings(_env_file=None, data_dir=data, google_client_secrets_file=Path(tmp) / "none.json", frontend_url="http://localhost:5173")
        http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503)))  # nothing can reach the network
        client = TestClient(create_app(settings, http=http), base_url="http://127.0.0.1:8000", follow_redirects=False)
        write = {"X-NumberTrace": "1"}
        health = client.get("/api/health").json()
        report.add("smoke_health", health.get("schema_version") == 8, "The application starts on the migrated copy and reports schema 8.", "Restore the verified backup.")
        listing = client.get("/api/accounts")
        accounts = listing.json()["accounts"] if listing.status_code == 200 else []
        shape = all(REQUIRED_ACCOUNT_KEYS <= set(a) and "mailbox_id" not in a for a in accounts)
        report.add("smoke_accounts_api", listing.status_code == 200 and shape, f"The accounts API answers with the unchanged shape ({len(accounts)} accounts).", "Restore the verified backup.")
        report.add("smoke_other_apis", all(client.get(p).status_code == 200 for p in ("/api/scans", "/api/summary", "/api/mailboxes", "/api/gmail/status", "/api/guides")),
                   "Scans, summary, mailboxes, Gmail status and guides answer normally.", "Restore the verified backup.")
        before = {a["id"]: (a["migration_status"], a["notes"], a["importance_override"], a["confirmed"]) for a in accounts}
        target = next((a for a in accounts if a["in_queue"] and a["migration_status"] in ("not_reviewed", "unable_to_verify", "needs_update")), None)
        if target is None:
            report.add("smoke_quick_review", True, "No open account to exercise Quick Review on (skipped).", warning=True)
            return
        previous = target["migration_status"]
        patched = client.patch(f"/api/accounts/{target['id']}", headers=write, json={"migration_status": "not_linked", "apply_to_group": bool(target["group_members"])})
        moved = [target["id"], *[m["id"] for m in target["group_members"] if m["migration_status"] == previous]]
        steps = [{"id": i, "expect": "not_linked", "restore": previous} for i in moved]
        undone = client.post("/api/accounts/undo-status", headers=write, json={"steps": steps})
        after = {a["id"]: (a["migration_status"], a["notes"], a["importance_override"], a["confirmed"]) for a in client.get("/api/accounts").json()["accounts"]}
        report.add("smoke_quick_review_and_undo", patched.status_code == 200 and undone.status_code == 200 and after == before,
                   "Quick Review and the atomic Undo work on the copy and restore every decision exactly.", "Restore the verified backup.")
        wizard = client.patch(f"/api/accounts/{target['id']}", headers=write, json={"migration_status": "needs_update"})
        back = client.patch(f"/api/accounts/{target['id']}", headers=write, json={"migration_status": previous})
        report.add("smoke_wizard_statuses", wizard.status_code == 200 and wizard.json()["migration_status"] == "needs_update" and back.status_code == 200,
                   "The Migration Wizard status transitions work on the copy.", "Restore the verified backup.")
