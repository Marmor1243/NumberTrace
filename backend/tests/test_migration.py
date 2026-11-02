import sqlite3

import pytest

from app import db
from app.db import LATEST_VERSION, SCHEMA_V1, init_db
from app.services.repository import Repository


def make_v01_database(path):
    """A database exactly as NumberTrace v0.1 left it (PRAGMA user_version = 0), with a scan like the real one."""
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_V1)
    conn.execute("INSERT INTO scans (id,status,started_at,finished_at,sample_size,messages_examined,accounts_found) "
                 "VALUES (1,'completed','2026-10-31T15:00:00+00:00','2026-10-31T15:00:09+00:00',25,25,3)")
    rows = [("dfb.de", "DFB", "explicit", "verification", "ends in 80"),
            ("github.com", "GitHub", "possible", "security", None),
            ("paypal.de", "PayPal", "unknown", "registration", None)]
    for i, (domain, name, level, kind, hint) in enumerate(rows, start=1):
        conn.execute("INSERT INTO accounts (id,scan_id,domain,service_name,level,kinds,email_count) VALUES (?,?,?,?,?,?,1)",
                     (i, 1, domain, name, level, f'["{kind}"]'))
        conn.execute("INSERT INTO evidence (account_id,message_id,subject,sent_at,kind,level,rule,hint) VALUES (?,?,?,?,?,?,?,?)",
                     (i, f"msg{i}", f"Subject {i}", "2025-03-01T10:00:00+00:00", kind, level, "phone_number_shown", hint))
    conn.execute("INSERT INTO settings VALUES ('scan_sample_size','30')")
    conn.commit()
    conn.close()


def test_v01_database_is_migrated_without_losing_anything(tmp_path):
    path = tmp_path / "n.db"
    make_v01_database(path)
    original = path.read_bytes()

    init_db(path)

    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION == 7
    # restore point
    assert (tmp_path / "n.db.bak-v0").read_bytes() == original
    # legacy data untouched
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 3
    assert conn.execute("SELECT value FROM settings WHERE key='scan_sample_size'").fetchone()[0] == "30"
    scan = conn.execute("SELECT status, accounts_found, mode, messages_listed FROM scans WHERE id=1").fetchone()
    assert scan == ("completed", 3, "quick", 0)
    conn.close()

    repo = Repository(path)
    services = {s["domain"]: s for s in repo.list_services()}
    assert set(services) == {"dfb.de", "github.com", "paypal.de"}
    assert all(s["migration_status"] == "not_reviewed" and s["source"] == "scan" for s in services.values())
    # old "explicit"/"possible" labels were never matched against a number: demoted, unmatched hint dropped
    dfb = services["dfb.de"]["evidence"][0]
    assert dfb["level"] == "phone_related" and dfb["hint"] is None and dfb["rule"] == "legacy_phone_related"
    assert services["github.com"]["level"] == "phone_related" and services["paypal.de"]["level"] == "discovered"
    assert all(s["level"] not in ("exact", "partial") for s in services.values())
    # legacy findings are stale for the cache: a rescan must re-check them
    assert repo.seen_ids() == set()


def test_migration_is_idempotent_and_never_overwrites_the_backup(tmp_path):
    path = tmp_path / "n.db"
    make_v01_database(path)
    init_db(path)
    Repository(path).update_service(1, migration_status="updated", notes="done")
    backup = (tmp_path / "n.db.bak-v0").read_bytes()
    init_db(path)
    init_db(path)
    assert (tmp_path / "n.db.bak-v0").read_bytes() == backup
    assert Repository(path).get_service(1)["migration_status"] == "updated"
    assert len(Repository(path).list_services()) == 3  # not duplicated


def test_failed_migration_rolls_back_and_leaves_v01_data_intact(tmp_path, monkeypatch):
    path = tmp_path / "n.db"
    make_v01_database(path)

    def broken(conn):
        conn.execute("CREATE TABLE half_done (x)")
        raise RuntimeError("boom")

    monkeypatch.setattr(db, "MIGRATIONS", [db._m1, broken])
    with pytest.raises(RuntimeError):
        init_db(path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1  # v1 step committed, v2 rolled back
    assert conn.execute("SELECT name FROM sqlite_master WHERE name='half_done'").fetchone() is None
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 3
    assert (tmp_path / "n.db.bak-v0").exists()


def test_fresh_database_gets_latest_schema_without_backup(tmp_path):
    path = tmp_path / "fresh.db"
    init_db(path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"services", "findings", "seen_messages", "scans", "accounts", "evidence"} <= names
    assert list(tmp_path.glob("*.bak*")) == []


def test_old_database_with_no_completed_scan_migrates_cleanly(tmp_path):
    path = tmp_path / "n.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_V1)
    conn.commit()
    conn.close()
    init_db(path)
    assert Repository(path).list_services() == []


def make_v02_database(path):
    """A database as v0.2 left it (user_version 2), with scan rows shaped like the real deep scans."""
    import app.db as dbmod

    real = dbmod.MIGRATIONS
    dbmod.MIGRATIONS = [dbmod._m1, dbmod._m2]
    try:
        dbmod.init_db(path)
    finally:
        dbmod.MIGRATIONS = real
    conn = sqlite3.connect(path)
    now = "2026-10-31T17:06:12+00:00"
    conn.execute("INSERT INTO scans (id,status,started_at,finished_at,sample_size,messages_examined,messages_cached,messages_failed,"
                 "messages_listed,full_fetched,accounts_found,mode,period) VALUES (7,'completed',?,?,20000,1622,259,11,3031,60,32,'deep','all')", (now, now))
    conn.execute("INSERT INTO scans (id,status,started_at,finished_at,sample_size,messages_examined,messages_cached,messages_failed,"
                 "messages_listed,mode,period) VALUES (8,'completed',?,?,20000,11,1881,0,3031,'deep','all')", (now, now))
    conn.execute("INSERT INTO services (domain,service_name,source,migration_status,notes,created_at,updated_at) "
                 "VALUES ('acme.com','Acme','scan','needs_update','keep me',?,?)", (now, now))
    conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at) "
                 "VALUES ('abc123',1,7,2,'security','discovered','account_email','Hi','2024-01-01')")
    conn.commit()
    conn.close()


def test_v02_database_migrates_to_v03_keeping_everything(tmp_path):
    path = tmp_path / "n.db"
    make_v02_database(path)
    assert sqlite3.connect(path).execute("PRAGMA user_version").fetchone()[0] == 2
    original = path.read_bytes()

    init_db(path)

    assert (tmp_path / "n.db.bak-v2").read_bytes() == original  # restore point
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    s7 = dict(conn.execute("SELECT * FROM scans WHERE id=7").fetchone())
    # discovered backfilled as checked + reused + unreadable = 1,892 (the figure verified against Gmail)
    assert s7["discovered"] == 1892 and s7["messages_listed"] == 3031 and s7["messages_failed"] == 11
    assert s7["warnings"] == '["unreadable"]' and s7["services_total"] == 1 and s7["comprehensive"] == 0
    assert dict(conn.execute("SELECT * FROM scans WHERE id=8").fetchone())["warnings"] is None
    svc = dict(conn.execute("SELECT * FROM services").fetchone())
    assert (svc["migration_status"], svc["notes"]) == ("needs_update", "keep me")  # decisions untouched
    assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM message_failures").fetchone()[0] == 0
    conn.close()

    repo = Repository(path)
    assert repo.get_scan(7)["warnings"] == ["unreadable"] and repo.get_scan(8)["warnings"] == []
    assert repo.seen_ids() == set()  # analyzer version 2 -> 3: previously cached results are re-evaluated on the next scan
    assert repo.cache_stats()["stale_pending_reprocessing"] == 1


def test_v01_database_goes_all_the_way_to_v03(tmp_path):
    path = tmp_path / "n.db"
    make_v01_database(path)
    init_db(path)
    assert sqlite3.connect(path).execute("PRAGMA user_version").fetchone()[0] == 7
    assert (tmp_path / "n.db.bak-v0").exists() and len(Repository(path).list_services()) == 3
