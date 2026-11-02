"""M4b: the repository is mailbox-aware. On a schema-7 database (production today) it behaves exactly as before; on a schema-8 database
(disposable, opted in) every service lookup, cache and cleanup is scoped to a mailbox. Synthetic data only."""

import sqlite3

import pytest

from app.db import SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE, init_db
from app.mail.keys import key_belongs_to, message_key, split_message_key
from app.services import views
from app.services.repository import MailboxNotSupported, Repository, UnknownMailbox
from tests.test_migration_assistant import fnd

BOX2 = ("outlook", "box-2")


@pytest.fixture
def repo7(tmp_path):
    init_db(tmp_path / "v7.db")
    return Repository(tmp_path / "v7.db")


@pytest.fixture
def repo8(tmp_path, monkeypatch):
    monkeypatch.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)
    init_db(tmp_path / "v8.db", target_version=8)
    return Repository(tmp_path / "v8.db")


def key2(native: str) -> str:
    return message_key(*BOX2, native)


def finish(repo, mailbox_id=1):
    sid = repo.create_scan("deep", "all", 10, True, mailbox_id=mailbox_id)
    repo.finish_scan(sid, "completed")
    return sid


def rows(repo, sql, *args):
    conn = sqlite3.connect(repo.db_path)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def by_domain(repo, domain, mailbox_id=1):
    return next(s for s in repo.list_services(include_dismissed=True, mailbox_id=mailbox_id) if s["domain"] == domain)


# --- mailbox records --------------------------------------------------------------------------------------------------------------
def test_a_schema_7_database_has_one_implicit_legacy_mailbox_and_cannot_hold_others(repo7):
    assert repo7.schema_version() == 7
    (box,) = repo7.list_mailboxes()
    assert (box["id"], box["provider"], box["mailbox_key"], box["legacy"]) == (1, "gmail", "default", 1)
    with pytest.raises(MailboxNotSupported):
        repo7.create_mailbox(*BOX2)
    with pytest.raises(MailboxNotSupported):
        repo7.create_scan("quick", None, 25, False, mailbox_id=2)
    with pytest.raises(MailboxNotSupported):
        repo7.add_manual_service("a.example", "A", mailbox_id=2)
    assert repo7.list_services(mailbox_id=2) == []


def test_mailbox_identity_is_provider_plus_an_opaque_key_never_an_address(repo8):
    box = repo8.create_mailbox(*BOX2, display_address="someone@example.org")
    assert repo8.get_mailbox(box)["display_address"] == "someone@example.org" and repo8.get_mailbox(box)["native_account_id"] is None
    for bad in (("outlook", "someone@example.org"), ("Outlook", "x"), ("outlook", ""), ("outlook", "a:b")):
        with pytest.raises(ValueError):
            repo8.create_mailbox(*bad)
    with pytest.raises(sqlite3.IntegrityError):
        repo8.create_mailbox(*BOX2)  # the same identity cannot exist twice
    assert [m["id"] for m in repo8.list_mailboxes()] == [1, box]


# --- the same vendor in two mailboxes -----------------------------------------------------------------------------------------------
def two_paypals(repo):
    box = repo.create_mailbox(*BOX2)
    s1, s2 = finish(repo), finish(repo, box)
    first = repo.save_findings(s1, [fnd("a0000001", "paypal.com", "PayPal")])
    second = repo.save_findings(s2, [fnd(key2("a0000001"), "paypal.com", "PayPal")], mailbox_id=box)
    return box, first, second


def test_the_same_vendor_in_two_mailboxes_is_two_service_records(repo8):
    box, first, second = two_paypals(repo8)
    assert first.created == ["paypal.com"] and second.created == ["paypal.com"]  # new in ITS mailbox, although the domain exists elsewhere
    a, b = by_domain(repo8, "paypal.com", 1), by_domain(repo8, "paypal.com", box)
    assert a["id"] != b["id"] and (a["mailbox_id"], b["mailbox_id"]) == (1, box)
    assert [e["message_id"] for e in a["evidence"]] == ["a0000001"] and [e["message_id"] for e in b["evidence"]] == [key2("a0000001")]
    assert len(repo8.list_services()) == 2 and len(repo8.list_services(mailbox_id=box)) == 1


def test_a_decision_in_one_mailbox_never_reaches_the_same_vendor_in_another(repo8):
    box, *_ = two_paypals(repo8)
    a, b = by_domain(repo8, "paypal.com", 1), by_domain(repo8, "paypal.com", box)
    repo8.update_service(a["id"], "needs_update", "decided here", importance_override="high", confirmed=True)
    after = by_domain(repo8, "paypal.com", box)
    assert (after["migration_status"], after["notes"], after["importance_override"], after["confirmed"]) == ("not_reviewed", "", None, False)
    repo8.restore_statuses([(b["id"], "not_reviewed", "not_reviewed")])
    assert by_domain(repo8, "paypal.com", 1)["migration_status"] == "needs_update"


def test_finding_ids_must_belong_to_the_mailbox_they_are_saved_in(repo8):
    box = repo8.create_mailbox(*BOX2)
    sid = finish(repo8)
    with pytest.raises(ValueError):
        repo8.save_findings(sid, [fnd("a:b", "x.example", "X")])  # a legacy Gmail id never contains ':'
    with pytest.raises(ValueError):
        repo8.save_findings(sid, [fnd("rawid001", "x.example", "X")], mailbox_id=box)  # a raw id is not a namespaced key
    with pytest.raises(ValueError):
        repo8.save_findings(sid, [fnd(message_key("outlook", "other", "1"), "x.example", "X")], mailbox_id=box)  # another mailbox's key
    with pytest.raises(UnknownMailbox):
        repo8.save_findings(sid, [fnd("rawid001", "x.example", "X")], mailbox_id=99)
    assert repo8.list_services() == []  # nothing was written by any refused call


def test_the_same_native_message_id_can_exist_in_two_mailboxes(repo8):
    box, *_ = two_paypals(repo8)
    assert rows(repo8, "SELECT COUNT(*) FROM findings WHERE message_id IN ('a0000001', ?)", key2("a0000001")) == [(2,)]
    assert split_message_key(key2("a0000001")) == (*BOX2, "a0000001") and key_belongs_to(key2("a0000001"), *BOX2)
    assert not key_belongs_to("a0000001", *BOX2) and not key_belongs_to(key2("a0000001"), "gmail", "default")


# --- caches, ledgers, scans ---------------------------------------------------------------------------------------------------------
def test_the_message_cache_and_failure_ledger_are_per_mailbox(repo8):
    box = repo8.create_mailbox(*BOX2)
    repo8.mark_seen(["s0000001", key2("s0000001"), key2("s0000002")])
    assert repo8.seen_ids(mailbox_id=1) == {"s0000001"} and repo8.seen_ids(mailbox_id=box) == {key2("s0000001"), key2("s0000002")}
    sid = finish(repo8)
    repo8.record_failures(sid, [("f0000001", "full", "gmail_unavailable"), (key2("f0000001"), "full", "rate_limited")])
    assert repo8.failure_ids(1) == ["f0000001"] and repo8.failure_ids(box) == [key2("f0000001")]
    assert "f0000001" not in repo8.seen_ids(mailbox_id=1) and key2("f0000001") not in repo8.seen_ids(mailbox_id=box)  # ledger entries are never "seen"


def test_scans_belong_to_a_mailbox_and_the_scan_api_shape_is_unchanged(repo8):
    box = repo8.create_mailbox(*BOX2)
    s1, s2 = finish(repo8), finish(repo8, box)
    assert rows(repo8, "SELECT id, mailbox_id FROM scans ORDER BY id") == [(s1, 1), (s2, box)]
    assert "mailbox_id" not in repo8.get_scan(s1) and "mailbox_id" not in repo8.list_scans()[0]  # responses stay as before
    with pytest.raises(UnknownMailbox):
        repo8.create_scan("quick", None, 25, False, mailbox_id=99)


def test_reanalysis_only_ever_sees_the_legacy_mailbox_findings(repo8):
    box, *_ = two_paypals(repo8)
    conn = sqlite3.connect(repo8.db_path)
    conn.execute("UPDATE findings SET version = 0")
    conn.commit()
    conn.close()
    assert [m for _s, m in repo8.stale_findings()] == ["a0000001"]  # default: the legacy mailbox, whose provider can read these ids
    assert [m for _s, m in repo8.stale_findings(mailbox_id=box)] == [key2("a0000001")]


# --- manual services, dismissal, re-attribution ----------------------------------------------------------------------------------------------
def test_manual_services_and_dismissal_are_per_mailbox(repo8):
    box = repo8.create_mailbox(*BOX2)
    a, created_a = repo8.add_manual_service("manual.example", "Manual")
    b, created_b = repo8.add_manual_service("manual.example", "Manual", mailbox_id=box)
    assert created_a and created_b and a != b
    repo8.update_service(a, "updated", "mine")
    assert repo8.remove_service(a) == "deleted" and by_domain(repo8, "manual.example", box)["id"] == b  # deleting one leaves the other
    c, _ = repo8.add_manual_service("seen.example", "Seen", mailbox_id=box)
    repo8.update_service(c, notes="n")
    s = repo8.save_findings(finish(repo8, box), [fnd(key2("d0000001"), "dismiss.example", "Dismiss")], mailbox_id=box)
    target = by_domain(repo8, "dismiss.example", box)
    assert repo8.remove_service(target["id"]) == "dismissed"
    assert repo8.add_manual_service("dismiss.example", "Dismiss", mailbox_id=box) == (target["id"], False)  # revived in ITS mailbox, not duplicated
    assert by_domain(repo8, "dismiss.example", box)["dismissed"] is False and s.created == ["dismiss.example"]


def test_reattribution_targets_are_looked_up_and_created_inside_the_source_mailbox(repo8):
    box = repo8.create_mailbox(*BOX2)
    s1, s2 = finish(repo8), finish(repo8, box)
    repo8.save_findings(s1, [fnd("v0000001", "vinted.de", "Vinted")])
    legacy_vinted = by_domain(repo8, "vinted.de", 1)
    repo8.update_service(legacy_vinted["id"], "needs_update", "legacy decision")
    repo8.save_findings(s2, [fnd(key2("r0000001"), "appleid.com", "Appleid")], mailbox_id=box)
    source = by_domain(repo8, "appleid.com", box)
    moved = repo8.move_findings(source["id"], [fnd(key2("r0000001"), "vinted.de", "Vinted")])
    assert moved["moved"] == 1 and moved["created"] == ["vinted.de"]  # created in mailbox 2: mailbox 1's Vinted was not reused
    assert by_domain(repo8, "vinted.de", box)["id"] != legacy_vinted["id"]
    legacy_after = by_domain(repo8, "vinted.de", 1)
    assert (legacy_after["migration_status"], legacy_after["notes"], len(legacy_after["evidence"])) == ("needs_update", "legacy decision", 1)


# --- cleanup ------------------------------------------------------------------------------------------------------------------------------
def test_cleanup_can_be_limited_to_one_mailbox_and_defaults_to_everything(repo8):
    box, *_ = two_paypals(repo8)
    repo8.mark_seen(["s0000001", key2("s0000001")])
    result = repo8.delete_scan_results(mailbox_id=box)
    assert result["deleted_scans"] == 1 and repo8.seen_ids(mailbox_id=box) == set() and repo8.seen_ids(mailbox_id=1) == {"a0000001", "s0000001"}
    assert rows(repo8, "SELECT message_id FROM findings") == [("a0000001",)] and rows(repo8, "SELECT COUNT(*) FROM scans") == [(1,)]
    assert [s["domain"] for s in repo8.list_services()] == ["paypal.com"]  # mailbox 2's untouched, undecided service went; mailbox 1's stays
    repo8.delete_scan_results()
    assert rows(repo8, "SELECT COUNT(*) FROM findings") == [(0,)] and rows(repo8, "SELECT COUNT(*) FROM scans") == [(0,)]


def test_delete_everything_keeps_only_the_legacy_mailbox_and_a_valid_database(repo8):
    box, *_ = two_paypals(repo8)
    repo8.delete_everything()
    assert [m["id"] for m in repo8.list_mailboxes()] == [1] and repo8.list_services(include_dismissed=True) == []
    conn = sqlite3.connect(repo8.db_path)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()
    assert repo8.add_manual_service("again.example", "Again")[1] is True  # and it keeps working


# --- grouping --------------------------------------------------------------------------------------------------------------------------------
def test_vendor_groups_and_the_queue_never_cross_mailboxes(repo8):
    box = repo8.create_mailbox(*BOX2)
    s1, s2 = finish(repo8), finish(repo8, box)
    repo8.save_findings(s1, [fnd("g0000001", "paypal.de", "PayPal"), fnd("g0000002", "paypal.com", "PayPal")])
    repo8.save_findings(s2, [fnd(key2("g0000001"), "paypal.de", "PayPal"), fnd(key2("g0000002"), "paypal.com", "PayPal")], mailbox_id=box)
    services = repo8.list_services()
    views.assign_groups(services)
    owner = {s["id"]: s["mailbox_id"] for s in services}
    for s in services:
        assert {owner[m["id"]] for m in s["group_members"]} <= {s["mailbox_id"]}  # members are always from the same mailbox
        assert s["grouped_under"] is None or owner[s["grouped_under"]] == s["mailbox_id"]
        assert len(s["group_members"]) == 1
    heads = [s for s in views.queue(repo8.list_services()) if s["service_name"] == "PayPal"]
    assert sorted(h["mailbox_id"] for h in heads) == [1, box]  # one PayPal entry per mailbox, not one overall
    assert views.group_key({"domain": "paypal.de", "mailbox_id": 1}) != views.group_key({"domain": "paypal.de", "mailbox_id": box})
    assert views.group_key({"domain": "paypal.de"}) == views.group_key({"domain": "paypal.com", "mailbox_id": 1})  # schema 7: legacy mailbox


# --- schema 7 and schema 8 behave identically for the single Gmail mailbox --------------------------------------------------------------------
def workflow(repo: Repository) -> list:
    s1 = finish(repo)
    repo.save_findings(s1, [fnd("w0000001", "paypal.de", "PayPal"), fnd("w0000002", "paypal.com", "PayPal"), fnd("w0000003", "google.com", "Google"),
                            fnd("w0000004", "appleid.com", "Appleid")])
    repo.mark_seen(["w0000010", "w0000011"])
    repo.record_failures(s1, [("w0000020", "full", "interrupted")])
    ids = {s["domain"]: s["id"] for s in repo.list_services()}
    repo.update_service(ids["paypal.de"], "needs_update", "n1", importance_override="high", confirmed=True)
    repo.restore_statuses([(ids["paypal.com"], "not_reviewed", "unable_to_verify")])
    repo.move_findings(ids["appleid.com"], [fnd("w0000004", "vinted.de", "Vinted")])
    manual, _ = repo.add_manual_service("manual.example", "Manual")
    repo.remove_service(manual)
    repo.remove_service(ids["google.com"])
    repo.set_feedback("w0000001", "relevant")
    out = []
    for s in repo.list_services(include_dismissed=True):
        s = {k: v for k, v in s.items() if k not in ("mailbox_id", "created_at", "updated_at")}
        s["evidence"] = [{k: v for k, v in e.items() if k != "mailbox_id"} for e in s["evidence"]]
        out.append(s)
    return [out, sorted(repo.seen_ids()), repo.failure_ids(), repo.stale_findings(), repo.cache_stats()]


def test_schema_7_and_schema_8_give_identical_results_for_the_single_gmail_workflow(repo7, repo8):
    assert workflow(repo7) == workflow(repo8)
