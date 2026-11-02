"""v0.3: honest coverage statistics, comprehensive scans, failure ledger/retries, cancel/resume."""

import threading
import tracemalloc
from datetime import UTC, datetime

import pytest

from app.analysis.models import EvidenceLevel
from app.db import init_db
from app.phone.numbers import OldNumber
from app.services.repository import Repository
from app.services.scan_service import ScanPlan, build_queries, run_scan
from tests.fakes import FakeGmail, msg

OLD = OldNumber("+4917612345678")
NOSLEEP = lambda s: None  # noqa: E731


@pytest.fixture
def repo(tmp_path):
    init_db(tmp_path / "t.db")
    return Repository(tmp_path / "t.db")


def scan(repo, fake, plan=None, old=OLD, cancel=None):
    plan = plan or ScanPlan("historical", "all", chunk=50, retry_pause=0)
    sid = repo.create_scan(plan.mode, plan.period, plan.sample_size, old is not None, plan.comprehensive)
    run_scan(sid, fake, repo, old, plan, cancel or threading.Event(), sleep=NOSLEEP)
    return repo.get_scan(sid)


def mail(n, domains=1, **kw):
    return [msg(i, sender=f"Svc <no-reply@svc{i % domains}.com>", subject=f"Welcome to Svc{i % domains}", **kw) for i in range(n)]


def ms(year, month=1):
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1000)


def reconciles(s) -> bool:
    """discovered = cached + examined + failed (metadata stage) + skipped by limit. Nothing silently dropped."""
    return s["discovered"] == s["messages_cached"] + s["messages_examined"] + s["skipped_limit"] + s["messages_failed"]


# --- estimates vs confirmed ids; overlapping searches; pagination ----------------------------------------------------
def test_overlap_inflates_search_hits_but_not_unique_discovered(repo):
    """The v0.2 report: 'emails found' 3,031 vs 1,892 unique. Overlapping searches count a message once per search."""
    fake = FakeGmail(mail(40, domains=4), queries=[list(range(0, 30)), list(range(10, 40)), list(range(5, 35)), [], list(range(0, 40))])
    s = scan(repo, fake)
    assert s["messages_listed"] == 30 + 30 + 30 + 0 + 40  # raw hits, labelled "search hits" in the UI
    assert s["discovered"] == 40 == s["messages_examined"]  # confirmed unique ids
    assert len(fake.metadata_calls) == 40 and reconciles(s)


def test_gmail_estimates_are_stored_separately_and_never_used_as_counts(repo):
    for factor in (0.2, 1.0, 5.0):  # Gmail under- and over-estimates; real results contradict it either way
        repo.reset_evidence()
        fake = FakeGmail(mail(300, domains=5), estimate=lambda i, true, f=factor: int(true * f))
        s = scan(repo, fake)
        assert s["discovered"] == 300 and s["messages_examined"] == 300 and s["status"] == "completed"
        assert s["estimate_hits"] == int(300 * factor) * 5  # summed per search, shown only as "about"


def test_pagination_continues_until_the_last_page_even_if_the_estimate_says_otherwise(repo):
    fake = FakeGmail(mail(1300, domains=13), queries=[list(range(1300))], estimate=lambda i, true: 100)
    s = scan(repo, fake, ScanPlan("historical", "all", chunk=100, page_size=500, retry_pause=0))
    assert s["discovered"] == 1300 == s["messages_examined"] and fake.list_calls == 3 + 4  # 500+500+300, then 4 empty searches
    assert s["queries_total"] == s["queries_done"] == 5 and reconciles(s)


def test_every_search_is_paged_to_its_end(repo):
    fake = FakeGmail(mail(1200, domains=12), queries=[list(range(1200)), list(range(600, 1200)), list(range(0, 50))])
    s = scan(repo, fake, ScanPlan("deep", "all", chunk=100, page_size=500, retry_pause=0))
    assert fake.list_calls == 3 + 2 + 1 + 5 * 1  # 3 + 2 + 1 pages, then the five empty searches
    assert s["queries_done"] == s["queries_total"] == 8 and s["discovered"] == 1200


def test_mailbox_total_is_recorded_and_is_not_the_candidate_count(repo):
    s = scan(repo, FakeGmail(mail(30, domains=3), mailbox_total=6767))
    assert s["mailbox_total"] == 6767 and s["discovered"] == 30


# --- limits: nothing is silently discarded -------------------------------------------------------------------------
def test_ids_beyond_the_message_cap_are_counted_as_skipped_not_lost(repo):
    fake = FakeGmail(mail(200, domains=5))
    s = scan(repo, fake, ScanPlan("historical", "all", message_limit=120, chunk=50, retry_pause=0))
    assert s["messages_examined"] == 120 and s["skipped_limit"] == 80 and s["discovered"] == 200 and reconciles(s)
    assert "limit_reached" in s["warnings"] and len(fake.metadata_calls) == 120


def test_a_quick_scan_is_a_sample_by_design_and_does_not_warn(repo):
    s = scan(repo, FakeGmail(mail(200, domains=5)), ScanPlan("quick", sample_size=25))
    assert s["messages_examined"] == 25 and s["warnings"] == [] and reconciles(s)


def test_per_domain_cap_is_reported_as_metadata_only_with_a_warning(repo):
    s = scan(repo, FakeGmail(mail(30)), ScanPlan("historical", "all", per_domain_full_cap=10, retry_pause=0))
    assert (s["full_fetched"], s["metadata_only"]) == (10, 20) and "capped_per_domain" in s["warnings"]


# --- comprehensive mode ------------------------------------------------------------------------------------------------
def test_comprehensive_lists_the_whole_mailbox_without_keyword_filters(repo):
    plan = ScanPlan("deep", "all", comprehensive=True)
    queries = build_queries(plan)
    assert len(queries) == 1 and "subject:" not in queries[0] and "from:(" not in queries[0]
    assert "-in:chats" in queries[0] and "in:inbox" not in queries[0]  # archived mail included, spam/trash excluded
    assert build_queries(ScanPlan("historical", "12m", comprehensive=True), today=__import__("datetime").date(2026, 10, 31))[0].endswith("after:2025/10/31")


def test_comprehensive_has_no_per_domain_or_message_cap(repo):
    fake = FakeGmail(mail(400))  # one domain, 400 account emails
    plan = ScanPlan("deep", "all", per_domain_full_cap=10, message_limit=50, comprehensive=True, retry_pause=0)
    s = scan(repo, fake, plan)
    assert s["full_fetched"] == 400 and s["metadata_only"] == 0 and s["skipped_limit"] == 0 and s["messages_examined"] == 400
    assert s["warnings"] == [] and s["comprehensive"] == 1 and len(fake.full_calls) == 400


def test_comprehensive_reprocesses_metadata_only_cache_entries_and_nothing_else(repo):
    scan(repo, FakeGmail(mail(30)), ScanPlan("historical", "all", per_domain_full_cap=10, retry_pause=0))
    assert repo.cache_stats()["metadata_only"] == 20

    again = FakeGmail(mail(30))  # a normal rescan: everything cached, nothing downloaded
    scan(repo, again, ScanPlan("historical", "all", per_domain_full_cap=10, retry_pause=0))
    assert again.metadata_calls == [] and again.full_calls == []

    comp = FakeGmail(mail(30))
    s = scan(repo, comp, ScanPlan("deep", "all", comprehensive=True, retry_pause=0))
    assert len(comp.full_calls) == 20 == len(set(comp.full_calls))  # exactly the 20 that were headers-only
    assert repo.cache_stats()["metadata_only"] == 0 and repo.cache_stats()["analysed_current"] == 30
    assert s["messages_cached"] == 10  # the ten already fully analysed were reused, not downloaded again


def test_old_phone_evidence_beyond_the_per_domain_cap_is_found_only_by_comprehensive_mode(repo):
    """The v0.2 limitation: 14+ newer emails push an old security mail past the cap."""
    mails = [msg(i, sender="Google <no-reply@accounts.google.com>", subject="Security alert", body="A new sign-in on Windows.",
                 internal_ms=ms(2025, 1 + i % 12)) for i in range(30)]
    mails.append(msg(99, sender="Google <no-reply@accounts.google.com>", subject="Security alert",
                     body="Your recovery phone number +49 176 12345678 was added.", internal_ms=ms(2016)))
    normal = scan(repo, FakeGmail(mails), ScanPlan("deep", "all", per_domain_full_cap=15, retry_pause=0))
    assert repo.list_services()[0]["level"] != "exact" and "capped_per_domain" in normal["warnings"]

    scan(repo, FakeGmail(mails), ScanPlan("deep", "all", comprehensive=True, retry_pause=0))
    svc = repo.list_services()[0]
    assert svc["level"] == "exact"
    old = [e for e in svc["evidence"] if e["level"] == "exact"]
    assert len(old) == 1 and old[0]["sent_at"].startswith("2016")  # historical evidence, dated


# --- failures: ledger, retries, never "analysed" -----------------------------------------------------------------------
def test_transient_failures_are_recovered_by_the_in_scan_retry_round(repo):
    fake = FakeGmail(mail(40, domains=4))
    for i in (3, 7, 11):
        fake.fail_metadata_times[f"{i:08x}"] = 1  # fails once in the main pass, works on the retry
    fake.fail_full_times[f"{5:08x}"] = 1
    s = scan(repo, fake)
    assert s["status"] == "completed" and s["messages_failed"] == 0 and s["warnings"] == [] and s["pending_retry"] == 0
    assert s["messages_examined"] == 40 and repo.failure_count() == 0 and reconciles(s)


def test_unreadable_messages_are_flagged_queued_and_never_marked_analysed(repo):
    fake = FakeGmail(mail(40, domains=4))
    bad = [f"{i:08x}" for i in (2, 9)]
    for b in bad:
        fake.fail_metadata[b] = "gmail_unavailable"
    s = scan(repo, fake)
    assert s["status"] == "completed" and s["messages_failed"] == 2 and "unreadable" in s["warnings"] and s["pending_retry"] == 2
    assert reconciles(s) and set(repo.failure_ids()) == set(bad)
    assert not (set(bad) & repo.seen_ids())  # not "done": they will be retried

    healed = FakeGmail(mail(40, domains=4))  # next scan: fixed upstream
    s2 = scan(repo, healed, ScanPlan("quick", sample_size=5, retry_pause=0))  # even a quick scan retries the ledger first
    assert set(healed.metadata_calls) >= set(bad) and repo.failure_count() == 0 and s2["warnings"] == []


def test_full_text_failure_keeps_the_service_but_not_the_message_as_analysed(repo):
    fake = FakeGmail([msg(1, body="Your phone number +49 176 12345678 was added.", subject="Security alert")])
    fake.fail_full[f"{1:08x}"] = "gmail_unavailable"
    s = scan(repo, fake)
    svc = repo.list_services()[0]
    assert (s["messages_failed"], s["full_failed"]) == (0, 1) and "unreadable" in s["warnings"] and svc["level"] == "discovered"  # headers only
    assert svc["evidence"][0]["rule"] == "account_email_metadata" and f"{1:08x}" not in repo.seen_ids()

    fixed = FakeGmail([msg(1, body="Your phone number +49 176 12345678 was added.", subject="Security alert")])
    scan(repo, fixed, ScanPlan("historical", "all", retry_pause=0))  # a NORMAL scan still reopens it
    assert repo.list_services()[0]["level"] == "exact" and repo.failure_count() == 0 and fixed.full_calls == [f"{1:08x}"]


def test_failure_codes_not_content_are_recorded(repo):
    fake = FakeGmail([msg(1, body="SECRET-BODY +49 176 12345678")])
    fake.fail_metadata[f"{1:08x}"] = "rate_limited"
    scan(repo, fake)
    import sqlite3

    rows = sqlite3.connect(repo.db_path).execute("SELECT stage, code, attempts FROM message_failures").fetchall()
    assert rows == [("metadata", "rate_limited", 1)]
    assert b"SECRET-BODY" not in repo.db_path.read_bytes()


def test_deleted_messages_are_not_failures(repo):
    fake = FakeGmail(mail(10, domains=2))
    fake.gone = {f"{3:08x}"}
    s = scan(repo, fake)
    assert s["messages_failed"] == 0 and s["warnings"] == [] and repo.failure_count() == 0


# --- cancel & resume ------------------------------------------------------------------------------------------------------
def test_cancelled_comprehensive_scan_resumes_without_redownloading(repo):
    cancel = threading.Event()
    mails = mail(600, domains=12)
    fake = FakeGmail(mails)
    fake.on_metadata = lambda n: cancel.set() if n == 250 else None
    plan = ScanPlan("deep", "all", comprehensive=True, chunk=50, workers=1, retry_pause=0)
    first = scan(repo, fake, plan, cancel=cancel)
    assert first["status"] == "cancelled" and 250 <= first["messages_examined"] < 600
    assert repo.failure_count() > 0  # headers-only results are queued, not treated as analysed

    resumed = FakeGmail(mails)
    second = scan(repo, resumed, plan)  # resume = run again; the cache and the ledger do the rest
    assert second["status"] == "completed" and repo.failure_count() == 0
    # messages whose headers were read AND found not account-related are never fetched again; account-like ones
    # that were cut short are reopened. Nothing is fetched twice within the resumed scan:
    assert len(resumed.metadata_calls) == len(set(resumed.metadata_calls))
    assert len(resumed.full_calls) == len(set(resumed.full_calls))
    assert repo.cache_stats()["analysed_current"] == 600 and repo.cache_stats()["metadata_only"] == 0
    assert len(repo.list_services()) == 12


def test_cancel_during_analysis_queues_unanalysed_messages(repo):
    cancel = threading.Event()
    fake = FakeGmail(mail(100, domains=10))
    orig = fake.get_message
    fake.get_message = lambda mid: (cancel.set() if len(fake.full_calls) == 5 else None, orig(mid))[1]
    s = scan(repo, fake, ScanPlan("historical", "all", workers=1, retry_pause=0), cancel=cancel)
    assert s["status"] == "cancelled" and len(repo.list_services()) == 10  # every service discovered is kept
    assert repo.failure_count() > 0


# --- duplicates / statistics / memory -------------------------------------------------------------------------------------------
def test_no_message_is_downloaded_twice_across_scans(repo):
    seen_meta, seen_full = [], []
    for _ in range(3):
        fake = FakeGmail(mail(60, domains=6))
        scan(repo, fake)
        seen_meta += fake.metadata_calls
        seen_full += fake.full_calls
    assert len(seen_meta) == len(set(seen_meta)) == 60 and len(seen_full) == len(set(seen_full))


def test_service_statistics_distinguish_new_from_updated(repo):
    first = scan(repo, FakeGmail(mail(20, domains=4)))
    assert (first["new_services"], first["updated_services"], first["accounts_found"], first["services_total"]) == (4, 0, 4, 4)
    more = mail(20, domains=4) + [msg(100, sender="Svc <no-reply@svc0.com>", subject="Welcome to Svc0 again"),
                                  msg(101, sender="New <no-reply@new.io>", subject="Welcome to New")]
    second = scan(repo, FakeGmail(more))
    assert (second["new_services"], second["updated_services"], second["accounts_found"], second["services_total"]) == (1, 1, 2, 5)
    assert second["messages_cached"] == 20 and second["messages_examined"] == 2


def test_comprehensive_scan_streams_a_large_mailbox(repo):
    body = "Thanks for joining. " + ("lorem ipsum " * 4000)  # ~48 KB per message
    fake = FakeGmail([msg(i, sender=f"S <no-reply@svc{i % 20}.com>", subject=f"Welcome to S{i % 20}", body=body) for i in range(1500)])
    tracemalloc.start()
    try:
        s = scan(repo, fake, ScanPlan("deep", "all", comprehensive=True, chunk=50, retry_pause=0))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert s["status"] == "completed" and s["full_fetched"] == 1500 and reconciles(s)
    assert peak < 30 * 1024 * 1024  # ~72 MB of bodies passed through; only headers of 1,500 emails were retained


# --- phone matching on older messages (synthetic numbers only) --------------------------------------------------------------------
@pytest.mark.parametrize(
    "shown,level",
    [
        ("0176/12345678", "exact"), ("0176 / 1234 5678", "exact"), ("+49 (0) 176 12345678", "exact"), ("0049-176-12345678", "exact"),
        ("+49 176 …5678", "partial"), ("+49 176 ∗∗∗∗5678", "partial"), ("+49 ••• •••• 5678", "partial"),
        ("endet auf 78", "partial"), ("mit den Endziffern 5678", "partial"), ("die letzten zwei Ziffern lauten 78", "partial"),
        ("with the last 4 digits 5678", "partial"),
    ],
)
@pytest.mark.parametrize("year", [2014, 2025])
def test_old_and_new_emails_match_in_german_and_international_notations(shown, level, year):
    from app.analysis.classifier import analyze_email
    from tests.conftest import record

    rec = record("Acme <security@acme.com>", "Sicherheitswarnung", f"Wir haben eine SMS an Ihre Mobilnummer {shown} gesendet.")
    rec = type(rec)(rec.message_id, rec.from_header, rec.subject, datetime(year, 3, 1, tzinfo=UTC), rec.snippet, rec.text)
    f = analyze_email(rec, OLD)
    assert f.level.value == level and (f.sent_at.year == year)


@pytest.mark.parametrize(
    "body",
    [
        "Ihre Kundennummer 0176/12345678 finden Sie oben.",  # a customer number is not a phone number
        "Bestellung vom 01/05/2024, Betrag 123,45 EUR.",
        "Mehr Infos: https://shop.example/12345678 oder Tel. 040 1234567 (Mo-Fr).",
        "Your code is 5678 and your card ending in 5678 was used.",
        "We sent a code ending in 8.",  # one digit says nothing
    ],
)
def test_lookalikes_never_become_matches(body):
    from app.analysis.classifier import analyze_email
    from tests.conftest import record

    f = analyze_email(record("Acme <no-reply@acme.com>", "Sicherheitswarnung", body), OLD)
    assert f is None or f.level not in (EvidenceLevel.EXACT, EvidenceLevel.PARTIAL)


def test_classification_precedence_across_old_and_new_emails(repo):
    old_exact = msg(1, sender="Acme <security@acme.com>", subject="Security alert", body="Your phone number +49 176 12345678 was used.", internal_ms=ms(2015))
    new_other = msg(2, sender="Acme <security@acme.com>", subject="Security alert", body="Your phone number ending in 99 was used.", internal_ms=ms(2025))
    scan(repo, FakeGmail([old_exact, new_other]))
    svc = repo.list_services()[0]
    assert svc["level"] == "exact" and svc["has_conflict"]  # an old match is not erased by a newer, different number
    assert {e["level"] for e in svc["evidence"]} == {"exact", "conflicting"}


def test_absence_of_matches_is_reported_as_is_not_fabricated(repo):
    """Many emails, none mentioning the number: results must stay at discovered/phone-related. Nothing invented."""
    mails = [msg(i, sender=f"S <no-reply@svc{i % 8}.com>", subject="Your verification code", body="Your code is 482913.") for i in range(80)]
    scan(repo, FakeGmail(mails), ScanPlan("deep", "all", comprehensive=True, retry_pause=0))
    assert {s["level"] for s in repo.list_services()} == {"discovered"}
