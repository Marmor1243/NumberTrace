import threading
import tracemalloc
from datetime import date

import pytest

from app.analysis.models import EvidenceLevel
from app.db import init_db
from app.phone.numbers import OldNumber
from app.services.repository import Repository
from app.gmail.client import GmailApiError, Page
from app.services.scan_service import SCOPE, ScanPlan, build_queries, describe_failure, run_scan
from tests.fakes import FakeGmail, msg

OLD = OldNumber("+4917612345678")


@pytest.fixture
def repo(tmp_path):
    init_db(tmp_path / "t.db")
    return Repository(tmp_path / "t.db")


def scan(repo, fake, plan=None, old=OLD, cancel=None):
    plan = plan or ScanPlan("historical", "all", chunk=50, page_size=500)
    sid = repo.create_scan(plan.mode, plan.period, plan.sample_size, old is not None)
    run_scan(sid, fake, repo, old, plan, cancel or threading.Event(), sleep=lambda s: None)
    return repo.get_scan(sid)


def many(n, domains=1, **kw):
    return [msg(i, sender=f"Svc <no-reply@svc{i % domains}.com>", subject=f"Welcome to Svc{i % domains}", **kw) for i in range(n)]


# --- pagination / dedupe / limits ------------------------------------------------------------------------
def test_paginates_whole_mailbox_and_deduplicates_across_queries(repo):
    fake = FakeGmail(many(1200, domains=40))
    s = scan(repo, fake)
    assert s["status"] == "completed"
    # every one of the 8 queries (5 targeted... historical = 5) returns the same ids; each is fetched once
    assert len(fake.metadata_calls) == 1200 == len(set(fake.metadata_calls))
    assert s["messages_examined"] == 1200 and s["messages_listed"] == 1200 * 5
    assert s["accounts_found"] == 40 and fake.list_calls == 5 * 3  # 3 pages of 500 per query


def test_historical_scan_has_no_50_message_limit_but_respects_the_configured_cap(repo):
    fake = FakeGmail(many(300, domains=10))
    assert scan(repo, fake)["messages_examined"] == 300
    repo.reset_evidence()  # forget the cache so the second scan starts from scratch
    capped = FakeGmail(many(300, domains=10))
    s = scan(repo, capped, ScanPlan("historical", "all", message_limit=120, chunk=50))
    assert s["messages_examined"] == 120 and len(capped.metadata_calls) == 120


def test_quick_scan_examines_only_the_sample(repo):
    fake = FakeGmail(many(200, domains=10))
    s = scan(repo, fake, ScanPlan("quick", sample_size=25))
    assert s["messages_examined"] == 25 and fake.list_calls == len(build_queries(ScanPlan("quick")))


def test_full_bodies_only_for_account_mail_and_capped_per_domain(repo):
    mail = many(30) + [msg(100 + i, sender="Shop <deals@shop.de>", subject="Summer sale 50% off", body="buy") for i in range(20)]
    fake = FakeGmail(mail)
    s = scan(repo, fake, ScanPlan("historical", "all", per_domain_full_cap=10))
    assert len(fake.full_calls) == 10 == s["full_fetched"]  # capped; marketing never fetched in full
    services = repo.list_services()
    assert [x["domain"] for x in services] == ["svc0.com"] and services[0]["email_count"] == 30
    assert {e["rule"] for e in services[0]["evidence"]} == {"account_email", "account_email_metadata"}


def test_newsletters_are_not_accounts(repo):
    news = [msg(i, sender="News <hi@news.com>", subject="Welcome to our newsletter", body="x",
                extra_headers=[{"name": "List-Unsubscribe", "value": "<mailto:u@news.com>"}]) for i in range(3)]
    news += [msg(10 + i, sender="Ads <a@ads.com>", subject="Your account of savings", body="x",
                 extra_headers=[{"name": "List-Unsubscribe", "value": "<x>"}]) for i in range(3)]
    s = scan(repo, FakeGmail(news))
    # v0.3.3: a newsletter is not a registration, even if it says "Welcome to"; and "your account of savings" is bulk promo.
    assert repo.list_services() == [] and s["status"] == "completed"
    # A genuine welcome mail that merely carries an unsubscribe link is still a registration.
    real = [msg(20, sender="Acme <hi@acme.com>", subject="Welcome to Acme", body="Your account is ready.",
                extra_headers=[{"name": "List-Unsubscribe", "value": "<x>"}])]
    scan(repo, FakeGmail(real))
    assert [x["domain"] for x in repo.list_services()] == ["acme.com"]


# --- incremental behaviour -----------------------------------------------------------------------------------
def test_second_scan_does_not_redownload_known_messages(repo):
    fake = FakeGmail(many(200, domains=5))
    scan(repo, fake)
    before = len(repo.list_services())
    fake2 = FakeGmail(many(200, domains=5))
    s = scan(repo, fake2)
    assert fake2.metadata_calls == [] and fake2.full_calls == []
    assert s["messages_cached"] == 200 and len(repo.list_services()) == before == 5


def test_new_mail_is_picked_up_on_the_next_scan(repo):
    scan(repo, FakeGmail(many(20, domains=2)))
    fake = FakeGmail(many(20, domains=2) + [msg(500, sender="New <no-reply@new.io>", subject="Welcome to New")])
    scan(repo, fake)
    assert fake.metadata_calls == [f"{500:08x}"]
    assert {s["domain"] for s in repo.list_services()} == {"svc0.com", "svc1.com", "new.io"}


def test_progress_is_reported_incrementally(repo):
    seen = []
    orig = repo.update_progress
    repo.update_progress = lambda sid, **kw: (seen.append(dict(kw)), orig(sid, **kw))[1]
    scan(repo, FakeGmail(many(400, domains=8)), ScanPlan("historical", "all", chunk=50))
    examined = [p["messages_examined"] for p in seen if "messages_examined" in p]
    assert examined == sorted(examined) and len(set(examined)) >= 8 and examined[-1] == 400
    assert {p["phase"] for p in seen if "phase" in p} == {"listing", "analysing", "finishing"}


# --- failures ------------------------------------------------------------------------------------------------
def test_individual_message_failures_do_not_stop_the_scan(repo):
    fake = FakeGmail(many(60, domains=3))
    fake.fail_metadata = {f"{i:08x}": "rate_limited" for i in range(0, 60, 10)}
    fake.fail_full = {f"{1:08x}": "gmail_unavailable"}
    fake.gone = {f"{5:08x}"}
    s = scan(repo, fake)
    assert s["status"] == "completed" and s["messages_failed"] >= 6 and s["accounts_found"] == 3
    # failed messages are not marked as seen, so the next scan retries them
    retry = FakeGmail(many(60, domains=3))
    scan(repo, retry)
    assert set(retry.metadata_calls) >= {f"{i:08x}" for i in range(0, 60, 10)}


def test_fatal_api_error_fails_the_scan_but_keeps_partial_results(repo):
    fake = FakeGmail(many(300, domains=6))
    fake.on_metadata = lambda n: setattr(fake, "fail_all_metadata", "unauthorized") if n == 120 else None
    s = scan(repo, fake, ScanPlan("historical", "all", chunk=50, workers=1))
    assert s["status"] == "failed" and s["error_code"] == "unauthorized"
    assert s["messages_examined"] >= 100  # progress was kept


def test_sustained_rate_limiting_aborts_with_a_clear_code(repo):
    fake = FakeGmail(many(200))
    fake.fail_all_metadata = "rate_limited"
    s = scan(repo, fake, ScanPlan("historical", "all", chunk=50, workers=1))
    assert s["status"] == "failed" and s["error_code"] == "rate_limited" and "try again in a few minutes" in s["error_message"]
    assert s["messages_failed"] == 25  # gave up after a sustained streak, not after hammering 200 times


def test_unexpected_exceptions_are_reported_without_leaking_content(repo, caplog):
    class Boom(FakeGmail):
        def list_page(self, *a, **k):
            raise RuntimeError("SECRET-BODY +49 176 12345678")

    s = scan(repo, Boom(many(5)))
    assert s["status"] == "failed" and s["error_code"] == "internal_error"
    assert "SECRET-BODY" not in (s["error_message"] or "") and "SECRET-BODY" not in caplog.text


# --- cancellation ------------------------------------------------------------------------------------------------
def test_cancellation_stops_early_and_keeps_partial_results(repo):
    cancel = threading.Event()
    fake = FakeGmail(many(1000, domains=20))
    fake.on_metadata = lambda n: cancel.set() if n == 150 else None
    s = scan(repo, fake, ScanPlan("historical", "all", chunk=50, workers=1), cancel=cancel)
    assert s["status"] == "cancelled" and s["error_code"] is None
    assert len(fake.metadata_calls) < 1000 and fake.full_calls == []  # stopped before body downloads
    assert 0 < len(repo.list_services()) <= 20  # headers-only findings from what was already seen


def test_cancellation_during_analysis_keeps_every_discovered_service(repo):
    cancel = threading.Event()
    fake = FakeGmail(many(100, domains=10))
    orig = fake.get_message
    fake.get_message = lambda mid: (cancel.set() if len(fake.full_calls) == 3 else None, orig(mid))[1]
    s = scan(repo, fake, ScanPlan("historical", "all", workers=1), cancel=cancel)
    assert s["status"] == "cancelled" and len(repo.list_services()) == 10


# --- matching through the engine (DFB scenario end-to-end) -----------------------------------------------------------
def test_dfb_scenario_end_to_end_stays_discovered_but_never_matches(repo):
    dfb = msg(1, sender="DFB <noreply@dfb.de>", subject="Dein Bestätigungscode",
              body="Wir haben eine SMS an Deine Handynummer mit der Endung 80 gesendet.")
    s = scan(repo, FakeGmail([dfb]))
    svc = repo.list_services()[0]
    assert svc["domain"] == "dfb.de" and svc["level"] == EvidenceLevel.CONFLICTING.value
    assert all(e["level"] not in ("exact", "partial") for e in svc["evidence"]) and s["accounts_found"] == 1


def test_exact_and_partial_matches_are_found_in_a_full_scan(repo):
    mail = [
        msg(1, sender="Sec <security@acme.com>", subject="Security alert", body="Your phone number +49 176 12345678 was used."),
        msg(2, sender="Pay <no-reply@pay.com>", subject="Your verification code", body="SMS sent to your phone number ending in 5678"),
        msg(3, sender="Other <no-reply@other.com>", subject="Your verification code", body="SMS sent to your phone number ending in 9999"),
    ]
    scan(repo, FakeGmail(mail))
    levels = {s["domain"]: s["level"] for s in repo.list_services()}
    assert levels == {"acme.com": "exact", "pay.com": "partial", "other.com": "conflicting"}


def test_without_a_configured_number_nothing_can_match(repo):
    mail = [msg(1, sender="Sec <security@acme.com>", subject="Security alert", body="Your phone number +49 176 12345678 was used.")]
    scan(repo, FakeGmail(mail), old=None)
    assert repo.list_services()[0]["level"] == "phone_related"


# --- query construction ---------------------------------------------------------------------------------------------
def test_queries_cover_archived_mail_and_exclude_only_the_documented_folders():
    for mode in ("quick", "historical", "deep"):
        for q in build_queries(ScanPlan(mode, "all")):
            assert SCOPE in q and "in:inbox" not in q and "label:inbox" not in q
    assert "-in:chats" in SCOPE and "-in:drafts" in SCOPE and "-from:me" in SCOPE
    assert "in:anywhere" not in SCOPE  # spam/trash stay excluded via includeSpamTrash=false


def test_period_filters_and_deep_discovery_queries():
    today = date(2026, 10, 31)
    assert all("after:2025/10/31" in q for q in build_queries(ScanPlan("historical", "12m"), today))
    assert all("after:2023/11/01" in q for q in build_queries(ScanPlan("historical", "3y"), today))
    assert not any("after:" in q for q in build_queries(ScanPlan("historical", "all"), today))
    assert not any("after:" in q for q in build_queries(ScanPlan("quick"), today))
    historical, deep = build_queries(ScanPlan("historical", "all")), build_queries(ScanPlan("deep", "all"))
    assert len(deep) > len(historical) and set(historical) <= set(deep)
    assert any("noreply" in q for q in deep) and any("category:updates" in q for q in deep)


def test_german_and_english_terms_are_searched():
    joined = " ".join(build_queries(ScanPlan("historical", "all")))
    for term in ("Willkommen", "Bestätigungscode", "Sicherheitswarnung", "Telefonnummer", "Passwort zurücksetzen",
                 "Zwei-Faktor", "SMS", "account recovery", "verification code", "security alert"):
        assert term in joined


# --- memory ---------------------------------------------------------------------------------------------------------
def test_large_mailbox_is_streamed_not_held_in_memory(repo):
    body = "Thanks for joining. " + ("lorem ipsum " * 8000)  # ~96 KB per message
    fake = FakeGmail([msg(i, sender=f"S <no-reply@svc{i % 15}.com>", subject=f"Welcome to S{i % 15}", body=body) for i in range(600)])
    tracemalloc.start()
    try:
        s = scan(repo, fake, ScanPlan("historical", "all", per_domain_full_cap=10, chunk=50))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert s["status"] == "completed" and s["full_fetched"] == 150
    assert peak < 25 * 1024 * 1024  # ~58 MB of metadata+bodies flowed through; a few MB were live at once


# --- REGRESSION + diagnostics -------------------------------------------------------------------------------------
def test_scan_survives_queries_that_match_nothing(repo):
    """The real failure: some queries (e.g. account recovery) had zero hits. Those must just yield nothing."""
    class SparseGmail(FakeGmail):
        def list_page(self, query, page_token=None, max_results=500):
            if "account recovery" in query or "category:updates" in query:
                return Page([], None, None)  # what the client returns for Gmail's 204 No Content
            return super().list_page(query, page_token, max_results)

    for plan in (ScanPlan("quick", sample_size=25), ScanPlan("historical", "all"), ScanPlan("deep", "all")):
        repo.reset_evidence()
        s = scan(repo, SparseGmail(many(30, domains=3)), plan)
        assert s["status"] == "completed" and s["messages_examined"] > 0, plan.mode


def test_an_empty_mailbox_completes_cleanly(repo):
    s = scan(repo, FakeGmail([]))
    assert s["status"] == "completed" and s["messages_examined"] == 0 and s["accounts_found"] == 0


@pytest.mark.parametrize(
    "code,needle",
    [
        ("reauth_required", "reconnect"), ("unauthorized", "reconnect"), ("insufficient_permissions", "permission"),
        ("rate_limited", "rate-limiting"), ("invalid_request", "bug in NumberTrace"), ("network_error", "internet"),
        ("gmail_api_disabled", "Gmail API"), ("gmail_unavailable", "temporarily"),
    ],
)
def test_each_failure_category_gets_an_actionable_message(code, needle):
    assert needle.lower() in describe_failure(code).lower()


def test_unknown_failures_show_only_the_http_status():
    msg = describe_failure("gmail_api_error", 418)
    assert "HTTP 418" in msg and "unexpected response" in msg
    assert "HTTP 400, invalidArgument" in describe_failure("invalid_request", 400, "invalidArgument")


@pytest.mark.parametrize("code,status", [("invalid_request", 400), ("insufficient_permissions", 403), ("unauthorized", 401)])
def test_failed_scans_record_the_category_and_message(repo, code, status):
    class Failing(FakeGmail):
        def list_page(self, *a, **k):
            raise GmailApiError(code, status, "someReason")

    s = scan(repo, Failing(many(5)))
    assert s["status"] == "failed" and s["error_code"] == code
    assert s["error_message"] == describe_failure(code, status, "someReason") and "unexpected error" not in s["error_message"]
