"""Migration tracker: statuses, notes, manual/removed services, persistence across scans and restarts."""

import threading
from datetime import UTC, datetime

import pytest

from app.analysis.models import EmailKind, EvidenceLevel, Finding
from app.db import init_db
from app.phone.numbers import OldNumber
from app.services.known_services import SETTINGS_URLS
from app.services.repository import MIGRATION_STATUSES, Repository
from app.services.scan_service import ScanPlan, run_scan
from tests.fakes import FakeGmail, msg


@pytest.fixture
def repo(tmp_path):
    init_db(tmp_path / "t.db")
    repo = Repository(tmp_path / "t.db")
    repo.create_scan("quick", None, 10, False)  # scan ids 1 and 2, which the tests attach findings to
    repo.create_scan("quick", None, 10, False)
    return repo


def finding(mid, domain="acme.com", level=EvidenceLevel.DISCOVERED, rule="account_email"):
    return Finding(mid, domain, domain.split(".")[0].title(), EmailKind.REGISTRATION, level, rule, None, None,
                   "Welcome", datetime(2025, 1, 1, tzinfo=UTC))


def test_every_documented_status_exists():
    assert MIGRATION_STATUSES == ["not_reviewed", "needs_update", "updated", "not_linked", "unable_to_verify", "no_longer_used"]


def test_new_services_start_unreviewed_and_status_and_notes_can_change(repo):
    repo.save_findings(1, [finding("a")])
    svc = repo.list_services()[0]
    assert svc["migration_status"] == "not_reviewed" and svc["notes"] == ""
    assert repo.update_service(svc["id"], migration_status="needs_update")
    assert repo.update_service(svc["id"], notes="Use the app, then SMS")
    got = repo.get_service(svc["id"])
    assert got["migration_status"] == "needs_update" and got["notes"] == "Use the app, then SMS"
    assert not repo.update_service(999, migration_status="updated")


def test_status_notes_and_dismissal_survive_rediscovery(repo):
    repo.save_findings(1, [finding("a"), finding("b", "other.org")])
    acme = next(s for s in repo.list_services() if s["domain"] == "acme.com")
    other = next(s for s in repo.list_services() if s["domain"] == "other.org")
    repo.update_service(acme["id"], migration_status="updated", notes="done in March")
    repo.remove_service(other["id"])

    # a later scan rediscovers both, with stronger evidence for acme
    repo.save_findings(2, [finding("c", level=EvidenceLevel.EXACT, rule="exact_number_match"), finding("d", "other.org")])

    acme2 = repo.get_service(acme["id"])
    assert acme2["migration_status"] == "updated" and acme2["notes"] == "done in March"
    assert acme2["level"] == "exact" and acme2["email_count"] == 2  # evidence grows; the decision stays
    assert repo.get_service(other["id"])["dismissed"] is True
    assert [s["domain"] for s in repo.list_services()] == ["acme.com"]  # still hidden after rediscovery


def test_progress_survives_a_restart(repo, tmp_path):
    repo.save_findings(1, [finding("a")])
    sid = repo.list_services()[0]["id"]
    repo.update_service(sid, migration_status="not_linked", notes="n")
    reopened = Repository(tmp_path / "t.db")
    init_db(tmp_path / "t.db")  # what happens on app start
    assert reopened.get_service(sid)["migration_status"] == "not_linked"


def test_manual_services(repo):
    sid, created = repo.add_manual_service("example.com", "Example")
    assert created and repo.get_service(sid)["source"] == "manual" and repo.get_service(sid)["level"] == "discovered"
    assert repo.add_manual_service("example.com", "Other name") == (sid, False)  # no duplicates
    assert repo.remove_service(sid) == "deleted" and repo.get_service(sid) is None


def test_manual_add_revives_a_removed_scan_service_keeping_its_status(repo):
    repo.save_findings(1, [finding("a")])
    sid = repo.list_services()[0]["id"]
    repo.update_service(sid, migration_status="needs_update")
    assert repo.remove_service(sid) == "dismissed" and repo.list_services() == []
    assert repo.add_manual_service("acme.com", "Acme") == (sid, False)
    assert repo.get_service(sid)["dismissed"] is False and repo.get_service(sid)["migration_status"] == "needs_update"


def test_remove_and_restore_scan_service(repo):
    repo.save_findings(1, [finding("a")])
    sid = repo.list_services()[0]["id"]
    assert repo.remove_service(sid) == "dismissed"
    assert len(repo.list_services(include_dismissed=True)) == 1 and repo.list_services() == []
    assert repo.restore_service(sid) and len(repo.list_services()) == 1
    assert repo.remove_service(999) is None and not repo.restore_service(999)


def test_deleting_scan_results_keeps_services_the_user_worked_on(repo):
    repo.save_findings(1, [finding("a"), finding("b", "reviewed.com"), finding("c", "noted.com"), finding("d", "untouched.com")])
    by = {s["domain"]: s["id"] for s in repo.list_services()}
    repo.update_service(by["reviewed.com"], migration_status="updated")
    repo.update_service(by["noted.com"], notes="remember")
    repo.add_manual_service("manual.com", "Manual")

    out = repo.delete_scan_results()
    assert out["removed_services"] == 2  # acme.com + untouched.com were never touched by the user
    left = {s["domain"]: s for s in repo.list_services()}
    assert set(left) == {"reviewed.com", "noted.com", "manual.com"}
    assert all(s["evidence"] == [] for s in left.values()) and left["reviewed.com"]["migration_status"] == "updated"
    assert repo.seen_ids() == set()


def test_reset_evidence_drops_number_dependent_findings_but_keeps_decisions_and_neutral_evidence(repo):
    repo.save_findings(1, [finding("a", level=EvidenceLevel.EXACT, rule="exact_number_match"), finding("b"),
                           finding("c", level=EvidenceLevel.CONFLICTING, rule="different_number_shown")])
    sid = repo.list_services()[0]["id"]
    repo.update_service(sid, migration_status="updated", notes="done")
    repo.reset_evidence()
    svc = repo.get_service(sid)
    assert svc["migration_status"] == "updated" and svc["notes"] == "done"
    assert [e["message_id"] for e in svc["evidence"]] == ["b"] and svc["level"] == "discovered" and not svc["has_conflict"]
    assert repo.seen_ids() == set()  # stale: the next scan re-checks even the surviving evidence


def test_delete_everything_wipes_all_tables(repo):
    repo.save_findings(1, [finding("a")])
    repo.add_manual_service("x.com", "X")
    repo.set_setting("k", "v")
    repo.delete_everything()
    assert repo.list_services(include_dismissed=True) == [] and repo.list_scans() == [] and repo.get_setting("k") is None


def test_rescan_with_the_engine_preserves_decisions(repo):
    plan = ScanPlan("historical", "all")
    run_scan(repo.create_scan("historical", "all", 10, True), FakeGmail([msg(1)]), repo, None, plan, threading.Event())
    sid = repo.list_services()[0]["id"]
    repo.update_service(sid, migration_status="updated", notes="done")
    repo.reset_evidence()  # e.g. the user changed their old number
    run_scan(repo.create_scan("historical", "all", 10, True), FakeGmail([msg(1), msg(2)]), repo, OldNumber("+4917612345678"), plan, threading.Event())
    svc = repo.get_service(sid)
    assert svc["migration_status"] == "updated" and svc["notes"] == "done" and svc["email_count"] == 2


def test_settings_urls_are_official_https_pages_only():
    assert SETTINGS_URLS  # a small, hand-verified list
    for domain, url in SETTINGS_URLS.items():
        assert url.startswith("https://") and "?" not in url and " " not in url
        assert "." in domain
