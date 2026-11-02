"""Plain-language explanations of why a finding was classified the way it was.

Always historical: evidence reflects when an email was sent, never the account's current settings.
No percentages or confidence scores.
"""

import json
from datetime import datetime

_KIND_PHRASE = {
    "registration": "account registration",
    "verification": "account verification",
    "security": "account security",
    "account_activity": "account",
    "marketing": "promotional",
}


def _year(sent_at: str | datetime | None) -> str:
    if isinstance(sent_at, datetime):
        return str(sent_at.year)
    return sent_at[:4] if sent_at else "an unknown year"


_CONTEXT_PHRASE = {
    "security_2fa": "sign-in security (SMS / verification)",
    "account_recovery": "account recovery",
    "profile_phone": "a phone number stored in the account",
    "registration": "account registration",
    "transaction": "an order, delivery or reservation",
    "business_contact": "a company's contact details",
    "marketing": "a promotion or newsletter",
}
_WEAK_CONTEXT_NOTE = {
    "transaction": " Phone numbers in orders, deliveries and reservations are usually one-off contact details, not "
                   "the number stored in an account, so this ranks low.",
    "business_contact": " A number in a sender's signature or contact details says little about your account.",
    "marketing": " A promotional email does not show that you have an account.",
}


def explain(level: str, rule: str, kind: str, sent_at, hint: str | None = None, detail: str | None = None,
            context: str | None = None, stale: bool = False, sms_security: bool = False) -> str:
    what = _KIND_PHRASE.get(kind, "account")
    when = _year(sent_at)
    where = _CONTEXT_PHRASE.get(context or "")
    ctx = f", in the context of {where}," if where else ""
    note = _WEAK_CONTEXT_NOTE.get(context or "", "")
    if sms_security:
        note += " The email also mentions SMS security codes."
    if context == "profile_phone" and level in ("partial", "phone_related"):
        note += (" It records that a number was added to the account on that date. It does not show that the number is still"
                 " set today or that it is your old one, so check the service itself.")
    if stale:
        note += (" This was classified by an older NumberTrace version that did not look at the email's context; "
                 "run a scan to re-analyse it.")
    if level == "exact":
        return (f"An {what} email from {when}{ctx} shows your full old number. This is historical evidence from "
                "when the email was sent, not a check of the account's current settings." + note)
    if level == "partial":
        n = ""
        if detail:
            try:
                n = f" (last {json.loads(detail).get('suffix_digits')} digits)"
            except (ValueError, AttributeError):
                pass
        return (f"A masked phone number in an {what} email from {when}{ctx} is consistent with your old number{n}. "
                "Many different numbers can share the same ending, so this is not confirmed." + note)
    if level == "conflicting":
        shown = f" ({hint})" if hint else ""
        return (f"An {what} email from {when} refers to a different phone number{shown} than your old one. "
                "That is not a match, and it does not prove the account was already updated.")
    if level == "phone_related":
        if rule == "number_shown_not_compared":
            return (f"An {what} email from {when} shows a phone number, but no old number is configured, so it "
                    "could not be compared. Set your old number to enable matching." + note)
        if rule == "legacy_phone_related":
            return ("An earlier NumberTrace version flagged this account as phone-related before your old number "
                    "was known. Run a scan to re-check it against your old number.")
        if rule == "phone_mentioned_in_account_email":
            return (f"An {what} email from {when} contained a phone-related word. NumberTrace v0.3 treated any such "
                    "word as evidence (even in a product name), so this is not reliable. Run a scan to re-analyse it.")
        if rule == "phone_change_statement":
            return (f"An {what} email from {when} says a phone number was added, changed or verified. "
                    "No number could be tied to your old one.")
        return (f"An {what} email from {when}{ctx} refers to SMS or phone-based security, but nothing links it to "
                "your old number.")
    if rule == "reanalysed_no_signal":
        if context == "marketing":
            return (f"This email from {when} is a promotion or newsletter. It does not show that you have an account with this "
                    "service, only that it sent you marketing mail. It says nothing about your phone number.")
        return (f"This email from {when} ({where or 'no clear context'}) was re-read with the current rules. It shows no sign of "
                "phone-based security or of your old number, so it is kept only as a record that the service sent you mail.")
    if rule == "account_email_metadata":
        return f"An {what} email from {when} suggests an account exists. Its content was not opened, so nothing is known about a phone number."
    return f"This service sent {what} emails (latest from {when}), but no association with your old number was identified."
