"""Association context: WHY does an email mention a phone number or phone-based security?

Independent of the number match (exact/partial/…): an exact match in a restaurant reservation says little about
account settings, while a masked ending in a "your recovery phone" email says a lot.

Rules look for contextual *phrases* ("phone number was added", "two-step verification … by SMS"), never for isolated
words like "Handy" or "phone", which appear in product titles and boilerplate. Everything is local and linear-time:
anchors are found with flat patterns, then a bounded window around each anchor is inspected.
"""

import re
from dataclasses import dataclass, replace
from enum import StrEnum

from app.analysis.marketing import is_marketing, promotional_subject
from app.analysis.models import EmailKind
from app.analysis.phone import EVENT_STATEMENT, footer_start


class Association(StrEnum):
    SECURITY_2FA = "security_2fa"  # SMS / phone based sign-in security
    ACCOUNT_RECOVERY = "account_recovery"  # phone used to recover the account or reset the password
    PROFILE_PHONE = "profile_phone"  # a phone number stored in the profile / settings
    REGISTRATION = "registration"  # given while signing up
    TRANSACTION = "transaction"  # order, delivery, booking or reservation contact details (usually one-off)
    BUSINESS_CONTACT = "business_contact"  # a company's own contact details or a sender's signature
    MARKETING = "marketing"  # promotion / newsletter: says nothing about an account
    UNKNOWN = "unknown"


# Contexts in which a phone number is part of the account itself and may need updating.
PERSISTENT = {Association.SECURITY_2FA, Association.ACCOUNT_RECOVERY, Association.PROFILE_PHONE}

_F = re.I
_PHONE_ISH = re.compile(
    r"\b(?:sms|text message|textnachricht|kurznachricht|phone|mobile|cell(?:ular)?|handy|telefon|mobilfunk|"
    r"mobiltelefon|rufnummer|mobilnummer)\w*",
    _F,
)
_PHONEWORD = r"(?:phone|mobile|cell(?:ular)?|handy|telefon|mobilfunk|mobil|rufnummer)(?:[\s-]?(?:number|nummer|nr\.?))?"
# Profile phrases need the word "number"/"Nummer": "update your mobile app" or "Handy Stativ" must not match.
_NUMBERWORD = r"(?:(?:phone|mobile|cell(?:ular)?|handy|telefon|mobilfunk|mobil)[\s-]?(?:number|nummer|nr\.?)|rufnummer)"

# Strong account-security anchors. "Handy Stativ" or "phone case" can never match these.
_TWO_FACTOR = re.compile(
    r"two-?factor|2-?step|two-?step|\b2fa\b|multi-?factor|zwei-?faktor|2-?faktor|zweistufig|"
    r"sms-?(?:code|verification|authentication|authentifizierung|bestätigung|verifizierung|passcode|sicherheitscodes?|security[\s-]codes?)|"
    r"(?:sicherheitscodes?|security[\s-]codes?)\s+(?:per|via|by|über)\s+sms|"
    r"(?:code|passcode|pin|tan)\s+(?:by|via|per|per|über)\s+(?:sms|text)|"
    r"(?:sent|send|sending|texted|gesendet|geschickt|verschickt)\s+(?:a|an|the|your|ein(?:en)?|den|ihren|deinen)?\s*"
    r"(?:\w+\s+){0,2}?(?:code|passcode|pin)\s+(?:to|an|auf)\s+(?:your|ihr\w*|dein\w*)\s+(?:\w+\s+){0,2}?"
    + _PHONEWORD,
    _F,
)
_RECOVERY = re.compile(
    r"recovery\s+(?:phone|mobile|number|options?|info)|wiederherstellungs\w*|account\s+recovery|recover\s+your\s+account|"
    r"konto\s+wiederherstellen|kontowiederherstellung|"
    r"reset\s+your\s+password|forgot(?:ten)?\s+(?:your\s+)?password|passwort\s+(?:zurücksetzen|vergessen)",
    _F,
)
_PROFILE = re.compile(
    r"\b" + _NUMBERWORD + r"\s+(?:has\s+been\s+|was\s+|is\s+|wurde\s+|ist\s+)?"
    r"(?:added|changed|updated|verified|confirmed|linked|saved|removed|hinzugefügt|geändert|bestätigt|aktualisiert|"
    r"verifiziert|gespeichert|hinterlegt|entfernt)\b|"
    r"\b(?:add|update|change|verify|confirm|hinzufügen|aktualisieren|ändern|bestätigen|verifizieren)\s+"
    r"(?:your\s+|the\s+|a\s+|deine\s+|ihre\s+|eine\s+|die\s+)?(?:new\s+|neue\s+)?" + _NUMBERWORD + r"\b|"
    r"\b" + _NUMBERWORD + r"[^.\n]{0,25}\b(?:on\s+file|in\s+your\s+(?:profile|account|settings)|"
    r"im\s+profil|in\s+(?:ihrem|deinem)\s+(?:konto|profil))|"
    r"\b(?:hinterlegte|gespeicherte|registrierte|saved|registered|stored)\s+(?:\w+\s+)?" + _NUMBERWORD + r"\b|"
    r"\b(?:your|ihre|deine)\s+(?:account|konto|profile|profil)\s+" + _NUMBERWORD + r"\b",
    _F,
)
# A verification code alone is weaker: it also appears in one-off flows (a reservation confirmed by SMS code).
_CODE = re.compile(
    r"verification\s+code|security\s+code|one-?time\s+(?:code|password|passcode)|login\s+code|sign-?in\s+code|"
    r"bestätigungscode|verifizierungscode|einmalcode|sicherheitscode|anmeldecode|sicherheitswarnung|security\s+alert|"
    r"new\s+(?:sign-?in|log-?in)|neue\s+anmeldung",
    _F,
)
_TRANSACTION = re.compile(
    r"bestell|\border\b|reservier|reservation|\bbooking\b|buchung|lieferung|liefer(?:t|ung)|delivery|delivered|"
    r"zustell|zugestellt|geliefert|versand|versendet|\bshipped\b|shipment|dispatch|tracking|sendungs|\bpaket\b|rechnung|"
    r"invoice|receipt|beleg|zahlung|payment|\bticket|\btermin\b|appointment|\btisch\b|table for|stornier|retoure|"
    r"\breturn\b",
    _F,
)
_REGISTRATION = re.compile(
    r"welcome to|thanks? for (?:signing up|registering|joining)|confirm your (?:e-?mail|account|registration)|"
    r"activate your account|account (?:has been )?created|your new account|willkommen|registrierung|"
    r"konto (?:wurde )?erstellt|bestätige[n]? (?:deine|ihre) (?:e-?mail|registrierung)",
    _F,
)
_BUSINESS = re.compile(
    r"mit freundlichen grüßen|freundliche grüße|viele grüße|best regards|kind regards|sincerely|geschäftsführer|"
    r"amtsgericht|handelsregister|\bhrb\b|ust-?id|contact us|kontaktieren sie uns|kundenservice|customer (?:service|support)|"
    r"hotline|öffnungszeiten|opening hours",
    _F,
)
_SMS_SECURITY = re.compile(
    r"\bsms[\s-]?(?:sicherheits|security|verifizierungs|bestätigungs|verification|authentifizierung|authentication)?[\s-]?codes?\b|"
    r"\b(?:sicherheits|security|verifizierungs|verification|bestätigungs)[\s-]?codes?\b[^.\n]{0,40}\b(?:per|via|by|über)\s+sms\b|"
    r"\bsms\b[^.\n]{0,60}\b(?:sicherheit|security|verifi|bestätig|login|anmeld)\w*|"
    r"\b(?:sicherheit|security)\w*[^.\n]{0,60}\bsms\b",
    _F,
)
_WINDOW = 140
_MAX_ANCHORS = 12


@dataclass(frozen=True)
class AssociationResult:
    context: Association
    phone_linked: bool  # the security/recovery/profile phrase sits next to phone wording (not just "a code")
    profile_event: bool = False  # "your phone number was added/changed/verified"
    sms_security: bool = False  # SMS security codes / verification are mentioned (secondary to the main context)


def _linked(text: str, pattern: re.Pattern) -> bool:
    for i, m in enumerate(pattern.finditer(text)):
        if i >= _MAX_ANCHORS:
            break
        if _PHONE_ISH.search(text[max(0, m.start() - _WINDOW) : m.end() + _WINDOW]):
            return True
    return False


def has_account_security_phrase(*fields: str) -> bool:
    """Cheap metadata-only check (subject/snippet): does this look like a phone/account-security email at all?"""
    text = " ".join(fields)
    return bool(_TWO_FACTOR.search(text) or _RECOVERY.search(text) or _PROFILE.search(text) or EVENT_STATEMENT.search(text))


def classify_association(subject: str, snippet: str, body: str, kind: EmailKind | None, bulk: bool = False) -> AssociationResult:
    """Why does this email mention a phone number / phone security? Marketing is decided first: promotional mail is
    only kept as a security/recovery/profile context when a phone-linked security phrase is present AND the subject
    itself is not a campaign headline."""
    result = _classify_core(subject, snippet, body, kind)
    full = f"{subject}\n{snippet}\n{body}"
    if result.context in PERSISTENT and _SMS_SECURITY.search(full[: footer_start(full)]):
        result = replace(result, sms_security=True)
    if is_marketing(subject, snippet, body, bulk):
        genuine = result.context in PERSISTENT and result.phone_linked and not promotional_subject(subject)
        if not genuine:
            return AssociationResult(Association.MARKETING, False)
    return result


def _classify_core(subject: str, snippet: str, body: str, kind: EmailKind | None) -> AssociationResult:
    full = f"{subject}\n{snippet}\n{body}"
    text = full[: footer_start(full)]  # boilerplate (unsubscribe/imprint) never counts as evidence
    head = f"{subject}\n{snippet}"
    transactional_subject = bool(_TRANSACTION.search(subject))

    if _PROFILE.search(text) or EVENT_STATEMENT.search(text):
        return AssociationResult(Association.PROFILE_PHONE, True, True)
    if _RECOVERY.search(text) and not transactional_subject:
        return AssociationResult(Association.ACCOUNT_RECOVERY, _linked(text, _RECOVERY))
    if _TWO_FACTOR.search(text) and not transactional_subject:
        return AssociationResult(Association.SECURITY_2FA, _linked(text, _TWO_FACTOR))
    if _CODE.search(head) or kind in (EmailKind.VERIFICATION, EmailKind.SECURITY):
        if not transactional_subject:
            return AssociationResult(Association.SECURITY_2FA, _linked(text, _CODE))
    if transactional_subject:
        return AssociationResult(Association.TRANSACTION, False)
    if kind == EmailKind.REGISTRATION or _REGISTRATION.search(head):
        return AssociationResult(Association.REGISTRATION, False)
    if len({m.group(0).lower() for m in _TRANSACTION.finditer(text[:6000])}) >= 2:
        return AssociationResult(Association.TRANSACTION, False)
    if _BUSINESS.search(text):
        return AssociationResult(Association.BUSINESS_CONTACT, False)
    return AssociationResult(Association.UNKNOWN, False)
