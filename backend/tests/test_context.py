"""v0.3.1: two independent classifications per email (number match x association context), migration relevance,
user feedback and the stale-classifier mechanism. All data is synthetic."""

import json
import sqlite3
import threading

import pytest

from app import db as dbmod
from app.analysis.association import PERSISTENT, Association, classify_association
from app.analysis.classifier import ANALYZER_VERSION, account_signal, analyze_email, finding_from_metadata
from app.analysis.models import EmailKind
from app.analysis.models import EvidenceLevel as L
from app.analysis.relevance import TIER_RANK, assess, match_category
from app.db import init_db
from app.phone.numbers import OldNumber
from app.services.repository import Repository
from app.services.scan_service import ScanPlan, run_scan
from tests.conftest import make_app, record, store_credentials
from tests.fakes import FakeGmail, msg
from tests.test_api import H, fake_google

OLD = OldNumber("+4917612345678")  # synthetic
AMAZON = "Amazon.de <versandbestaetigung@amazon.de>"
SHOP_BODY = "Ihr Paket mit dem Artikel RISEOFLE 180cm Handy Stativ wurde zugestellt. Handy Halterung inklusive."


def analyse(sender, subject, body, old=OLD):
    return analyze_email(record(sender, subject, body), old)


def tier(f, version=ANALYZER_VERSION):
    row = {"level": f.level.value, "detail": f.detail, "context": f.context, "version": version, "rule": f.rule}
    return assess(row, ANALYZER_VERSION).tier


# --- 1/2: Amazon: "Handy" in a product title is not phone evidence -----------------------------------------------------
@pytest.mark.parametrize("subject", [
    'Geliefert: "RISEOFLE 180cm Handy Stativ..."',
    'In Zustellung: "RISEOFLE 180cm Handy Stativ..."',
    'Versendet: "RISEOFLE 180cm Handy Stativ..."',
    'Bestellt: "RISEOFLE 180cm Handy Stativ..."',
])
def test_amazon_delivery_mails_with_handy_in_the_title_are_not_phone_related(subject):
    rec = record(AMAZON, subject, SHOP_BODY)
    assert account_signal(rec) is None  # not even worth opening: nothing about an account
    assert finding_from_metadata(rec) is None
    assert analyze_email(rec, OLD) is None


def test_the_old_rule_would_have_fired_the_hypothesis_is_confirmed():
    from app.analysis.phone import PHONE_WORDS
    assert PHONE_WORDS.search('Geliefert: "RISEOFLE 180cm Handy Stativ"')  # the v0.3 trigger: a bare keyword


def test_amazon_order_confirmation_without_security_evidence_stays_discovered_and_transactional():
    # Even when an account-ish subject makes it worth reading, "Handy" in the item name stays inert.
    f = analyse(AMAZON, "Ihr Konto: Bestellt: Handy Stativ", SHOP_BODY + " Ihr Konto wurde belastet.")
    assert f is not None and f.level is L.DISCOVERED and f.context == "transaction"
    assert tier(f) == "none"


def test_generic_sms_footer_is_not_phone_security_evidence():
    body = "Welcome to Acme! Enjoy your stay.\n" * 5 + "\nUnsubscribe | Impressum\nGet SMS offers on your mobile phone."
    f = analyse("Acme <no-reply@acme.com>", "Welcome to Acme", body)
    assert f.level is L.DISCOVERED and tier(f) == "none"


# --- 3: real SMS security notifications keep their value -----------------------------------------------------------------
@pytest.mark.parametrize("subject,body", [
    ("Security alert", "Two-step verification is on. We send a verification code by SMS to your phone number."),
    ("Zwei-Faktor-Authentifizierung aktiviert", "Wir senden Ihnen einen Bestätigungscode per SMS an Ihre Handynummer."),
    ("Your account", "Your phone number was added to your account."),
])
def test_actual_account_security_sms_mails_are_phone_related_with_a_persistent_context(subject, body):
    f = analyse("Acme <security@acme.com>", subject, body)
    assert f.level is L.PHONE_RELATED
    assert Association(f.context) in PERSISTENT
    assert tier(f) == "medium"  # phone-based security, but no link to the old number yet


# --- 4: Gastronovi: an exact number given for a reservation ------------------------------------------------------------------
GASTRO = "Gastronovi <noreply@gastronovi.com>"
GASTRO_BODY = ("Vielen Dank für Ihre Reservierung im Restaurant Zur Linde am Samstag um 19 Uhr, Tisch für 4.\n"
               "Ihre Telefonnummer: 0176 12345678\nMit freundlichen Grüßen, Ihr Restaurant-Team")


def test_gastronovi_reservation_is_an_exact_match_but_low_migration_relevance():
    f = analyse(GASTRO, "Ihre Reservierung bei Zur Linde", GASTRO_BODY)
    assert f.level is L.EXACT  # the number genuinely matches ...
    assert f.context == "transaction"  # ... but it is a one-off reservation contact
    assert match_category(f.level.value, f.detail) == "exact"
    assert tier(f) == "low"
    assert f.kind is EmailKind.ACCOUNT_ACTIVITY  # v0.3 mislabelled such mails as account security


# --- 5: exact match in persistent settings ---------------------------------------------------------------------------------------
def test_exact_match_in_account_recovery_settings_is_high_relevance():
    f = analyse("Acme <security@acme.com>", "Account recovery", "Your recovery phone number is +49 176 12345678.")
    assert f.level is L.EXACT and f.context == "account_recovery" and tier(f) == "high"


def test_exact_match_in_profile_settings_is_high_relevance():
    f = analyse("Acme <hello@acme.com>", "Your account settings", "The mobile number saved in your profile: 0176 12345678")
    assert f.level is L.EXACT and f.context == "profile_phone" and tier(f) == "high"


# --- 6: weak masked suffix ------------------------------------------------------------------------------------------------------------
def test_two_digit_suffix_ranks_below_a_strong_match():
    weak = analyse("Acme <security@acme.com>", "Security alert", "A code was sent to your phone ending in 78.")
    strong = analyse("Acme <security@acme.com>", "Security alert", "A code was sent to your phone, Endziffern 5678.")
    assert match_category(weak.level.value, weak.detail) == "partial_weak"
    assert match_category(strong.level.value, strong.detail) == "partial_strong"
    assert tier(weak) == "medium" and tier(strong) == "high"
    exact = analyse("Acme <security@acme.com>", "Account recovery", "Recovery phone number: 0176 12345678")
    def score(f):
        return assess({"level": f.level.value, "detail": f.detail, "context": f.context, "version": ANALYZER_VERSION, "rule": f.rule}, ANALYZER_VERSION).score
    assert score(exact) > score(strong) > score(weak)


def test_weak_suffix_in_a_transaction_is_low():
    f = analyse(GASTRO, "Ihre Reservierung", "Wir erreichen Sie unter Ihrer Rufnummer 0176 ****** 78. Tisch für 2.")
    assert f.level is L.PARTIAL and match_category(f.level.value, f.detail) == "partial_weak" and tier(f) == "low"


def test_different_number_is_never_relevant():
    f = analyse("Acme <security@acme.com>", "Account recovery", "Your recovery phone number is +49 151 99999999.")
    assert f.level is L.CONFLICTING and tier(f) == "none"


def test_unknown_context_is_treated_conservatively():
    f = analyse("Acme <hello@acme.com>", "Welcome to Acme", "Call me back on your mobile 0176 12345678 anytime.")
    ctx = classify_association("x", "", "nothing special here", None)
    assert ctx.context is Association.UNKNOWN
    assert TIER_RANK[tier(f)] <= TIER_RANK["medium"]


# --- 7: a service with transactional AND security mail ---------------------------------------------------------------------------------
def test_service_with_transactional_and_security_mail_keeps_the_security_evidence(tmp_path):
    path = tmp_path / "n.db"
    init_db(path)
    repo = Repository(path)
    sid = repo.create_scan("deep", "all", 10, True)
    shop = [
        analyse("Shop <shop@shop.de>", "Ihre Bestellung", "Lieferung am Montag. Telefon: 0176 12345678"),  # exact, transaction
        analyse("Shop <shop@shop.de>", "Security alert", "Two-step verification code is sent by SMS to your phone number ending in 5678."),
    ]
    for i, f in enumerate(shop):
        shop[i] = type(f)(**{**f.__dict__, "message_id": f"m{i:07d}"})
    repo.save_findings(sid, shop)
    svc = repo.list_services()[0]
    assert svc["relevance"] == "high" and svc["context"] == "security_2fa" and svc["match"] == "partial_strong"
    by = {e["message_id"]: e for e in svc["evidence"]}
    assert by["m0000000"]["relevance"] == "low" and by["m0000000"]["assoc"] == "transaction"


def test_service_ranking_follows_relevance_not_phone_words(tmp_path):
    path = tmp_path / "n.db"
    init_db(path)
    repo = Repository(path)
    sid = repo.create_scan("deep", "all", 10, True)
    gastro = analyse(GASTRO, "Ihre Reservierung", GASTRO_BODY)
    sms = analyse("Bank <security@bank.de>", "Security alert", "Two-step verification: a code is sent by SMS to your phone.")
    repo.save_findings(sid, [type(gastro)(**{**gastro.__dict__, "message_id": "g0000001"}), type(sms)(**{**sms.__dict__, "message_id": "b0000001"})])
    ranked = sorted(repo.list_services(), key=lambda s: -s["priority"])
    assert [s["domain"] for s in ranked] == ["bank.de", "gastronovi.com"]  # SMS security outranks an exact reservation number
    assert ranked[1]["level"] == "exact" and ranked[1]["relevance"] == "low"


# --- 8: feedback ------------------------------------------------------------------------------------------------------------------------------
def _app_with_finding(settings, text=GASTRO_BODY):
    app, client = make_app(settings, fake_google)
    ctx = app.state.ctx
    sid = ctx.repo.create_scan("deep", "all", 10, True)
    f = analyse(GASTRO, "Ihre Reservierung", text)
    ctx.repo.save_findings(sid, [type(f)(**{**f.__dict__, "message_id": "abc12345"})])
    return app, client, ctx


def test_feedback_changes_ranking_survives_rescans_and_can_be_reversed(settings):
    app, client, ctx = _app_with_finding(settings)
    get = lambda: client.get("/api/accounts").json()["accounts"][0]  # noqa: E731
    assert get()["relevance"] == "low"

    r = client.put("/api/findings/abc12345/feedback", headers=H, json={"verdict": "relevant"})
    assert r.status_code == 200 and r.json()["relevance"] == "high" and r.json()["evidence"][0]["feedback"] == "relevant"

    # a rescan rewrites the finding but the user's verdict stays
    sid2 = ctx.repo.create_scan("deep", "all", 10, True)
    again = analyse(GASTRO, "Ihre Reservierung", GASTRO_BODY)
    ctx.repo.save_findings(sid2, [type(again)(**{**again.__dict__, "message_id": "abc12345"})])
    assert get()["relevance"] == "high"
    ctx.repo.delete_scan_results()  # even "delete scan results" keeps the user's own verdicts
    ctx.repo.save_findings(ctx.repo.create_scan("deep", "all", 10, True), [type(again)(**{**again.__dict__, "message_id": "abc12345"})])
    assert get()["evidence"][0]["feedback"] == "relevant"

    for verdict, expected in (("not_relevant", "none"), ("incorrect", "none"), ("unsure", "low")):
        assert client.put("/api/findings/abc12345/feedback", headers=H, json={"verdict": verdict}).json()["relevance"] == expected
    r = client.delete("/api/findings/abc12345/feedback", headers=H)
    assert r.json()["relevance"] == "low" and r.json()["evidence"][0]["feedback"] is None  # reversible


def test_feedback_validation_and_security(settings):
    app, client, ctx = _app_with_finding(settings)
    assert client.put("/api/findings/abc12345/feedback", headers=H, json={"verdict": "bogus"}).status_code == 422
    assert client.put("/api/findings/doesnotexist/feedback", headers=H, json={"verdict": "relevant"}).status_code == 404
    assert client.put("/api/findings/abc12345/feedback", json={"verdict": "relevant"}).status_code == 403  # needs the CSRF header
    assert client.put("/api/findings/abc12345/feedback", headers={**H, "Origin": "http://evil.example"}, json={"verdict": "relevant"}).status_code == 403


def test_feedback_does_not_touch_migration_status_or_notes(settings):
    app, client, ctx = _app_with_finding(settings)
    acc = client.get("/api/accounts").json()["accounts"][0]
    client.patch(f"/api/accounts/{acc['id']}", headers=H, json={"migration_status": "needs_update", "notes": "keep"})
    client.put("/api/findings/abc12345/feedback", headers=H, json={"verdict": "not_relevant"})
    after = client.get("/api/accounts").json()["accounts"][0]
    assert (after["migration_status"], after["notes"]) == ("needs_update", "keep")


def test_feedback_is_stored_locally_and_nothing_is_trained(settings):
    app, client, ctx = _app_with_finding(settings)
    client.put("/api/findings/abc12345/feedback", headers=H, json={"verdict": "incorrect"})
    conn = sqlite3.connect(ctx.repo.db_path)
    assert conn.execute("SELECT verdict FROM finding_feedback").fetchall() == [("incorrect",)]
    # the classifier is a pure function of the email text: the verdict is not an input to it
    again = analyse(GASTRO, "Ihre Reservierung", GASTRO_BODY)
    assert again.level is L.EXACT and again.context == "transaction"


# --- stale / classifier version -----------------------------------------------------------------------------------------------------------------
def _v3_db(path):
    real = dbmod.MIGRATIONS
    dbmod.MIGRATIONS = real[:3]
    try:
        init_db(path)
    finally:
        dbmod.MIGRATIONS = real
    conn = sqlite3.connect(path)
    now = "2026-10-31T10:00:00+00:00"
    conn.execute("INSERT INTO scans (id,status,started_at,finished_at,sample_size,mode,period) VALUES (1,'completed',?,?,100,'deep','all')", (now, now))
    conn.execute("INSERT INTO services (id,domain,service_name,source,migration_status,notes,created_at,updated_at) "
                 "VALUES (1,'amazon.de','Amazon','scan','needs_update','mine',?,?)", (now, now))
    conn.execute("INSERT INTO services (id,domain,service_name,source,created_at,updated_at) VALUES (2,'gastronovi.com','Gastronovi','scan',?,?)", (now, now))
    conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at) "
                 "VALUES ('a0000001',1,1,3,'account_activity','phone_related','phone_mentioned_in_account_email','Geliefert: Handy Stativ','2026-05-01')")
    conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,detail,subject,sent_at) "
                 "VALUES ('g0000001',2,1,3,'security','exact','exact_number_match',NULL,'Reservierung','2026-05-02')")
    conn.commit()
    conn.close()


def test_v3_database_migrates_to_v4_with_backup_and_keeps_everything(tmp_path):
    path = tmp_path / "n.db"
    _v3_db(path)
    original = path.read_bytes()
    init_db(path)
    assert (tmp_path / "n.db.bak-v3").read_bytes() == original
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert conn.execute("SELECT COUNT(*) FROM findings WHERE context IS NULL").fetchone()[0] == 2  # nothing is silently reclassified
    assert conn.execute("SELECT migration_status, notes FROM services WHERE id=1").fetchone() == ("needs_update", "mine")
    assert conn.execute("SELECT COUNT(*) FROM finding_feedback").fetchone()[0] == 0


def test_old_findings_are_flagged_for_reanalysis_and_never_presented_as_reclassified(tmp_path):
    path = tmp_path / "n.db"
    _v3_db(path)
    init_db(path)
    repo = Repository(path)
    by = {s["domain"]: s for s in repo.list_services()}
    amazon, gastro = by["amazon.de"], by["gastronovi.com"]
    assert amazon["top_stale"] and amazon["stale_count"] == 1 and amazon["relevance"] == "low"  # the keyword rule is distrusted
    assert gastro["top_stale"] and gastro["context"] == "unknown" and gastro["relevance"] == "medium"  # never "high" while stale
    assert repo.cache_stats()["stale_pending_reprocessing"] == 2
    assert repo.seen_ids() == set()  # the next scan re-examines them
    assert amazon["migration_status"] == "needs_update"


def test_a_header_only_guess_does_not_overwrite_full_text_evidence(tmp_path):
    path = tmp_path / "n.db"
    init_db(path)
    repo = Repository(path)
    sid = repo.create_scan("deep", "all", 10, True)
    full = analyse("Acme <security@acme.com>", "Account recovery", "Your recovery phone number is +49 176 12345678.")
    full = type(full)(**{**full.__dict__, "message_id": "f0000001"})
    repo.save_findings(sid, [full])
    meta = finding_from_metadata(record("Acme <security@acme.com>", "Account recovery", "x"))
    meta = type(meta)(**{**meta.__dict__, "message_id": "f0000001"})
    repo.save_findings(sid, [meta])
    ev = repo.list_services()[0]["evidence"]
    assert len(ev) == 1 and ev[0]["level"] == "exact"


def test_accounts_api_exposes_both_classifications(settings):
    app, client, ctx = _app_with_finding(settings, "Ihre Telefonnummer: 0176 12345678")
    acc = client.get("/api/accounts").json()["accounts"][0]
    assert acc["match"] == "exact" and acc["context"] == "transaction" and acc["relevance"] == "low"
    assert acc["evidence"][0]["match"] == "exact" and acc["evidence"][0]["context"] == "transaction"
    assert "usually one-off" in acc["evidence"][0]["explanation"]
    summary = client.get("/api/accounts").json()["summary"]
    assert summary["relevance"] == {"high": 0, "medium": 0, "low": 1, "none": 0}


def test_scanning_end_to_end_applies_the_new_rules(tmp_path):
    path = tmp_path / "n.db"
    init_db(path)
    repo = Repository(path)
    fake = FakeGmail([
        msg(1, AMAZON, 'Geliefert: "RISEOFLE 180cm Handy Stativ"', SHOP_BODY),
        msg(2, GASTRO, "Willkommen bei Zur Linde: Ihre Reservierung", GASTRO_BODY),
        msg(3, "Bank <security@bank.de>", "Security alert", "Code by SMS to your phone number ending in 5678. Two-step verification."),
    ])
    sid = repo.create_scan("historical", "all", 100, True)
    run_scan(sid, fake, repo, OLD, ScanPlan("historical", "all", comprehensive=True), threading.Event())
    by = {s["domain"]: s for s in repo.list_services()}
    assert "amazon.de" not in by  # a delivery mail is not an account finding
    assert by["gastronovi.com"]["relevance"] == "low" and by["bank.de"]["relevance"] == "high"
    assert json.loads(repo.get_scan(sid)["warnings"] if isinstance(repo.get_scan(sid)["warnings"], str) else "[]") == []
