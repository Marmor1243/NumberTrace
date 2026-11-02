"""Is an email marketing/newsletter mail rather than a real account, security or transactional message?

A marketing email only shows that an address is on a mailing list. It is never proof that the recipient has an
account, so it must not become "registration" or "verification" evidence just because it uses account-ish words
("Your code is PAYDAY10", "Willkommen im Club", "verify your cart"). Linear-time, local, rule-based.
"""

import re

_PROMO = re.compile(
    r"\d{1,3}\s?%|prozent|%\s*off|\boff your\b|discount|rabatt|gutschein|coupon|voucher|\bpromo(?:tion|\s*code)?\b|\bsale\b|"
    r"angebot|\bdeals?\b|newsletter|\bspar\w*|schnäppchen|gratis|kostenlos|free (?:shipping|gift|delivery)|versandkostenfrei|"
    r"jetzt (?:kaufen|sichern|bestellen|shoppen|entdecken|gewinnen|anmelden)|shop now|buy now|limited[- ]time|nur heute|"
    r"last chance|letzte chance|black friday|cyber monday|payday|flash sale|exklusiv\w*|gewinnspiel|giveaway|sweepstakes?|"
    r"new arrivals|bestsellers?|top transfer|trikot",
    re.I,
)
# Pictographs: emoji-heavy subjects are almost always campaigns.
_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⭐⬆⬇⤴⤵]")
_BODY_WINDOW = 6000


def _shouting(subject: str) -> bool:
    letters = [c for c in subject if c.isalpha()]
    return len(letters) >= 10 and sum(c.isupper() for c in letters) / len(letters) >= 0.7


def promotional_subject(subject: str) -> bool:
    """Campaign-style subject: promo wording, ALL-CAPS headline, or several emoji."""
    return bool(_PROMO.search(subject)) or _shouting(subject) or len(_EMOJI.findall(subject)) >= 2


def is_marketing(subject: str, snippet: str, body: str = "", bulk: bool = False) -> bool:
    """Marketing if the subject reads like a campaign, or the mail is a bulk/list mailing that also carries promo wording
    in its snippet or body. Bulk headers alone are NOT enough: many genuine confirmations include an unsubscribe link."""
    if promotional_subject(subject):
        return True
    if not bulk:
        return False
    hits = {m.group(0).lower() for m in _PROMO.finditer(f"{snippet}\n{body[:_BODY_WINDOW]}")}
    return len(hits) >= 1 and (bool(_PROMO.search(snippet)) or len(hits) >= 2)
