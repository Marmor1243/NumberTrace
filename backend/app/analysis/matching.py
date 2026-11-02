"""Compares phone evidence in an email with the user's configured OLD number.

Rules that must never be broken:
  * a different number is never a match (it becomes CONFLICTING, which is informational only);
  * a masked number whose visible digits contradict the old number is never PARTIAL;
  * numbers outside an account-specific phone context (footers, hotlines, codes, dates, order ids) are ignored.
"""

import json
from dataclasses import dataclass

from app.analysis.models import EvidenceLevel
from app.analysis.phone import Candidate, extract_candidates
from app.phone.numbers import OldNumber


@dataclass(frozen=True)
class MatchOutcome:
    level: EvidenceLevel
    rule: str
    hint: str | None
    detail: str | None


def masked_is_consistent(c: Candidate, old: OldNumber) -> bool:
    """True if every digit the email reveals agrees with the old number."""
    if not old.digits.endswith(c.suffix):
        return False
    if c.prefix and not any(rep.startswith(c.prefix) for rep in old.representations):
        return False
    # Mask length is unreliable (emails often show fewer/more mask characters than hidden digits), so total length
    # is not compared. But digits shown *between* masks ("49x76xx78") must line up with the old number.
    if c.pattern and "x" in c.pattern:
        middle = c.pattern[c.pattern.index("x") : c.pattern.rindex("x") + 1]
        if any(ch.isdigit() for ch in middle):
            same_length = [rep for rep in old.representations if len(rep) == len(c.pattern)]
            if same_length:
                return any(all(p == "x" or p == r for p, r in zip(c.pattern, rep, strict=True)) for rep in same_length)
    return True  # prefix and suffix agreed


def _outcome_for(c: Candidate, old: OldNumber | None) -> MatchOutcome | None:
    if old is None:
        if c.relevant:
            return MatchOutcome(EvidenceLevel.PHONE_RELATED, "number_shown_not_compared", None,
                                json.dumps({"old_number_configured": False}))
        return None
    if c.kind == "full":
        if c.e164 == old.e164 and c.relevant:
            return MatchOutcome(EvidenceLevel.EXACT, "exact_number_match", "full number shown", None)
        if c.specific:
            return MatchOutcome(EvidenceLevel.CONFLICTING, "different_number_shown", f"ends in {c.e164[-2:]}", None)
        return None
    if not c.relevant:
        return None
    if masked_is_consistent(c, old):
        n = len(c.suffix) + len(c.prefix)
        return MatchOutcome(EvidenceLevel.PARTIAL, "partial_number_match", f"last {len(c.suffix)} digits match",
                            json.dumps({"visible_digits": n, "suffix_digits": len(c.suffix), "ambiguous": True}))
    return MatchOutcome(EvidenceLevel.CONFLICTING, "different_number_shown", f"ends in {c.suffix}", None)


_PRIORITY = [EvidenceLevel.EXACT, EvidenceLevel.PARTIAL, EvidenceLevel.CONFLICTING, EvidenceLevel.PHONE_RELATED]


def evaluate_phone_evidence(text: str, old: OldNumber | None, secure_kind: bool, account_phone: bool = False) -> MatchOutcome | None:
    region = (old.region or "DE") if old else "DE"
    outcomes = [o for c in extract_candidates(text, secure_kind, region, account_phone) if (o := _outcome_for(c, old))]
    if not outcomes:
        return None
    return min(outcomes, key=lambda o: _PRIORITY.index(o.level))
