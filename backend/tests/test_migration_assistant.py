"""v0.4: service categories, transparent priority, user overrides, the migration queue and progress, guidance data, and
re-analysis diagnostics. Synthetic data only."""

import copy
import sqlite3
import threading
from datetime import UTC, datetime

import pytest

from app import db as dbmod
from app.analysis.models import EmailKind, Finding
from app.analysis.models import EvidenceLevel as L
from app.db import init_db
from app.services import registry
from app.services.known_services import SETTINGS_URLS
from app.services.priority import assess
from app.services.registry import RegistryError, guide_id_for, lookup, validate_guide
from app.services.repository import Repository
from tests.conftest import make_app
from tests.fakes import FakeGmail
from tests.test_api import H, fake_google
from tests.test_reanalysis import GatedFake, account, build, reanalyse

NOW = datetime(2026, 11, 1, tzinfo=UTC)


def fnd(mid, domain, name, kind=EmailKind.REGISTRATION, level=L.DISCOVERED, context="registration", rule="account_email", sent=None):
    return Finding(mid, domain, name, kind, level, rule, None, None, "subject", sent or datetime(2026, 5, 1, tzinfo=UTC), context)


@pytest.fixture
def repo(tmp_path):
    init_db(tmp_path / "n.db")
    return Repository(tmp_path / "n.db")


def add(repo, *findings):
    sid = repo.create_scan("deep", "all", 10, True)
    repo.save_findings(sid, list(findings))


def svc(repo, domain):
    return next(s for s in repo.list_services() if s["domain"] == domain)


def imp(repo, domain, **override):
    s = svc(repo, domain)
    s.update(override)
    return assess(s, NOW)


# --- registry / categorisation ----------------------------------------------------------------------------------------------
def test_registry_categorises_known_services_and_parent_domains():
    assert lookup("amazon.de").category.id == "shopping"
    assert lookup("paypal.com").category.id == "payment"
    assert lookup("accounts.google.com").category.id == "email"  # parent-domain fallback
    assert lookup("sparkasse.de").category.importance == "critical"
    assert lookup("kleinanzeigen.de").guide == "kleinanzeigen"
    assert lookup("steampowered.com").category.id == "gaming"
    assert lookup("unknown-shop.example") is None


def test_every_registry_entry_points_at_a_real_category_and_guide():
    registry._load.cache_clear()
    cats, services, data = registry._load()
    assert {c.importance for c in cats.values()} <= set(registry.IMPORTANCE)
    assert all(s.guide is None or s.guide in data["guides"] for s in services.values())


# --- priority: importance is separate from phone evidence -----------------------------------------------------------------
def test_important_accounts_are_critical_even_without_any_phone_evidence(repo):
    add(repo, fnd("g0000001", "google.com", "Google"), fnd("p0000001", "paypal.com", "PayPal"), fnd("b0000001", "sparkasse.de", "Sparkasse"))
    for domain in ("google.com", "paypal.com", "sparkasse.de"):
        s = svc(repo, domain)
        assert s["level"] == "discovered" and s["relevance"] == "none"  # no phone evidence at all ...
        got = assess(s, NOW)
        assert got.level == "critical" and got.source == "registry" and got.category  # ... still critical
        assert "Why" not in got.reason and len(got.reason) > 20


def test_category_levels_follow_the_spec(repo):
    add(repo, *[fnd(f"m{i:07d}", d, d) for i, d in enumerate(["whatsapp.com", "instagram.com", "amazon.de", "github.com", "steampowered.com", "netflix.com"])])
    levels = {d: imp(repo, d).level for d in ["whatsapp.com", "instagram.com", "amazon.de", "github.com", "steampowered.com", "netflix.com"]}
    assert levels == {"whatsapp.com": "high", "instagram.com": "high", "amazon.de": "high", "github.com": "high",
                      "steampowered.com": "medium", "netflix.com": "medium"}


def test_exact_number_in_a_reservation_does_not_make_an_unknown_service_important(repo):
    add(repo, fnd("r0000001", "zur-linde.example", "Zur Linde", EmailKind.ACCOUNT_ACTIVITY, L.EXACT, "transaction", "exact_number_match"))
    s = svc(repo, "zur-linde.example")
    assert s["match"] == "exact" and s["relevance"] == "low"
    got = assess(s, NOW)
    assert got.level == "low" and "transactional" in got.reason  # importance and evidence are evaluated separately


def test_unknown_services_get_conservative_defaults(repo):
    add(repo, fnd("u0000001", "mystery.example", "Mystery"),  # registration mail
        fnd("u0000002", "orders.example", "Orders", EmailKind.ACCOUNT_ACTIVITY, context="transaction"),
        fnd("u0000003", "silent.example", "Silent", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    assert imp(repo, "mystery.example").level == "medium"
    assert imp(repo, "orders.example").level == "low"
    assert imp(repo, "silent.example").level == "low" and "No established account evidence" in imp(repo, "silent.example").reason


def test_marketing_only_services_are_low_and_not_proof_of_an_account(repo):
    add(repo, fnd("k0000001", "paypal.com", "PayPal", EmailKind.MARKETING, context="marketing"))
    s = svc(repo, "paypal.com")
    assert s["marketing_only"] is True
    got = assess(s, NOW)
    assert got.level == "low" and "marketing" in got.reason.lower()  # even a critical-category brand


def test_inactive_services_drop_to_low_but_critical_accounts_stay(repo):
    add(repo, fnd("o0000001", "epicgames.com", "Epic", sent=datetime(2018, 1, 1, tzinfo=UTC)),
        fnd("o0000002", "sparkasse.de", "Sparkasse", sent=datetime(2018, 1, 1, tzinfo=UTC)))
    assert imp(repo, "epicgames.com").level == "low" and "inactive" in imp(repo, "epicgames.com").reason
    assert imp(repo, "sparkasse.de").level == "critical"


def test_user_override_wins_and_explains_itself(repo):
    add(repo, fnd("v0000001", "silent.example", "Silent", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    got = imp(repo, "silent.example", importance_override="critical")
    assert (got.level, got.source) == ("critical", "user") and "You set" in got.reason


# --- API: overrides, confirmation, queue, progress -----------------------------------------------------------------------------
def _app(settings, *findings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, *findings)
    return app, client


def acc(client, domain):
    return next(a for a in client.get("/api/accounts").json()["accounts"] if a["domain"] == domain)


def test_api_exposes_priority_reason_category_guide_and_evidence_label(settings):
    _, client = _app(settings, fnd("g0000001", "google.com", "Google"), fnd("x0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    g = acc(client, "google.com")
    assert (g["importance"], g["importance_source"], g["category"], g["guide_id"]) == ("critical", "registry", "email", "google")
    assert g["importance_reason"] and g["account_evidence"] == "emails" and g["in_queue"] is True
    m = acc(client, "mystery.example")
    assert (m["importance"], m["guide_id"], m["account_evidence"]) == ("low", "generic", "none")


def test_priority_override_and_account_confirmation_via_the_api(settings):
    _, client = _app(settings, fnd("x0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    a = acc(client, "mystery.example")
    r = client.patch(f"/api/accounts/{a['id']}", headers=H, json={"importance": "critical"}).json()
    assert (r["importance"], r["importance_source"], r["importance_override"]) == ("critical", "user", "critical")
    r = client.patch(f"/api/accounts/{a['id']}", headers=H, json={"confirmed": True}).json()
    assert r["confirmed"] is True and r["importance"] == "critical" and r["account_evidence"] == "confirmed"  # override kept
    r = client.patch(f"/api/accounts/{a['id']}", headers=H, json={"importance": "auto"}).json()
    assert r["importance_override"] is None and r["importance_source"] == "rule" and r["confirmed"] is True
    assert client.patch(f"/api/accounts/{a['id']}", headers=H, json={"importance": "urgent"}).status_code == 422
    assert client.patch(f"/api/accounts/{a['id']}", headers=H, json={"notes": "n"}).json()["importance_override"] is None  # omitted = untouched


def test_marketing_only_services_stay_out_of_the_queue_until_the_user_confirms_them(settings):
    _, client = _app(settings, fnd("k0000001", "paypal.com", "PayPal", EmailKind.MARKETING, context="marketing"),
                     fnd("g0000001", "google.com", "Google"))
    body = client.get("/api/accounts").json()
    assert body["summary"]["queue"]["excluded_marketing_only"] == 1 and body["summary"]["queue"]["remaining"] == 1
    p = acc(client, "paypal.com")
    assert p["in_queue"] is False and p["queue_position"] is None
    client.patch(f"/api/accounts/{p['id']}", headers=H, json={"confirmed": True})
    body = client.get("/api/accounts").json()
    assert body["summary"]["queue"]["excluded_marketing_only"] == 0 and body["summary"]["queue"]["remaining"] == 2
    assert acc(client, "paypal.com")["importance"] == "critical"  # once you say it is yours, its category applies


def test_queue_order_and_progress_distinguish_reviewed_from_updated(settings):
    _, client = _app(settings,
        fnd("a0000001", "google.com", "Google"), fnd("a0000002", "sparkasse.de", "Sparkasse"), fnd("a0000003", "whatsapp.com", "WhatsApp"),
        fnd("a0000004", "steampowered.com", "Steam"), fnd("a0000005", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"),
        fnd("a0000006", "paypal.com", "PayPal"), fnd("a0000007", "spam.example", "Spam", EmailKind.MARKETING, context="marketing"))
    ids = {a["domain"]: a["id"] for a in client.get("/api/accounts").json()["accounts"]}
    # PayPal is already updated, Steam reviewed as "not linked", WhatsApp needs a change, the rest untouched
    client.patch(f"/api/accounts/{ids['paypal.com']}", headers=H, json={"migration_status": "updated"})
    client.patch(f"/api/accounts/{ids['steampowered.com']}", headers=H, json={"migration_status": "not_linked"})
    client.patch(f"/api/accounts/{ids['whatsapp.com']}", headers=H, json={"migration_status": "needs_update"})
    body = client.get("/api/accounts").json()
    q = body["summary"]["queue"]
    assert q["in_scope"] == 6 and q["excluded_marketing_only"] == 1  # spam.example is excluded from the required work
    assert q["remaining"] == 4 and (q["critical_remaining"], q["high_remaining"], q["low_remaining"]) == (2, 1, 1)
    assert q["updated"] == 1 and q["not_linked"] == 1 and q["needs_update"] == 1
    assert q["reviewed"] == 3 and q["resolved"] == 2  # reviewed (looked at) is not the same as updated (changed)
    assert (q["reviewed_percent"], q["updated_percent"], q["resolved_percent"]) == (50, 17, 33)
    order = [a["domain"] for a in sorted((a for a in body["accounts"] if a["queue_position"]), key=lambda a: a["queue_position"])]
    assert order[:2] in (["google.com", "sparkasse.de"], ["sparkasse.de", "google.com"])  # critical first
    assert order[2:] == ["whatsapp.com", "mystery.example"]  # then high, then low
    assert q["next"]["service_name"] in ("Google", "Sparkasse") and q["next"]["importance"] == "critical" and q["next"]["reason"]


def test_needs_update_comes_first_within_the_same_priority(settings):
    _, client = _app(settings, fnd("a0000001", "google.com", "Google"), fnd("a0000002", "sparkasse.de", "Sparkasse"))
    ids = {a["domain"]: a["id"] for a in client.get("/api/accounts").json()["accounts"]}
    client.patch(f"/api/accounts/{ids['sparkasse.de']}", headers=H, json={"migration_status": "needs_update"})
    assert client.get("/api/accounts").json()["summary"]["queue"]["next"]["service_name"] == "Sparkasse"


# --- persistence --------------------------------------------------------------------------------------------------------------------
def test_user_decisions_survive_rescans_and_clearing_scan_data(repo):
    add(repo, fnd("s0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    sid = svc(repo, "mystery.example")["id"]
    repo.update_service(sid, "needs_update", "keep", importance_override="high", confirmed=True)
    add(repo, fnd("s0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"), fnd("s0000009", "mystery.example", "Mystery"))  # a rescan
    s = svc(repo, "mystery.example")
    assert (s["migration_status"], s["notes"], s["importance_override"], s["confirmed"]) == ("needs_update", "keep", "high", 1)
    repo.delete_scan_results()
    s = svc(repo, "mystery.example")  # touched by the user, so it is not removed
    assert (s["migration_status"], s["importance_override"], s["confirmed"]) == ("needs_update", "high", 1)
    # a service with only an override (nothing else) is also kept
    add(repo, fnd("s0000010", "other.example", "Other"))
    repo.update_service(svc(repo, "other.example")["id"], importance_override="critical")
    repo.delete_scan_results()
    assert svc(repo, "other.example")["importance_override"] == "critical"


def test_user_decisions_survive_reanalysis(settings):
    app, client, ctx, fake, messages = build(settings)
    client.patch("/api/accounts/2", headers=H, json={"migration_status": "updated", "notes": "done", "importance": "critical", "confirmed": True})
    reanalyse(client, None)  # bulk
    g = account(client, "gastronovi.com")
    assert (g["migration_status"], g["notes"], g["importance_override"], g["confirmed"]) == ("updated", "done", "critical", True)


# --- migration v5 -> v6 -------------------------------------------------------------------------------------------------------------
def test_v5_database_migrates_to_v6_with_backup_and_identical_behaviour(tmp_path):
    path = tmp_path / "n.db"
    real = dbmod.MIGRATIONS
    dbmod.MIGRATIONS = real[:5]
    try:
        init_db(path)
    finally:
        dbmod.MIGRATIONS = real
    conn = sqlite3.connect(path)
    now = "2026-10-31T10:00:00+00:00"
    conn.execute("INSERT INTO services (id,domain,service_name,source,migration_status,notes,created_at,updated_at) VALUES (1,'google.com','Google','scan','needs_update','mine',?,?)", (now, now))
    conn.execute("INSERT INTO findings (message_id,service_id,version,kind,level,rule,subject,context) VALUES ('g0000001',1,5,'registration','discovered','account_email','s','registration')")
    conn.commit()
    conn.close()
    original = path.read_bytes()
    init_db(path)
    assert (tmp_path / "n.db.bak-v5").read_bytes() == original
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert conn.execute("SELECT importance_override, confirmed, migration_status, notes FROM services").fetchone() == (None, 0, "needs_update", "mine")
    assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 1


# --- guidance data ------------------------------------------------------------------------------------------------------------------------
def test_guides_are_valid_https_vendor_links_and_unverified_guides_have_no_links():
    data = registry.all_guides()
    ids = {g["id"] for g in data["guides"]}
    assert {"google", "apple", "microsoft", "whatsapp", "paypal", "amazon", "instagram", "tiktok", "discord", "github", "steam",
            "kleinanzeigen", "generic", "generic_banking"} <= ids
    for g in data["guides"]:
        validate_guide(g["id"], g)
        assert g["steps"] and g["where"]
        if not g["verified"]:
            assert not g["settings_url"] and not g["help_url"]  # never an unverified deep link
        else:
            assert g["verified_on"]
        text = " ".join(g["steps"] + g.get("security", [])).lower()
        assert "password:" not in text  # guidance never asks for secrets
    assert data["verification_note"]


def test_guide_settings_urls_match_the_hand_verified_table():
    for g in registry.all_guides()["guides"]:
        if g["settings_url"]:
            assert g["settings_url"] in SETTINGS_URLS.values()


@pytest.mark.parametrize("guide,problem", [
    ({"verified": True, "verified_on": "2026-01-01", "steps": ["x"], "official_domains": ["example.com"], "help_url": "http://example.com/x"}, "https"),
    ({"verified": True, "verified_on": "2026-01-01", "steps": ["x"], "official_domains": ["example.com"], "help_url": "https://evil.example.org/x"}, "vendor"),
    ({"verified": True, "verified_on": "2026-01-01", "steps": ["x"], "official_domains": ["example.com"], "help_url": "https://example.com.evil.io/x"}, "vendor"),
    ({"verified": False, "official_domains": [], "help_url": "https://example.com/x"}, "unverified"),
    ({"verified": True, "steps": ["x"], "official_domains": ["example.com"]}, "verified_on"),
])
def test_invalid_guide_data_is_rejected(guide, problem):
    with pytest.raises(RegistryError, match=problem):
        validate_guide("t", copy.deepcopy(guide))


def test_unknown_services_get_clearly_unverified_generic_guidance():
    assert guide_id_for("mystery.example") == "generic"
    assert guide_id_for("sparkasse.de") == "generic_banking"
    assert guide_id_for("amazon.de") == "amazon"
    for gid in ("generic", "generic_banking"):
        assert registry.get_guide(gid)["verified"] is False


def test_guides_endpoint_serves_local_static_data(settings):
    _, client = make_app(settings, fake_google)
    body = client.get("/api/guides").json()
    assert len(body["guides"]) >= 14 and body["verification_note"]
    assert client.post("/api/guides", headers=H).status_code == 405  # read-only


# --- re-analysis reliability and diagnostics --------------------------------------------------------------------------------
def test_transient_failure_is_recovered_by_one_bounded_retry_and_reported(settings):
    _, client, ctx, fake, messages = build(settings)
    fake.fail_full_times[messages[0]["id"]] = 1  # one rate-limit answer, then fine
    reanalyse(client, 1)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed" and job["retried"] == 1 and job["remaining_stale"] == 0 and job["issues"] == {}
    assert account(client, "amazon.de")["stale_count"] == 0


def test_persistent_failure_is_never_reported_as_success_and_names_the_reason(settings):
    _, client, ctx, fake, messages = build(settings)
    fake.fail_full[messages[1]["id"]] = "gmail_unavailable"
    reanalyse(client, 1)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed_with_warnings" and job["remaining_stale"] == 1 and job["issues"] == {"read_failed": 1}
    stale = [e for e in account(client, "amazon.de")["evidence"] if e["stale"]]
    assert len(stale) == 1 and stale[0]["stale_reason"] == "read_failed" and stale[0]["stale_detail"] == "gmail_unavailable"
    del fake.fail_full[messages[1]["id"]]
    reanalyse(client, 1)
    assert account(client, "amazon.de")["stale_count"] == 0
    assert ctx.repo.reanalysis_issues(1) == []  # the diagnostic is cleared once the finding is fixed


def test_unavailable_messages_are_explained(settings):
    _, client, ctx, fake, messages = build(settings)
    fake.fail_full[messages[0]["id"]] = "not_found"
    reanalyse(client, 1)
    job = client.get("/api/reanalysis/current").json()
    assert job["issues"] == {"unavailable": 1}
    assert next(e for e in account(client, "amazon.de")["evidence"] if e["stale"])["stale_reason"] == "unavailable"


def test_an_analysis_error_on_one_message_does_not_abort_the_job(settings, monkeypatch):
    _, client, ctx, fake, messages = build(settings)
    import app.services.reanalysis as mod
    real = mod.analyze_email

    def flaky(rec, old):
        if rec.message_id == messages[2]["id"]:
            raise ValueError("boom with private text")
        return real(rec, old)

    monkeypatch.setattr(mod, "analyze_email", flaky)
    reanalyse(client, None)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed_with_warnings" and job["issues"] == {"analysis_error": 1} and job["reanalysed"] == 5
    bad = next(e for e in account(client, "amazon.de")["evidence"] if e["stale"])
    assert bad["stale_reason"] == "analysis_error" and bad["stale_detail"] == "ValueError"  # class name only, never the text
    assert "private" not in str(client.get("/api/reanalysis/current").json())


def test_cancelled_jobs_record_which_findings_were_not_attempted(settings):
    app, client, ctx, fake, _m = build(settings, extra_amazon=24, fake_cls=GatedFake)
    fake.gate.clear()
    t = threading.Thread(target=lambda: reanalyse(client, 1), daemon=True)
    t.start()
    assert fake.entered.wait(10)
    jid = client.get("/api/reanalysis/current").json()["id"]
    client.post(f"/api/reanalysis/{jid}/cancel", headers=H)
    fake.gate.set()
    t.join(15)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "cancelled" and job["issues"].get("not_attempted", 0) > 0
    assert job["remaining_stale"] == sum(job["issues"].values())


def test_a_finding_that_is_still_stale_without_any_error_is_reported_as_unexplained(settings, monkeypatch):
    _, client, ctx, fake, messages = build(settings)
    real = Repository.replace_findings
    monkeypatch.setattr(Repository, "replace_findings", lambda self, updates: real(self, [f for f in updates if f.message_id != messages[0]["id"]]))
    reanalyse(client, 1)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed_with_warnings" and job["issues"] == {"unexplained": 1}  # surfaced, not hidden


def test_clean_run_is_reported_clean(settings):
    _, client, *_ = build(settings)
    reanalyse(client, None)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed" and job["remaining_stale"] == 0 and job["issues"] == {} and job["reanalysed"] == 6
