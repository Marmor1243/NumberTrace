"""A synthetic schema-7 database that looks like a long-used NumberTrace installation: every migration status, notes, all priority
overrides, vendor groups, dismissed and manual services, findings of every kind and age, user feedback, failure ledger, scan
history and the archived v0.1 tables. Built with the REAL migrations (`init_db`), so it is exactly what schema 7 is. Everything is
made up; nothing here is, or is derived from, anyone's real data."""

import sqlite3
from pathlib import Path

from app.db import init_db

T = "2026-05-01T10:00:00+00:00"

SERVICES = [  # id (assigned in this order), domain, name, source, status, notes, dismissed, override, confirmed
    (1, "google.com", "Google", "scan", "updated", "done via the app", 0, "critical", 1),
    (2, "gmail.com", "Gmail", "scan", "not_reviewed", "", 0, None, 0),
    (3, "paypal.de", "PayPal", "scan", "needs_update", "check the app first", 0, None, 0),
    (4, "paypal.com", "PayPal", "scan", "not_reviewed", "", 0, "low", 0),
    (5, "sparkasse.de", "Sparkasse", "scan", "not_linked", "", 0, None, 0),
    (6, "whatsapp.com", "WhatsApp", "scan", "unable_to_verify", "no access to the old SIM", 0, "high", 0),
    (7, "old-shop.example", "Old Shop", "scan", "not_reviewed", "", 1, None, 0),
    (8, "manual.example", "Manual Service", "manual", "no_longer_used", "closed in 2024", 0, "medium", 1),
    (9, "appleid.com", "Appleid", "scan", "not_reviewed", "", 1, None, 0),
    (10, "temp.example", "Temp", "manual", "not_reviewed", "", 0, None, 0),  # deleted below: leaves a gap in the id sequence
]
FINDING_ROWS = [  # message id, service id, scan id, version, kind, level, rule, hint, context, meta
    ("0000000a", 1, 1, 6, "security", "exact", "exact_number_match", "ends in 78", "security_2fa", None),
    ("0000000b", 1, 1, 6, "verification", "partial", "partial_number_match", "ends in 78", "security_2fa", '{"relay": false}'),
    ("0000000c", 2, 1, 6, "registration", "discovered", "account_email", None, "registration", None),
    ("0000000d", 3, 1, 6, "security", "phone_related", "phone_mentioned_in_account_email", None, "security_2fa", None),
    ("0000000e", 3, 2, 6, "account_activity", "discovered", "account_email", None, "order", None),
    ("0000000f", 3, 2, 5, "account_activity", "conflicting", "number_shown_not_compared", "ends in 11", "profile_phone", None),
    ("00000010", 4, 2, 6, "marketing", "discovered", "account_email", None, "marketing", None),
    ("00000011", 5, 1, 6, "security", "exact", "exact_number_match", "ends in 78", "security_2fa", None),
    ("00000012", 5, 1, 4, "registration", "discovered", "account_email_metadata", None, None, None),  # stale: no context
    ("00000013", 6, 3, 6, "verification", "partial", "partial_number_match", "ends in 78", "security_2fa", '{"sms_security": true}'),
    ("00000014", 7, None, 6, "marketing", "discovered", "account_email", None, "marketing", None),  # scan history deleted
    ("00000015", 8, 1, 6, "registration", "discovered", "account_email", None, "registration", None),
    ("00000016", 9, 2, 5, "account_activity", "discovered", "reanalysed_no_signal", None, "security_2fa", None),
    ("00000017", 1, 3, 3, "account_activity", "phone_related", "legacy_phone_related", None, None, None),  # very old, stale
    ("00000018", 6, 4, 6, "security", "phone_related", "phone_mentioned_in_account_email", None, "security_2fa", None),
    ("00000019", 3, 4, 6, "verification", "exact", "exact_number_match", "ends in 78", "security_2fa", None),
]


def build_schema7(path: Path, *, wal: bool = False) -> dict:
    """Creates the database at `path` (which must not exist) and returns a few facts the tests rely on."""
    init_db(path)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    scans = [(1, "completed", "deep", "all", 120, 40, 9, '[]'), (2, "completed", "historical", "12m", 60, 20, 4, '["capped_per_domain"]'),
             (3, "failed", "quick", None, 25, 5, 2, '[]'), (4, "cancelled", "deep", "3y", 80, 12, 3, '[]')]
    for sid, status, mode, period, listed, examined, accounts, warnings in scans:
        conn.execute("INSERT INTO scans (id, status, started_at, finished_at, sample_size, mode, period, messages_listed, messages_examined, "
                     "accounts_found, warnings, discovered, error_code) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, status, T, T, 25, mode, period, listed, examined, accounts, warnings, listed, "unauthorized" if status == "failed" else None))
    for sid, domain, name, source, status, notes, dismissed, override, confirmed in SERVICES:
        conn.execute("INSERT INTO services (id, domain, service_name, source, migration_status, notes, dismissed, created_at, updated_at, "
                     "importance_override, confirmed) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, domain, name, source, status, notes, dismissed, T, "2026-06-02T09:30:00+00:00", override, confirmed))
    for mid, sid, scan, version, kind, level, rule, hint, context, meta in FINDING_ROWS:
        conn.execute("INSERT INTO findings (message_id, service_id, scan_id, version, kind, level, rule, hint, detail, subject, sent_at, context, meta) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (mid, sid, scan, version, kind, level, rule, hint, '{"suffix_digits": 2}' if hint else None, f"Subject of {mid}", "2026-04-15", context, meta))
    conn.executemany("INSERT INTO finding_feedback (message_id, verdict, updated_at) VALUES (?,?,?)",
                     [("0000000a", "relevant", T), ("0000000d", "not_relevant", T), ("00000013", "incorrect", T)])
    conn.executemany("INSERT INTO reanalysis_issues (message_id, service_id, code, detail, job_id, updated_at) VALUES (?,?,?,?,?,?)",
                     [("0000000f", 3, "unavailable", None, 1, T), ("00000012", 5, "read_failed", "rate_limited", 1, T)])
    conn.executemany("INSERT INTO message_failures (message_id, stage, code, attempts, last_scan_id, updated_at) VALUES (?,?,?,?,?,?)",
                     [("00000020", "metadata", "gmail_unavailable", 2, 3, T), ("00000021", "full", "interrupted", 1, 4, T)])
    conn.executemany("INSERT INTO seen_messages (message_id, version) VALUES (?, ?)", [("00000030", 6), ("00000031", 6), ("00000032", 5)])
    conn.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", [("scan_sample_size", "30"), ("scan_message_limit", "5000")])
    conn.execute("INSERT INTO accounts (id, scan_id, domain, service_name, level, kinds, email_count, first_seen, last_seen) "
                 "VALUES (1, 1, 'archive.example', 'Archive', 'explicit', 'registration', 1, '2025-01-01', '2025-01-02')")
    conn.execute("INSERT INTO evidence (account_id, message_id, subject, sent_at, kind, level, rule, hint) "
                 "VALUES (1, 'legacy-archive-1', 'Old subject', '2025-01-01', 'registration', 'explicit', 'legacy', NULL)")
    conn.execute("DELETE FROM services WHERE id = 10")  # a manual service the user removed: AUTOINCREMENT must never reuse id 10
    conn.commit()
    if not wal:
        conn.close()
        return {"wal_connection": None}
    conn.execute("PRAGMA wal_autocheckpoint=0")
    return {"wal_connection": conn}  # kept open on purpose: data sits in the -wal file until a checkpoint
