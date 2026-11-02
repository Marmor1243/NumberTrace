import time

import pytest

from app.analysis.classifier import account_signal, analyze_email, detect_kind, finding_from_metadata
from app.analysis.domains import parse_sender, registrable_domain
from app.analysis.explain import explain
from app.analysis.matching import masked_is_consistent
from app.analysis.models import EmailKind, EmailRecord, EvidenceLevel
from app.analysis.phone import Candidate, extract_candidates
from app.phone.numbers import OldNumber
from tests.conftest import record

OLD = OldNumber("+4917612345678")  # ends in 78 — deliberately NOT 80
L = EvidenceLevel


def lvl(sender, subject, body, old=OLD):
    f = analyze_email(record(sender, subject, body), old)
    return f.level if f else None


# --- domains -------------------------------------------------------------------------
def test_registrable_domain_strips_subdomains_and_handles_multipart_suffix():
    assert registrable_domain("accounts.mail.paypal.com") == "paypal.com"
    assert registrable_domain("news.shop.co.uk") == "shop.co.uk"
    assert registrable_domain("localhost") is None


def test_parse_sender_flags_personal_mailboxes_and_rejects_garbage():
    assert parse_sender('"PayPal" <service@mail.paypal.com>').service_name == "PayPal"
    assert parse_sender("Friend <friend@gmail.com>").is_personal
    assert parse_sender("not an address") is None and parse_sender("a@b@c.com") is None


# --- REGRESSION: the DFB false positive -------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        "Wir haben eine SMS an Deine Handynummer mit der Endung 80 gesendet.",
        "We sent a code by SMS to your mobile number ending in 80.",
        "SMS sent to your phone number +49 ******** 80",
        "SMS an Ihre Handynummer ••••••80 gesendet",
    ],
)
def test_dfb_masked_number_ending_in_80_is_not_a_match_for_an_old_number_ending_in_78(body):
    f = analyze_email(record("DFB <noreply@dfb.de>", "Dein Bestätigungscode", body), OLD)
    assert f is not None and f.domain == "dfb.de"  # the service stays discovered
    assert f.level is L.CONFLICTING  # never EXACT/PARTIAL
    assert f.level not in (L.EXACT, L.PARTIAL)
    assert f.hint == "ends in 80"


def test_dfb_with_a_different_full_number_is_conflicting_not_exact():
    f = analyze_email(record("DFB <noreply@dfb.de>", "Dein Bestätigungscode",
                             "Wir haben eine SMS an Deine Handynummer +49 151 23456780 gesendet."), OLD)
    assert f.level is L.CONFLICTING


def test_dfb_without_a_configured_number_is_never_explicit_or_matched():
    f = analyze_email(record("DFB <noreply@dfb.de>", "Dein Bestätigungscode", "SMS an Deine Handynummer mit der Endung 80"), None)
    assert f.level is L.PHONE_RELATED and f.rule == "number_shown_not_compared"


# --- exact / partial ---------------------------------------------------------------------
@pytest.mark.parametrize("shown", ["+49 176 12345678", "0176 12345678", "+4917612345678", "0049 176 12345678", "0176-1234-5678"])
def test_exact_match_in_every_equivalent_format(shown):
    assert lvl("Acme <security@acme.com>", "Security alert", f"Your phone number {shown} was used to sign in.") is L.EXACT


@pytest.mark.parametrize(
    "shown",
    ["ending in 5678", "+49 ******5678", "***5678", "+49 176 ****5678", "0176 ••••5678", "endet auf 5678", "mit der Endung 78"],
)
def test_partial_match_when_visible_digits_agree(shown):
    assert lvl("Acme <security@acme.com>", "Your verification code", f"We sent an SMS to your phone number {shown}.") is L.PARTIAL


@pytest.mark.parametrize("shown", ["ending in 5679", "+49 ******9999", "+49 151 ****5678", "+44 7911 ****5678", "ending in 1234"])
def test_partial_never_when_visible_digits_contradict(shown):
    assert lvl("Acme <security@acme.com>", "Your verification code", f"We sent an SMS to your phone number {shown}.") is L.CONFLICTING


def test_masked_consistency_checks_prefix_suffix_and_alignment():
    c = lambda **k: Candidate("masked", None, k.get("prefix", ""), k["suffix"], k.get("pattern", ""), True, True)
    assert masked_is_consistent(c(prefix="49176", suffix="78", pattern="49176xxxxxx78"), OLD)  # 13 chars: aligns with +49 form
    assert not masked_is_consistent(c(prefix="49176", suffix="79", pattern="49176xxxxxx79"), OLD)
    assert masked_is_consistent(c(prefix="176", suffix="78", pattern="176xxxxxx78"), OLD)  # 11 chars: aligns with bare form
    assert masked_is_consistent(c(suffix="78"), OLD) and not masked_is_consistent(c(suffix="79"), OLD)
    assert not masked_is_consistent(c(prefix="0151", suffix="78"), OLD)
    assert masked_is_consistent(c(prefix="0176", suffix="5678", pattern="0176xxx5678"), OLD)  # national form, 11 chars


def test_masked_with_wrong_middle_digit_is_not_consistent():
    pat = "49" + "9" + "xxxx" + "5678"  # 13 chars: aligns with the international form; 3rd digit contradicts
    assert not masked_is_consistent(Candidate("masked", None, "499", "5678", pat, True, True), OLD)


# --- things that must not be treated as the user's phone number ----------------------------------
def test_footer_and_hotline_numbers_are_ignored():
    assert lvl("Shop <hello@shop.de>", "Welcome to Shop", "Hi!\n\nHotline: +49 40 1234567 (Mon-Fri)") is L.DISCOVERED


def test_the_users_own_number_in_a_footer_is_still_ignored():
    body = "Thanks for joining. " + "text " * 40 + "\nImpressum\nTelefon +49 176 12345678"
    assert lvl("Shop <hello@shop.de>", "Welcome to Shop", body) is L.DISCOVERED


def test_support_number_in_security_mail_is_not_a_conflict():
    body = "Security alert for your account. Questions? Call our support hotline on +49 89 99887766."
    assert lvl("Acme <security@acme.com>", "Security alert", body) is L.DISCOVERED


@pytest.mark.parametrize(
    "body",
    [
        "Your verification code is 482913. Enter it within 10 minutes.",
        "Your SMS code 12345678 expires soon.",
        "Order number 4917612345678 was shipped.",
        "Sent on 2024-05-01 and 01.05.2024 at 12:30.",
        "Your card ending in 5678 was charged.",
        "Invoice 0176 12345678",
    ],
)
def test_codes_dates_orders_and_cards_are_not_phone_numbers(body):
    f = analyze_email(record("Acme <no-reply@acme.com>", "Your verification code", body), OLD)
    assert f is None or f.level in (L.DISCOVERED, L.PHONE_RELATED)
    assert f is None or f.level is not L.EXACT


def test_bare_suffix_without_phone_context_is_ignored():
    f = analyze_email(record("Acme <no-reply@acme.com>", "Your verification code", "Reference ending in 5678. Thanks."), OLD)
    assert f.level is L.DISCOVERED


# --- levels C / D / historical --------------------------------------------------------------------
def test_phone_related_when_security_phrase_mentions_sms_without_a_number():
    f = analyze_email(record("Acme <security@acme.com>", "Security alert", "We use two-factor authentication: a code is sent by SMS to your phone."), OLD)
    assert f.level is L.PHONE_RELATED and f.hint is None and f.context == "security_2fa"


def test_a_stray_sms_mention_is_no_longer_phone_evidence():
    # v0.3 treated any phone word in an account email as evidence; a promotional "SMS notifications" line is not.
    f = analyze_email(record("Shop <hello@shop.de>", "Welcome to Shop", "Add SMS notifications in your settings."), OLD)
    assert f.level is L.DISCOVERED


def test_phone_change_statement_is_phone_related_not_a_match():
    f = analyze_email(record("Acme <security@acme.com>", "Security alert", "Your phone number was added to your account."), OLD)
    assert f.level is L.PHONE_RELATED and f.rule == "phone_change_statement"


def test_discovered_for_plain_registration_email():
    assert lvl("Forum <hi@forum.org>", "Welcome to Forum", "Glad you joined.") is L.DISCOVERED


def test_german_registration_and_recovery_subjects_are_recognised():
    assert detect_kind("Bitte bestätige deine Registrierung") is EmailKind.REGISTRATION
    assert detect_kind("Konto wiederherstellen") is EmailKind.SECURITY
    assert detect_kind("Passwort zurücksetzen") is EmailKind.SECURITY
    assert detect_kind("Account recovery for you") is EmailKind.SECURITY


def test_newsletters_and_marketing_are_not_accounts():
    assert analyze_email(record("Shop <deals@shop.de>", "Summer sale! 50% off", "Great prices."), OLD) is None
    news = EmailRecord("m", "Shop <hi@shop.de>", "Your account of savings", None, "deals", list_unsubscribe=True)
    assert account_signal(news) is None
    activity = EmailRecord("m", "Bank <hi@bank.de>", "Ihr Konto: neue Mitteilung", None, "", list_unsubscribe=False)
    assert account_signal(activity) is EmailKind.ACCOUNT_ACTIVITY


def test_personal_mail_and_garbage_senders_are_ignored():
    assert analyze_email(record("Mum <mum@gmail.com>", "Welcome home", "x"), OLD) is None
    assert analyze_email(record("garbage", "Welcome to X", ""), OLD) is None


def test_metadata_only_finding_is_level_d_and_says_so():
    f = finding_from_metadata(EmailRecord("m", "Acme <a@acme.com>", "Welcome to Acme", None, "hi"))
    assert f.level is L.DISCOVERED and f.rule == "account_email_metadata"
    assert "content was not opened" in explain(f.level, f.rule, f.kind, f.sent_at)


def test_explanations_are_historical_and_hedged():
    t = explain("exact", "exact_number_match", "security", "2024-03-01T00:00:00")
    assert "2024" in t and "not a check of the account's current settings" in t
    assert "does not prove" in explain("conflicting", "different_number_shown", "security", "2023-01-01", "ends in 80")
    assert "%" not in t


# --- robustness ---------------------------------------------------------------------------------
def test_subject_is_sanitised_and_truncated():
    f = analyze_email(record("A <a@acme.com>", "Welcome to Acme\x00\n" + "x" * 500, ""), OLD)
    assert "\x00" not in f.subject and "\n" not in f.subject and len(f.subject) <= 140


@pytest.mark.parametrize(
    "nasty",
    [
        "phone " + "*" * 50_000 + " " + "1 " * 20_000,
        "sms " + "x" * 30_000,
        "mobile " + "+49 " * 10_000,
        "handy " + "(1)" * 20_000,
        "phone " + "1" * 100_000,
        "ending in " + "9" * 50_000,
    ],
    ids=["stars", "x-run", "plus49", "parens", "digits", "ending-in"],
)
def test_hostile_input_is_handled_quickly(nasty):
    start = time.perf_counter()
    analyze_email(record("A <a@acme.com>", "Welcome to Acme", nasty), OLD)
    assert time.perf_counter() - start < 1.5


def test_candidate_count_is_capped():
    text = "your phone " + " ".join(f"+49 176 {i:08d}" for i in range(500))
    assert len(extract_candidates(text, True)) <= 20
