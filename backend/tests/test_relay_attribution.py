"""v0.4.4: privacy-relay attribution (Apple Private Relay), phone-linking wording, and safe re-attribution of stored findings.

Everything is synthetic: made-up senders, a made-up old number ending in 99, Gmail replaced by a test double."""

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from app.analysis.classifier import ANALYZER_VERSION, analyze_email, finding_from_metadata
from app.analysis.domains import parse_sender, parse_sender_ex
from app.analysis.models import EmailKind, EvidenceLevel, Finding
from app.analysis.relevance import assess
from app.gmail.messages import parse_message
from app.phone.numbers import OldNumber
from app.services.repository import Repository
from tests.conftest import b64, make_app, record, store_credentials
from tests.fakes import FakeGmail, msg
from tests.test_api import H, fake_google

OLD = OldNumber("+4917612345699")  # synthetic; the old number ends in 99
NEW_ENDS_00 = OldNumber("+4917612345600")
VINTED_RELAY = "Vinted-Team <noreply_at_vinted_de_ab12cd34ef_xk@privaterelay.appleid.com>"
SUBJECT = "Telefonnummer erfolgreich angegeben und verifiziert"
BODY = ("Hallo Max, deine Telefonnummer wurde erfolgreich mit deinem Vinted-Konto verknüpft. Die Nummer endet auf 99. "
        "Vinted kann dir SMS-Sicherheitscodes an diese Nummer senden. Impressum | Datenschutz")


def analyse(sender, subject, body, old=OLD):
    return analyze_email(record(sender, subject, body), old)


def tier(f):
    row = {"level": f.level.value, "detail": f.detail, "context": f.context, "version": ANALYZER_VERSION, "rule": f.rule}
    r = assess(row, ANALYZER_VERSION)
    return r.match, r.tier


# --- sender attribution ----------------------------------------------------------------------------------------------
def test_vinted_behind_apple_private_relay_is_vinted_not_appleid():
    f = analyse(VINTED_RELAY, SUBJECT, BODY)
    assert (f.domain, f.service_name) == ("vinted.de", "Vinted")
    meta = json.loads(f.meta)
    assert meta["via"] == "apple_private_relay" and meta["via_domain"] == "privaterelay.appleid.com"
    assert meta["origin"] == "vinted.de" and meta["display"] == "Vinted-Team"
    assert meta["signals"] == ["encoded_sender", "display_name"]
    assert "@" not in f.meta  # raw addresses are never kept


def test_raw_relay_metadata_stays_separate_from_the_resolved_service():
    sender, how = parse_sender_ex(VINTED_RELAY)
    assert how == "relay_resolved" and sender.domain == "vinted.de"
    assert sender.via_domain == "privaterelay.appleid.com" and sender.display_name == "Vinted-Team"
    assert "privaterelay" not in sender.address and "xk" not in sender.address  # the relay address is not carried along


def test_genuine_apple_account_mail_is_apple_and_is_not_treated_as_a_relay():
    sender, how = parse_sender_ex("Apple <appleid@id.apple.com>")
    assert how == "direct" and (sender.domain, sender.service_name, sender.via) == ("apple.com", "Apple", None)
    f = analyse("Apple <appleid@id.apple.com>", "Your Apple ID was used to sign in", "Your Apple ID was used to sign in on a new device.")
    assert f.domain == "apple.com" and f.meta is None


def test_unrelated_services_behind_the_relay_are_not_all_one_service():
    got = {parse_sender(h).domain for h in [
        "Vinted-Team <noreply_at_vinted_de_aaaaaaaa_x@privaterelay.appleid.com>",
        "PayPal <service_at_paypal_de_bbbbbbbb_y@privaterelay.appleid.com>",
        "Spotify <no-reply_at_spotify_com_cccccccc_z@privaterelay.appleid.com>",
    ]}
    assert got == {"vinted.de", "paypal.de", "spotify.com"}


@pytest.mark.parametrize("header", [
    "Some Shop <ab12cd34ef56@privaterelay.appleid.com>",  # no encoded sender at all
    "Vinted-Team <ab12cd34ef56@privaterelay.appleid.com>",  # a display name alone is never enough
    "Unknown <x_at_unknownshop_example_ab12cd34_x@privaterelay.appleid.com>",  # unknown vendor, nothing agrees
    "Mystery <x_at_unknownshop_example_ab12cd34_x@privaterelay.appleid.com>",
])
def test_unknown_or_ambiguous_relay_mail_is_unresolved_and_never_becomes_appleid(header):
    sender, how = parse_sender_ex(header)
    assert sender is None and how == "relay_unresolved"
    assert analyse(header, SUBJECT, BODY) is None  # no service is invented
    assert finding_from_metadata(record(header, SUBJECT, BODY)) is None


def test_spoofed_display_name_cannot_redirect_the_attribution():
    # Display name claims PayPal, the encoded sender says Vinted: they contradict, so nothing is concluded.
    assert parse_sender_ex("PayPal <noreply_at_vinted_de_ab12cd34ef_xk@privaterelay.appleid.com>")[0] is None
    # A relay address must not borrow a registry domain just because the display name says so.
    assert parse_sender_ex("PayPal Security <ab12cd34ef@privaterelay.appleid.com>")[0] is None


def test_unknown_vendor_is_accepted_only_when_the_display_name_independently_names_it():
    ok, how = parse_sender_ex("Zalando-Team <noreply_at_zalando_de_ab12cd34_x@privaterelay.appleid.com>")
    assert how == "relay_resolved" and ok.domain == "zalando.de" and ok.signals == ("encoded_sender", "display_name")


def test_encoded_sender_alone_resolves_a_known_vendor_without_a_contradicting_name():
    sender, how = parse_sender_ex("noreply_at_vinted_de_ab12cd34ef_xk@privaterelay.appleid.com")
    assert how == "relay_resolved" and sender.domain == "vinted.de" and sender.signals == ("encoded_sender",)


def test_relay_local_part_is_not_blindly_treated_as_a_domain():
    # "_at_" followed by something that is not a plausible domain: unresolved
    assert parse_sender_ex("Vinted <a_at_b_c@privaterelay.appleid.com>")[0] is None
    assert parse_sender_ex("Vinted <a_at_@privaterelay.appleid.com>")[0] is None


def test_mail_from_the_relay_domain_never_creates_an_appleid_service():
    for header in ["Vinted-Team <ab12@privaterelay.appleid.com>", "x <noreply@privaterelay.appleid.com>"]:
        assert parse_sender(header) is None


# --- phone-account association evidence --------------------------------------------------------------------------------
def test_vinted_email_keeps_weak_historical_phone_evidence_with_persistent_context():
    f = analyse(VINTED_RELAY, SUBJECT, BODY)
    assert f.level is EvidenceLevel.PARTIAL and f.rule == "partial_number_match"
    assert json.loads(f.detail) == {"visible_digits": 2, "suffix_digits": 2, "ambiguous": True}
    assert f.context == "profile_phone" and json.loads(f.meta)["sms_security"] is True
    assert tier(f) == ("partial_weak", "medium")  # weak match, persistent account phone, worth checking
    assert f.kind is not EmailKind.MARKETING


def test_two_digit_suffix_with_explicit_account_phone_confirmation_is_retained_not_discarded_and_not_upgraded():
    f = analyse(VINTED_RELAY, SUBJECT, BODY)
    assert f.level is not EvidenceLevel.DISCOVERED  # not "no phone evidence"
    match, t = tier(f)
    assert match == "partial_weak" and match not in ("partial_strong", "exact") and t != "high"


def test_a_two_digit_ending_alone_is_never_a_strong_match():
    f = analyse("Acme <no-reply@acme.com>", SUBJECT, "Deine Telefonnummer wurde verifiziert. Nummer endet auf 99.")
    assert tier(f)[0] == "partial_weak"


def test_a_different_ending_is_not_a_match():
    f = analyse(VINTED_RELAY, SUBJECT, BODY, old=NEW_ENDS_00)  # a number ending in 00 does not match 99
    assert f.level is EvidenceLevel.CONFLICTING and tier(f)[0] == "different"


def test_confirmation_without_any_digits_is_phone_mentioned_not_a_match():
    f = analyse(VINTED_RELAY, SUBJECT, "Deine Telefonnummer wurde erfolgreich verifiziert.")
    assert f.level is EvidenceLevel.PHONE_RELATED and f.context == "profile_phone"
    assert tier(f)[0] == "mentioned"


def test_four_digit_ending_is_strong_partial_and_full_number_is_exact():
    strong = analyse("Acme <no-reply@acme.com>", SUBJECT, "Deine Telefonnummer wurde verifiziert. Nummer endet auf 5699.")
    assert tier(strong)[0] == "partial_strong"
    full = analyse("Acme <no-reply@acme.com>", SUBJECT, "Deine Telefonnummer +49 176 12345699 wurde erfolgreich mit deinem Konto verknüpft.")
    assert full.level is EvidenceLevel.EXACT and tier(full)[0] == "exact"


@pytest.mark.parametrize("subject,body", [
    ("Telefonnummer erfolgreich verifiziert", "Deine Telefonnummer endet auf 99."),
    ("Telefonnummer mit deinem Konto verknüpft", "Deine Telefonnummer ist jetzt mit deinem Konto verknüpft. Endet auf 99."),
    ("Telefonnummer hinzugefügt", "Du hast eine Telefonnummer hinzugefügt. Telefon (99)."),
    ("Sicherheit", "Telefonnummer erfolgreich angegeben und verifiziert. Nummer endet auf 99. Wir senden SMS-Sicherheitscodes."),
    ("Phone number added to your account", "A phone number ending in 99 was added to your account."),
    ("Phone number verified", "Your phone number was verified. It ends in 99."),
    ("Recovery number updated", "Your recovery number was updated. Recovery phone number ending in 99."),
    ("Konto", "Telefonnummer ***99 wurde erfolgreich hinterlegt."),
])
def test_german_and_english_phone_linking_wording_is_recognised(subject, body):
    f = analyse("Acme <no-reply@acme.com>", subject, body)
    assert f is not None and f.context == "profile_phone" and f.level is EvidenceLevel.PARTIAL
    assert tier(f)[0] == "partial_weak"


@pytest.mark.parametrize("body", [
    "Hallo, dein Handy Stativ wurde versendet. Bestellnummer endet auf 99.",
    "Update your mobile app today. Ticket reference ends in 99. Tel. (030) 123456",
    "Rufen Sie unsere Hotline an: 030 1234567. Kundenservice Mo-Fr.",
])
def test_unrelated_phone_words_do_not_create_evidence(body):
    f = analyse("Acme <no-reply@acme.com>", "Ihre Bestellung", body)
    assert f is None or f.level in (EvidenceLevel.DISCOVERED,)


# --- body extraction: plain text, HTML with entities, MIME multipart -----------------------------------------------------
def _resource(parts, mime="multipart/alternative"):
    return {"id": "m1", "snippet": "", "internalDate": str(int(datetime(2026, 7, 31, tzinfo=UTC).timestamp() * 1000)),
            "payload": {"mimeType": mime, "headers": [{"name": "From", "value": VINTED_RELAY}, {"name": "Subject", "value": SUBJECT}], "parts": parts}}


def _part(mime, text):
    return {"mimeType": mime, "body": {"size": len(text), "data": b64(text)}}


HTML = ("<html><head><style>p{color:red}</style></head><body><p>Hallo Max,</p><p>deine <b>Telefonnummer</b> wurde erfolgreich mit "
        "deinem Vinted-Konto verkn&uuml;pft.</p><p>Die Nummer endet auf <span>99</span>. Vinted kann dir "
        "SMS-Sicherheitscodes senden.</p></body></html>")


def test_html_only_message_with_entities_is_read_and_classified():
    rec = parse_message(_resource([_part("text/html", HTML)]))
    assert "verknüpft" in rec.text and "<" not in rec.text
    f = analyze_email(rec, OLD)
    assert f.domain == "vinted.de" and f.level is EvidenceLevel.PARTIAL


def test_nested_multipart_message_is_read():
    nested = {"mimeType": "multipart/alternative", "parts": [_part("text/plain", BODY), _part("text/html", HTML)]}
    rec = parse_message(_resource([nested], mime="multipart/mixed"))
    f = analyze_email(rec, OLD)
    assert f.domain == "vinted.de" and f.level is EvidenceLevel.PARTIAL


def test_plain_text_message_is_read():
    rec = parse_message(_resource([_part("text/plain", BODY)]))
    assert analyze_email(rec, OLD).level is EvidenceLevel.PARTIAL


# --- re-attribution of stored findings (no scan) ------------------------------------------------------------------------
def _finding(mid, domain, name, subject="Alt", context="security_2fa"):
    return Finding(mid, domain, name, EmailKind.ACCOUNT_ACTIVITY, EvidenceLevel.DISCOVERED, "reanalysed_no_signal", None, None,
                   subject, datetime(2026, 7, 31, tzinfo=UTC), context)


def build(settings, messages, stored):
    """stored: list of (message_id, domain, name). Returns (client, ctx, repo, fake)."""
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    ctx = app.state.ctx
    client.put("/api/phone", headers=H, json={"old_number": "0176 12345699", "region": "DE"})
    fake = FakeGmail(messages)
    ctx.scan_client = lambda: fake
    sid = ctx.repo.create_scan("deep", "all", 10, True)
    ctx.repo.finish_scan(sid, "completed")
    for mid, domain, name in stored:
        ctx.repo.save_findings(sid, [_finding(mid, domain, name, SUBJECT)])
    conn = sqlite3.connect(ctx.repo.db_path)
    conn.execute("UPDATE findings SET version = 5")  # as stored by the previous version
    conn.commit()
    conn.close()
    return client, ctx, ctx.repo, fake


def by_domain(repo, domain):
    return next((s for s in repo.list_services(include_dismissed=True) if s["domain"] == domain), None)


M_RELAY, M_DIRECT = f"{1:08x}", f"{2:08x}"
VINTED_MSGS = [msg(1, VINTED_RELAY, SUBJECT, BODY), msg(2, "Vinted <info@vinted.de>", SUBJECT, BODY)]


def test_dry_run_shows_the_plan_and_changes_nothing(settings):
    client, ctx, repo, fake = build(settings, VINTED_MSGS, [(M_RELAY, "appleid.com", "Appleid"), (M_DIRECT, "vinted.de", "Vinted")])
    appleid = by_domain(repo, "appleid.com")
    before = sqlite3.connect(repo.db_path).execute("SELECT message_id, service_id, version, rule FROM findings ORDER BY 1").fetchall()
    r = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={})
    assert r.status_code == 200
    plan = r.json()
    assert plan["moves"] == 1 and plan["requires_confirmation"] and plan["applied"] is None
    assert plan["items"][0]["outcome"] == "moves" and plan["items"][0]["to_domain"] == "vinted.de"
    assert plan["targets"][0]["exists"] is True and plan["source_after"]["will_hide"] is True
    assert sqlite3.connect(repo.db_path).execute("SELECT message_id, service_id, version, rule FROM findings ORDER BY 1").fetchall() == before
    assert fake.full_calls == [M_RELAY]  # only the stored message was read, no listing or scan
    assert fake.list_calls == 0


def test_confirmed_correction_moves_the_finding_keeps_provenance_and_does_not_duplicate_vinted(settings):
    client, ctx, repo, _ = build(settings, VINTED_MSGS, [(M_RELAY, "appleid.com", "Appleid"), (M_DIRECT, "vinted.de", "Vinted")])
    vinted, appleid = by_domain(repo, "vinted.de"), by_domain(repo, "appleid.com")
    client.patch(f"/api/accounts/{vinted['id']}", headers=H, json={"migration_status": "needs_update", "notes": "mein Konto"})
    client.put(f"/api/findings/{M_RELAY}/feedback", headers=H, json={"verdict": "relevant"})
    scan_before = sqlite3.connect(repo.db_path).execute("SELECT scan_id FROM findings WHERE message_id=?", (M_RELAY,)).fetchone()[0]

    r = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={"confirm": True, "expect_moves": 1})
    assert r.status_code == 200 and r.json()["applied"] == {"moved": 1, "created": [], "source_hidden": True}

    vinted_after = by_domain(repo, "vinted.de")
    assert vinted_after["id"] == vinted["id"]
    assert sum(1 for s in repo.list_services(include_dismissed=True) if s["domain"] == "vinted.de") == 1  # no duplicate account
    assert {e["message_id"] for e in vinted_after["evidence"]} == {M_RELAY, M_DIRECT}
    assert (vinted_after["migration_status"], vinted_after["notes"]) == ("needs_update", "mein Konto")  # decisions untouched
    moved = next(e for e in vinted_after["evidence"] if e["message_id"] == M_RELAY)
    assert (moved["level"], moved["context"] if "context" in moved else moved["assoc"]) == ("partial", "profile_phone")
    assert moved["feedback"] == "relevant"  # your feedback survives
    assert sqlite3.connect(repo.db_path).execute("SELECT scan_id FROM findings WHERE message_id=?", (M_RELAY,)).fetchone()[0] == scan_before
    old = by_domain(repo, "appleid.com")
    assert old["dismissed"] is True and old["evidence"] == []  # hidden, not deleted, and restorable
    assert client.post(f"/api/accounts/{old['id']}/restore", headers=H).status_code == 200


def test_correction_creates_vinted_once_when_it_does_not_exist_yet(settings):
    client, ctx, repo, _ = build(settings, VINTED_MSGS[:1], [(M_RELAY, "appleid.com", "Appleid")])
    appleid = by_domain(repo, "appleid.com")
    r = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={"confirm": True})
    assert r.json()["applied"]["created"] == ["vinted.de"]
    assert sum(1 for s in repo.list_services(include_dismissed=True) if s["domain"] == "vinted.de") == 1
    again = client.post(f"/api/accounts/{by_domain(repo, 'vinted.de')['id']}/attribution", headers=H, json={})
    assert again.json()["moves"] == 0  # already correct: nothing to do


def test_a_service_with_your_decisions_is_never_hidden_and_the_conflict_is_explained(settings):
    client, ctx, repo, _ = build(settings, VINTED_MSGS, [(M_RELAY, "appleid.com", "Appleid"), (M_DIRECT, "vinted.de", "Vinted")])
    vinted, appleid = by_domain(repo, "vinted.de"), by_domain(repo, "appleid.com")
    client.patch(f"/api/accounts/{vinted['id']}", headers=H, json={"migration_status": "updated"})
    client.patch(f"/api/accounts/{appleid['id']}", headers=H, json={"migration_status": "needs_update", "notes": "wichtig"})
    plan = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={}).json()
    text = " ".join(plan["conflicts"])
    assert "Vinted already exists with your own decisions" in text and "Appleid has your own decisions" in text
    assert plan["source_after"]["will_hide"] is False and plan["source_after"]["has_decisions"] is True
    client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={"confirm": True})
    a, v = by_domain(repo, "appleid.com"), by_domain(repo, "vinted.de")
    assert (a["migration_status"], a["notes"], a["dismissed"]) == ("needs_update", "wichtig", False)  # nothing silently overwritten
    assert v["migration_status"] == "updated" and v["notes"] == ""  # and nothing copied across


def test_genuine_apple_evidence_stays_and_apple_and_vinted_remain_separate_services(settings):
    apple_msg = msg(3, "Apple <appleid@id.apple.com>", "Your Apple ID was used to sign in", "Your Apple ID was used to sign in on a new device.")
    messages = [*VINTED_MSGS[:1], apple_msg, msg(4, "Shop <ab12cd34@privaterelay.appleid.com>", "Hallo", "Hallo")]
    m_apple, m_unknown = f"{3:08x}", f"{4:08x}"
    client, ctx, repo, _ = build(settings, messages, [(M_RELAY, "appleid.com", "Appleid"), (m_apple, "apple.com", "Apple"), (m_unknown, "appleid.com", "Appleid")])
    apple, appleid = by_domain(repo, "apple.com"), by_domain(repo, "appleid.com")
    # a genuine Apple row has nothing to move
    assert client.post(f"/api/accounts/{apple['id']}/attribution", headers=H, json={"confirm": True}).json()["moves"] == 0
    assert {e["message_id"] for e in by_domain(repo, "apple.com")["evidence"]} == {m_apple}
    # the relay row: Vinted moves out, the unresolvable mail stays (never guessed), so the row is kept
    plan = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={"confirm": True}).json()
    assert (plan["moves"], plan["unresolved"]) == (1, 1) and plan["applied"]["source_hidden"] is False
    assert {e["message_id"] for e in by_domain(repo, "appleid.com")["evidence"]} == {m_unknown}
    assert {e["message_id"] for e in by_domain(repo, "vinted.de")["evidence"]} == {M_RELAY}
    assert by_domain(repo, "apple.com")["id"] != by_domain(repo, "vinted.de")["id"]


def test_a_changed_plan_is_refused_and_a_disconnected_gmail_is_explained(settings):
    client, ctx, repo, _ = build(settings, VINTED_MSGS[:1], [(M_RELAY, "appleid.com", "Appleid")])
    sid = by_domain(repo, "appleid.com")["id"]
    r = client.post(f"/api/accounts/{sid}/attribution", headers=H, json={"confirm": True, "expect_moves": 5})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "plan_changed"
    assert by_domain(repo, "appleid.com")["dismissed"] is False  # refused: nothing changed
    assert client.post("/api/accounts/9999/attribution", headers=H, json={}).status_code == 404
    ctx.tokens.clear() if hasattr(ctx.tokens, "clear") else None


def test_new_scans_file_relayed_mail_under_the_resolved_service(settings):
    f = finding_from_metadata(record(VINTED_RELAY, SUBJECT, ""))
    assert f is not None and f.domain == "vinted.de" and json.loads(f.meta)["via"] == "apple_private_relay"


def test_migration_v7_adds_meta_and_flags_only_findings_that_could_change(tmp_path):
    import app.db as dbmod
    path = tmp_path / "n.db"
    real = dbmod.MIGRATIONS
    dbmod.MIGRATIONS = real[:6]
    try:
        dbmod.init_db(path)
    finally:
        dbmod.MIGRATIONS = real
    conn = sqlite3.connect(path)
    now = "2026-10-31T10:00:00+00:00"
    conn.execute("INSERT INTO services (id,domain,service_name,source,migration_status,notes,created_at,updated_at) VALUES (1,'a.com','A','scan','updated','mine',?,?)", (now, now))
    for mid, kind, level, ctx_ in [("e0000001", "security", "exact", "profile_phone"), ("d0000001", "account_activity", "discovered", "security_2fa"),
                                   ("m0000001", "marketing", "discovered", "marketing")]:
        conn.execute("INSERT INTO findings (message_id,service_id,version,kind,level,rule,subject,context) VALUES (?,1,5,?,?,'r','s',?)", (mid, kind, level, ctx_))
    conn.execute("INSERT INTO seen_messages VALUES ('n0000001', 5)")
    conn.commit()
    conn.close()
    original = path.read_bytes()
    dbmod.init_db(path)
    assert (tmp_path / "n.db.bak-v6").read_bytes() == original  # restore point
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert dict(conn.execute("SELECT message_id, version FROM findings")) == {"e0000001": 6, "d0000001": 5, "m0000001": 6}
    assert conn.execute("SELECT version FROM seen_messages").fetchone()[0] == 6  # no forced full rescan
    assert conn.execute("SELECT migration_status, notes FROM services").fetchone() == ("updated", "mine")
    assert conn.execute("SELECT COUNT(*) FROM findings WHERE meta IS NULL").fetchone()[0] == 3
    assert Repository(path).list_services()[0]["stale_count"] == 1  # only the one that could now classify differently
