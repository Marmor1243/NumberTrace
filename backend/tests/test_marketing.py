"""v0.3.3: promotional mail is not account evidence. Synthetic emails modelled on the two real cases (a discount
campaign and an emoji football newsletter). The real bodies were never read; the tests reproduce the *mechanisms*."""

import sqlite3
from datetime import UTC, datetime

import pytest

from app import db as dbmod
from app.analysis.association import Association, classify_association
from app.analysis.classifier import ANALYZER_VERSION, account_signal, analyze_email, detect_kind, finding_from_metadata
from app.analysis.marketing import is_marketing, promotional_subject
from app.analysis.models import EmailKind, EmailRecord
from app.analysis.models import EvidenceLevel as L
from app.db import init_db
from app.phone.numbers import OldNumber
from app.services.repository import Repository
from tests.conftest import make_app, record, store_credentials
from tests.fakes import FakeGmail, msg
from tests.test_api import H, fake_google

OLD = OldNumber("+4917612345678")  # synthetic
CD_SUBJECT = "Your 10% Off Payday Discount Has Arrived"
CD_SNIPPET = "Your code is PAYDAY10. Verify your cart and secure your savings today."
CD_BODY = "Hi! Use your code PAYDAY10 at checkout. Verify your email preferences or log in to your account for more deals."
BL_SUBJECT = "💥 TOP TRANSFER IN DER BUNDESLIGA 💥"
BL_SNIPPET = "Willkommen im Club! Jetzt zur Registrierung im Fan-Shop und Konto sichern."


def mail(sender, subject, snippet, body="", bulk=False):
    return EmailRecord("m1", sender, subject, datetime(2025, 5, 1, tzinfo=UTC), snippet, body, list_unsubscribe=bulk, bulk=bulk)


# --- the mechanism, reproduced -------------------------------------------------------------------------------------------------
def test_old_kind_patterns_matched_promo_wording():
    """Why v0.3.2 called these account mail: the kind regexes fired on subject+snippet wording alone and ignored bulk headers."""
    assert detect_kind("Hello", "Your code is PAYDAY10") is None  # a promo code is not a verification code (now)
    assert detect_kind("Hello", "Verify your cart") is None  # "verify your" now needs an account noun
    assert detect_kind("Hello", "Willkommen im Club, Registrierung offen") is EmailKind.REGISTRATION  # still a raw cue ...
    assert account_signal(mail("Club <n@club.de>", BL_SUBJECT, BL_SNIPPET)) is None  # ... but marketing vetoes it


@pytest.mark.parametrize("bulk", [False, True])
def test_cdkeys_style_discount_mail_is_marketing_not_security_or_verification(bulk):
    rec = mail("CDKeys <news@cdkeys.com>", CD_SUBJECT, CD_SNIPPET, CD_BODY, bulk)
    assert promotional_subject(CD_SUBJECT) and is_marketing(rec.subject, rec.snippet, rec.text, bulk)
    assert account_signal(rec) is None
    assert analyze_email(rec, OLD) is None and finding_from_metadata(rec) is None
    ctx = classify_association(rec.subject, rec.snippet, rec.text, None, bulk)
    assert ctx.context is Association.MARKETING and not ctx.phone_linked  # never Security / SMS 2FA


def test_cdkeys_style_mail_with_generic_security_words_in_the_body_is_still_not_security():
    body = "Secure checkout. Verify your account balance and enter the code PAYDAY10 to unlock 10% off. Log in to your account."
    ctx = classify_association(CD_SUBJECT, "Get 10% off games.", body, None, True)
    assert ctx.context is Association.MARKETING


def test_bundesliga_style_emoji_headline_is_marketing_even_with_registration_words_in_the_snippet():
    for bulk in (False, True):
        rec = mail("Bundesliga <news@bundesliga.com>", BL_SUBJECT, BL_SNIPPET, "", bulk)
        assert account_signal(rec) is None and finding_from_metadata(rec) is None
        assert classify_association(rec.subject, rec.snippet, rec.text, EmailKind.REGISTRATION, bulk).context is Association.MARKETING


def test_promo_about_two_factor_is_still_marketing():
    ctx = classify_association("Secure your account with two-factor SMS codes – 20% off!", "", "Code via SMS to your phone number.", None, True)
    assert ctx.context is Association.MARKETING


def test_generic_account_words_alone_do_not_create_a_security_context():
    ctx = classify_association("Account update", "Please verify your cart and secure your code", "Enter the code at checkout.", None)
    assert ctx.context is not Association.SECURITY_2FA


# --- genuine mail still recognised -------------------------------------------------------------------------------------------
def test_genuine_verification_code_is_still_security_context():
    rec = record("Acme <no-reply@acme.com>", "Your verification code", "Your code is 482913. It expires in 10 minutes.")
    assert account_signal(rec) is EmailKind.VERIFICATION
    f = analyze_email(rec, OLD)
    assert f.kind is EmailKind.VERIFICATION and f.context == "security_2fa"


def test_genuine_sms_security_mail_is_still_phone_related():
    f = analyze_email(record("Bank <security@bank.de>", "Security alert", "Two-step verification: a code is sent by SMS to your phone number ending in 5678."), OLD)
    assert f.level is L.PARTIAL and f.context == "security_2fa"
    g = analyze_email(record("Bank <security@bank.de>", "Zwei-Faktor aktiviert", "Wir senden Ihnen einen Code per SMS an Ihre Handynummer."), OLD)
    assert g.level is L.PHONE_RELATED and g.context == "security_2fa"


def test_genuine_security_mail_with_an_unsubscribe_header_is_not_demoted():
    rec = mail("Bank <security@bank.de>", "Security alert", "A code was sent by SMS to your phone number ending in 5678.",
               "Two-step verification is on. We send a verification code by SMS to your phone number ending in 5678.", bulk=True)
    f = analyze_email(rec, OLD)
    assert f is not None and f.context == "security_2fa" and f.level is L.PARTIAL


def test_genuine_registration_with_an_unsubscribe_link_is_still_a_registration():
    rec = mail("Acme <hi@acme.com>", "Welcome to Acme", "Your account is ready.", "Thanks for signing up.", bulk=True)
    assert account_signal(rec) is EmailKind.REGISTRATION
    assert analyze_email(rec, OLD).context == "registration"


def test_newsletter_that_says_welcome_is_not_a_registration():
    rec = mail("News <hi@news.com>", "Welcome to our newsletter", "Exclusive deals every week.", "", bulk=True)
    assert account_signal(rec) is None


def test_unclear_mail_is_unknown_not_security():
    ctx = classify_association("Hello", "Just a note", "See you soon.", None)
    assert ctx.context is Association.UNKNOWN


# --- service level: a marketing email alone is not proof of an account; nothing is deleted ---------------------------------
def _stale_service_app(settings, extra_real=False):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    ctx = app.state.ctx
    client.put("/api/phone", headers=H, json={"old_number": "0176 12345678", "region": "DE"})
    messages = [msg(1, "CDKeys <news@cdkeys.com>", CD_SUBJECT, CD_SNIPPET + " " + CD_BODY)]
    if extra_real:
        messages.append(msg(2, "CDKeys <no-reply@cdkeys.com>", "Welcome to CDKeys", "Your account is ready."))
    fake = FakeGmail(messages)
    ctx.scan_client = lambda: fake
    sid = ctx.repo.create_scan("deep", "all", 10, True)
    ctx.repo.finish_scan(sid, "completed")
    conn = sqlite3.connect(ctx.repo.db_path)
    now = "2026-10-31T10:00:00+00:00"
    conn.execute("INSERT INTO services (id,domain,service_name,source,migration_status,notes,created_at,updated_at) VALUES (1,'cdkeys.com','CDKeys','scan','needs_update','keep me',?,?)", (now, now))
    conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at,context) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (messages[0]["id"], 1, sid, 4, "verification", "discovered", "account_email", CD_SUBJECT, "2026-05-01", "security_2fa"))  # the wrong v0.3.2 result
    if extra_real:
        conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at,context) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (messages[1]["id"], 1, sid, 4, "registration", "discovered", "account_email", "Welcome to CDKeys", "2026-04-01", "registration"))
    conn.commit()
    conn.close()
    return client


def test_reanalysis_corrects_the_cdkeys_finding_without_deleting_the_service_or_decisions(settings):
    client = _stale_service_app(settings)
    before = client.get("/api/accounts").json()["accounts"][0]
    assert before["context"] == "unknown" and before["needs_reanalysis"]  # version-4 findings are flagged, not silently trusted
    assert client.post("/api/reanalysis", headers=H, json={"service_id": 1}).status_code == 202
    after = client.get("/api/accounts").json()["accounts"][0]
    assert after["context"] == "marketing" and after["marketing_only"] is True and after["needs_reanalysis"] is False
    assert after["evidence"][0]["context"] == "marketing" and after["evidence"][0]["kind"] == "marketing"
    assert "promotion or newsletter" in after["evidence"][0]["explanation"]
    assert "not that you have an account" in after["explanation"]
    assert after["level"] == "discovered" and after["relevance"] == "none"
    assert (after["migration_status"], after["notes"]) == ("needs_update", "keep me")  # service and decisions preserved


def test_a_service_with_other_real_evidence_is_not_marketing_only(settings):
    client = _stale_service_app(settings, extra_real=True)
    client.post("/api/reanalysis", headers=H, json={"service_id": 1})
    acc = client.get("/api/accounts").json()["accounts"][0]
    assert acc["marketing_only"] is False  # the welcome mail still supports the account
    contexts = {e["context"] for e in acc["evidence"]}
    assert contexts == {"marketing", "registration"}


# --- migration v4 -> v5 --------------------------------------------------------------------------------------------------------------------------
def test_v4_database_migrates_to_v5_marking_only_marketing_prone_findings_stale(tmp_path):
    path = tmp_path / "n.db"
    real = dbmod.MIGRATIONS
    dbmod.MIGRATIONS = real[:4]
    try:
        init_db(path)
    finally:
        dbmod.MIGRATIONS = real
    conn = sqlite3.connect(path)
    now = "2026-10-31T10:00:00+00:00"
    conn.execute("INSERT INTO services (id,domain,service_name,source,migration_status,notes,created_at,updated_at) VALUES (1,'a.com','A','scan','updated','n',?,?)", (now, now))
    rows = [("s0000001", "security", "exact", "exact_number_match"), ("r0000001", "registration", "discovered", "account_email"),
            ("v0000001", "verification", "discovered", "account_email")]
    for mid, kind, level, rule in rows:
        conn.execute("INSERT INTO findings (message_id,service_id,version,kind,level,rule,subject,context) VALUES (?,1,4,?,?,?,'s','unknown')", (mid, kind, level, rule))
    conn.execute("INSERT INTO seen_messages VALUES ('n0000001', 4)")
    conn.commit()
    conn.close()
    original = path.read_bytes()
    init_db(path)
    assert (tmp_path / "n.db.bak-v4").read_bytes() == original
    repo = Repository(path)
    assert ANALYZER_VERSION == 6
    versions = dict(sqlite3.connect(path).execute("SELECT message_id, version FROM findings").fetchall())
    assert versions == {"s0000001": 6, "r0000001": 4, "v0000001": 4}  # nothing deleted; promo-prone kinds are flagged (v7 carries the exact one on)
    assert "n0000001" in repo.seen_ids()  # stricter rules cannot turn "not account mail" into account mail
    svc = repo.list_services()[0]
    assert (svc["migration_status"], svc["notes"]) == ("updated", "n") and svc["stale_count"] == 2
