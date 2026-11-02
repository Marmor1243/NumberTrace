"""Finds phone-number-like strings in untrusted email text and judges whether they are account-specific.

Everything here is linear-time: candidates come from a single flat character-class scan, never from
nested-quantifier regexes. Nothing in this module logs or returns more than masked digits.
"""

import re
from dataclasses import dataclass

from app.phone.numbers import DEFAULT_REGION, parse_for_comparison

KEYWORD = re.compile(
    r"\b(?:phone|mobile|cell(?:ular)?|sms|text message|telephone|handy(?:nummer)?|handy-?nr|"
    r"mobilfunknummer|mobilnummer|mobiltelefon(?:nummer)?|telefon(?:nummer)?|telefonnr|rufnummer|tel)\b",
    re.I,
)
PHONE_WORDS = KEYWORD

# A phone number being added/changed/verified/linked on the account. Phrases only, never a bare "phone" or "Handy".
_NUM = (r"(?:(?:phone|mobile|cell(?:ular)?|telefon|handy|mobilfunk|mobil)[\s-]?(?:number|nummer|nr\.?)|rufnummer|"
        r"recovery[\s-]+(?:(?:phone|mobile)[\s-]+)?number|wiederherstellungs[\s-]?(?:telefon|handy|mobil)?[\s-]?nummer)")
_ADV = r"(?:(?:erfolgreich|successfully|jetzt|nun|bereits|now|already|neu|new)\s+)*"
_AUX = r"(?:(?:has\s+been|have\s+been|was|is|wurde|ist|wurden|sind)\s+)?"
_VERB = (r"(?:added|changed|updated|verified|confirmed|linked|saved|set|removed|hinzugefügt|geändert|bestätigt|aktualisiert|"
         r"verifiziert|verknüpft|angegeben|hinterlegt|gespeichert|eingetragen|entfernt)")
EVENT_STATEMENT = re.compile(
    r"\b(?:"
    + _NUM + r"\s+(?:[*•●·…∗＊]{1,8}\s?\d{2,6}\s+)?" + _ADV + _AUX + _ADV + _VERB +  # "Telefonnummer (***99) erfolgreich verifiziert"
    r"|(?:added|verified|confirmed|updated|changed|linked|set)\s+(?:a\s+|your\s+|the\s+|eine\s+|deine\s+|die\s+)?(?:new\s+|neue\s+)?" + _NUM +
    r"|" + _NUM + r"[^.\n]{0,60}?\b(?:verknüpft|verbunden|linked|connected|associated)\b"  # "… mit deinem Konto verknüpft"
    r")",
    re.I,
)
# A phone number ending shown right after an account-phone sentence: "Nummer endet auf 99", "(99)", "***99".
_PAREN = re.compile(
    r"\b(?:phone|mobile|telefon(?:nummer)?|handy(?:nummer)?|mobilnummer|rufnummer|tel)\b[^\w\n]{0,6}[(\[]\s*[*•●·…x.]{0,8}\s*(\d{2,4})\s*[)\]]",
    re.I,
)
_LONE_MASK = re.compile(
    r"\b(?:phone|mobile|telefon(?:nummer)?|handy(?:nummer)?|mobilnummer|rufnummer|number|nummer)\b[^\w\n]{0,4}[*•●·…∗＊]{1,8}\s?(\d{2,4})\b", re.I)

_RUN = re.compile(r"[0-9+*•●·…∗＊‧∙⋅◦xX().\-/\s]{5,40}")  # one flat class: linear (German numbers often use "/")
_ENDING = re.compile(
    r"\b(?:ending\s+(?:in|with|on)(?:\s+digits)?|ends?\s+(?:in|with)|(?:last|final)\s+(?:two|three|four|2|3|4)\s+digits(?:\s+(?:are|is|being))?|"
    r"end(?:et|end)\s+(?:auf|mit)|mit\s+der\s+endung|endziffern(?:\s+(?:lauten|sind|ist))?|"
    r"letzten\s+(?:zwei|drei|vier|2|3|4)\s+ziffern(?:\s+(?:lauten|sind|ist))?)[\s:]{1,3}(\d{2,6})\b|"
    r"\bauf\s+(\d{2,6})\s+endet\b|\bthat\s+ends?\s+(?:in|with)\s+(\d{2,6})\b",
    re.I,
)
_FOOTER = re.compile(r"impressum|unsubscribe|abmelden|all rights reserved|alle rechte vorbehalten|©|datenschutz|privacy policy", re.I)
_SENTENCE_END = re.compile(r"[.!?]\s+|\n")
_DATE = re.compile(r"^(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}[./-]\d{1,2}[./-]\d{1,2})$")

# Words right before a number that mean "this is not the account's phone number".
_NEG_FULL = re.compile(
    r"hotline|helpline|support|service|kundenservice|kundendienst|kontakt|contact|call us|rufen sie|anrufen|fax|"
    r"öffnungszeiten|opening hours|customer care|order|bestell|invoice|rechnung|tracking|sendungs|referenz|reference|"
    r"\bcode\b|\bpin\b|\botp\b|token|iban|card|karte|\bid\b|\bnr\.|#",
    re.I,
)
_NEG_MASKED = re.compile(r"card|karte|iban|konto|visa|mastercard|amex|order|bestell|invoice|rechnung|tracking", re.I)
# When the email itself says "phone number linked to your account", "Konto"/"account" is the subject, not a bank account.
_NEG_MASKED_ACCT = re.compile(r"card|karte|iban|visa|mastercard|amex|order|bestell|invoice|rechnung|tracking", re.I)
_POSSESSIVE = re.compile(
    r"\b(?:your|ihre[rnms]?|deine[rnms]?|dein)\s+(?:\w+\s+){0,2}?(?:phone|mobile|cell|handy|telefon|rufnummer|mobilfunk|number|nummer)",
    re.I,
)
_DELIVERY = re.compile(
    r"\b(?:sent|sending|texted|gesendet|geschickt|verschickt|schicken|senden|\w*sms|\w*code)\b[^.\n]{0,40}\b(?:to|an|auf)\b", re.I
)

_MASK_CHARS = "*•●·…∗＊‧∙⋅◦"
_MAX_CANDIDATES = 20


@dataclass(frozen=True)
class Candidate:
    kind: str  # "full" | "masked"
    e164: str | None  # full numbers only; transient, never stored
    prefix: str  # visible leading digits of a masked number
    suffix: str  # visible trailing digits
    pattern: str  # digits and 'x' (hidden) for alignment checks; "" if the email gave no mask length
    relevant: bool  # appears in an account-specific phone context
    specific: bool  # context strong enough to call a non-matching number a conflict


def footer_start(text: str) -> int:
    """Index where boilerplate begins (imprint/unsubscribe/…); numbers after it are generic."""
    for m in _FOOTER.finditer(text):
        if m.start() >= len(text) * 0.3:
            return m.start()
    return len(text)


def _context(low: str, start: int, end: int) -> tuple[str, str]:
    return low[max(0, start - 80) : start], low[end : end + 30]


def _trim_run(text: str, start: int, end: int) -> tuple[int, int]:
    """Strip separators/stray x's so word-boundary checks work (e.g. "…1234567 xml")."""
    while start < end and (text[start].isspace() or text[start] in ".-)/xX") and not (text[start] in "xX" and start + 1 < end and text[start + 1] in "xX*•●·"):
        start += 1
    while end > start and (text[end - 1].isspace() or text[end - 1] in ".-(/xX"):
        if text[end - 1] in "xX" and end - 2 >= start and text[end - 2] in "xX":
            break
        end -= 1
    return start, end


def extract_candidates(text: str, kind_is_secure: bool, region: str = DEFAULT_REGION, account_phone: bool = False) -> list[Candidate]:
    """account_phone: the email itself states that a phone number was added/verified/linked on the account. Only then
    is a bare ending ("endet auf 99", "(99)", "***99") treated as that account's number."""
    low = text.lower()
    limit = footer_start(text)
    out: list[Candidate] = []

    for m in _RUN.finditer(text):
        if m.start() >= limit or len(out) >= _MAX_CANDIDATES:
            break
        s, e = _trim_run(text, m.start(), m.end())
        if e - s < 4 or (s > 0 and text[s - 1].isalnum()) or (e < len(text) and text[e].isalnum()):
            continue
        run = text[s:e]
        digits = [c for c in run if c.isdigit()]
        xs = sum(c in "xX" for c in run)
        masks = sum(c in _MASK_CHARS for c in run) + run.count("…") + (xs if xs >= 2 else 0)  # "…" elides several digits
        before, after = _context(low, s, e)
        has_kw = bool(KEYWORD.search(before) or KEYWORD.search(after))
        owned = bool(_POSSESSIVE.search(before) or _DELIVERY.search(before))

        if masks == 0:
            if not 7 <= len(digits) <= 15 or _DATE.match(run.strip()):
                continue
            e164 = parse_for_comparison(run, region)
            if e164 is None or _NEG_FULL.search(before[-40:]):
                continue
            relevant = has_kw or owned
            specific = owned or (kind_is_secure and bool(KEYWORD.search(before[-60:])))
            out.append(Candidate("full", e164, "", "", "", relevant, specific))
        else:
            if masks < 2 or _NEG_MASKED.search(before[-25:]):
                continue
            compact = "".join(c for c in run if c.isdigit() or c in _MASK_CHARS or c in "xX")
            pattern = "".join("x" if c in _MASK_CHARS or c in "xX" else c for c in compact)
            prefix = pattern[: pattern.index("x")]
            suffix = pattern[pattern.rindex("x") + 1 :]
            if len(suffix) < 2 or len(pattern) > 20:
                continue
            relevant = has_kw or owned
            out.append(Candidate("masked", None, prefix, suffix, pattern, relevant, relevant))

    for m in _ENDING.finditer(text):
        if m.start() >= limit or len(out) >= _MAX_CANDIDATES:
            break
        before, after = _context(low, m.start(), m.end())
        neg = _NEG_MASKED_ACCT if account_phone else _NEG_MASKED
        if neg.search(before[-30:]) or neg.search(low[max(0, m.start() - 12) : m.start()]):
            continue
        sentence = _SENTENCE_END.split(before)[-1]  # a phone word in an earlier sentence ("Update your mobile app.") is not about this ending
        rest = _SENTENCE_END.split(after)[0]
        relevant = bool(KEYWORD.search(sentence) or KEYWORD.search(rest) or _POSSESSIVE.search(sentence)) or account_phone
        out.append(Candidate("masked", None, "", m.group(1) or m.group(2) or m.group(3), "", relevant, relevant))
    if account_phone:
        for pattern in (_PAREN, _LONE_MASK):
            for m in pattern.finditer(text):
                if m.start() >= limit or len(out) >= _MAX_CANDIDATES:
                    break
                if not any(c.suffix == m.group(1) for c in out):
                    out.append(Candidate("masked", None, "", m.group(1), "", True, True))
    return out
