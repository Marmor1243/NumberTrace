"""Rule-based classification of account-related emails against the user's old phone number.

Principle: an email proves an account exists (maybe), not that the old number is linked to it today.
Levels are raised only when the email's own content supports it, and every finding is historical.
"""

import json
import re

from app.analysis.domains import Sender, parse_sender
from app.analysis.association import PERSISTENT, Association, classify_association, has_account_security_phrase
from app.analysis.marketing import is_marketing
from app.analysis.matching import evaluate_phone_evidence
from app.analysis.models import EmailKind, EmailRecord, EvidenceLevel, Finding
from app.phone.numbers import OldNumber

ANALYZER_VERSION = 6  # bump when rules change: invalidates cached per-message results

_F = re.I

# Order matters: first match wins (security > verification > registration).
_KIND_PATTERNS: list[tuple[EmailKind, re.Pattern]] = [
    (
        EmailKind.SECURITY,
        re.compile(
            r"security alert|new (?:sign-?in|log-?in|device)|suspicious|password (?:reset|changed)|"
            r"reset your password|two-?step|2-?step|two-?factor|\b2fa\b|multi-?factor|account recovery|"
            r"recover your account|sicherheitswarnung|neue anmeldung|passwort (?:zurücksetzen|geändert)|"
            r"zwei-?faktor|konto wiederherstellen|kontowiederherstellung",
            _F,
        ),
    ),
    (
        EmailKind.VERIFICATION,
        re.compile(
            r"verification code|security code|one-?time (?:code|password|passcode)|"
            r"your (?:verification |security |login |sign-?in |confirmation |one-?time )?code is\s*:?\s*\d{4,8}\b|"
            r"login code|verify your (?:e-?mail|email address|account|identity|phone|number|login|sign-?in|device)|"
            r"bestätigungscode|verifizierungscode|einmalcode|sicherheitscode",
            _F,
        ),
    ),
    (
        EmailKind.REGISTRATION,
        re.compile(
            r"welcome to|thanks? for (?:signing up|registering|joining)|confirm your (?:e-?mail|account|registration)|"
            r"activate your account|account (?:has been )?created|your new account|"
            r"willkommen|bestätige[n]? (?:deine|ihre) (?:e-?mail|registrierung)|konto (?:wurde )?erstellt|registrierung",
            _F,
        ),
    ),
]

# Subjects that point at an ongoing account relationship. Orders/receipts are deliberately NOT here:
# they can come from guest checkouts and say little about a registered account.
_ACTIVITY = re.compile(
    r"your (?:\w+ )?account|ihr (?:\w+ )?konto|dein (?:\w+ )?konto|account (?:update|activity|settings|statement)|"
    r"kontoauszug|your subscription|ihr abonnement|membership|mitgliedschaft",
    _F,
)

_MAX_SUBJECT = 140
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def detect_kind(*fields: str) -> EmailKind | None:
    for text in fields:
        for kind, pattern in _KIND_PATTERNS:
            if pattern.search(text):
                return kind
    return None


def account_signal(rec: EmailRecord) -> EmailKind | None:
    """Cheap, metadata-only judgement: does this look like an account email (not a newsletter/ad)?"""
    kind = detect_kind(rec.subject, rec.snippet)
    if is_marketing(rec.subject, rec.snippet, rec.text, rec.list_unsubscribe or rec.bulk):
        # Promotional mail proves a mailing list, not an account. Only an explicit phone-security phrase survives.
        return EmailKind.SECURITY if (kind and has_account_security_phrase(rec.subject, rec.snippet)
                                      and not is_marketing(rec.subject, "", "", False)) else None
    if kind:
        return kind
    if not rec.list_unsubscribe and not rec.bulk and (
        _ACTIVITY.search(rec.subject) or has_account_security_phrase(rec.subject, rec.snippet)
    ):
        # Worth opening in full: an account-activity subject, or a phone-security *phrase* (never a bare word such as
        # "Handy" in a product title, which is what made v0.3 treat an Amazon delivery as phone-related).
        return EmailKind.ACCOUNT_ACTIVITY
    return None


def _clean_subject(subject: str) -> str:
    return _CONTROL_RE.sub(" ", subject).strip()[:_MAX_SUBJECT]


def build_meta(sender: Sender, sms_security: bool = False) -> str | None:
    """Attribution and SMS-security facts for the evidence details. No addresses, no phone numbers, no message text."""
    info: dict = {}
    if sender.via:
        info.update(via=sender.via, via_domain=sender.via_domain, display=sender.display_name or None,
                    origin=sender.domain, signals=list(sender.signals))
    if sms_security:
        info["sms_security"] = True
    return json.dumps(info, ensure_ascii=False) if info else None


def finding_from_metadata(rec: EmailRecord) -> Finding | None:
    """Level D from metadata alone (used when the full body is not fetched)."""
    sender = parse_sender(rec.from_header)
    kind = account_signal(rec)
    if sender is None or sender.is_personal or kind is None:
        return None
    context = classify_association(rec.subject, rec.snippet, "", kind, rec.list_unsubscribe or rec.bulk).context.value
    return Finding(rec.message_id, sender.domain, sender.service_name, kind, EvidenceLevel.DISCOVERED,
                   "account_email_metadata", None, None, _clean_subject(rec.subject), rec.sent_at, context, build_meta(sender))


def analyze_email(rec: EmailRecord, old: OldNumber | None = None) -> Finding | None:
    """Full analysis of one message (headers + body) against the configured old number."""
    sender = parse_sender(rec.from_header)
    if sender is None or sender.is_personal:
        return None

    kind = account_signal(rec)
    full = f"{rec.subject}\n{rec.snippet}\n{rec.text}"
    ctx = classify_association(rec.subject, rec.snippet, rec.text, kind, rec.list_unsubscribe or rec.bulk)
    secure = kind in (EmailKind.VERIFICATION, EmailKind.SECURITY) or ctx.context in PERSISTENT

    level, rule, hint, detail = EvidenceLevel.DISCOVERED, "account_email", None, None
    outcome = evaluate_phone_evidence(full, old, secure, account_phone=ctx.profile_event)
    if outcome:
        level, rule, hint, detail = outcome.level, outcome.rule, outcome.hint, outcome.detail
    elif ctx.profile_event:
        level, rule = EvidenceLevel.PHONE_RELATED, "phone_change_statement"
    elif ctx.phone_linked and ctx.context in PERSISTENT:
        # Phone wording right next to a security/recovery phrase. A stray "SMS"/"Handy" elsewhere is not enough.
        level, rule = EvidenceLevel.PHONE_RELATED, "phone_security_context"

    if kind is None:
        # No account-email signal in subject/snippet. Keep it only if the body strongly ties it to the
        # old number or states a phone change; a stray "different number" in unclassified mail is noise.
        if level not in (EvidenceLevel.EXACT, EvidenceLevel.PARTIAL) and rule != "phone_change_statement":
            return None
        kind = (EmailKind.SECURITY if ctx.context in PERSISTENT
                else EmailKind.MARKETING if ctx.context is Association.MARKETING else EmailKind.ACCOUNT_ACTIVITY)

    return Finding(rec.message_id, sender.domain, sender.service_name, kind, level, rule, hint, detail,
                   _clean_subject(rec.subject), rec.sent_at, ctx.context.value, build_meta(sender, ctx.sms_security))
