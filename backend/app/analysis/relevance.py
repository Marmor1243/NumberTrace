"""Migration relevance: how likely is it that this finding means "update your number here"?

Combines the two independent classifications per email (number match x association context) and the user's
own feedback. Pure functions; no scores are shown to the user, only the tier.
"""

import json
from dataclasses import dataclass

from app.analysis.association import PERSISTENT, Association

FEEDBACK_VERDICTS = ("relevant", "not_relevant", "incorrect", "unsure")
TIER_RANK = {"high": 3, "medium": 2, "low": 1, "none": 0}
_MATCH_WEIGHT = {"exact": 4, "partial_strong": 3, "mentioned": 2, "partial_weak": 1, "different": 0, "none": 0}
_CONTEXT_WEIGHT = {
    Association.SECURITY_2FA: 5, Association.ACCOUNT_RECOVERY: 5, Association.PROFILE_PHONE: 6,
    Association.REGISTRATION: 3, Association.UNKNOWN: 2, Association.BUSINESS_CONTACT: 1, Association.TRANSACTION: 0,
    Association.MARKETING: 0,
}
_WEAK_CONTEXTS = {Association.TRANSACTION, Association.BUSINESS_CONTACT}


def match_category(level: str, detail: str | None) -> str:
    """exact | partial_strong | partial_weak | different | mentioned | none (independent of context)."""
    if level == "exact":
        return "exact"
    if level == "partial":
        try:
            info = json.loads(detail or "{}")
        except ValueError:
            info = {}
        # Four or more visible ending digits are distinctive. A visible prefix (country code, "0176") is shared by
        # millions of numbers, so it adds nothing; a one/two/three-digit ending is weak.
        strong = (info.get("suffix_digits") or 0) >= 4
        return "partial_strong" if strong else "partial_weak"
    if level == "conflicting":
        return "different"
    if level == "phone_related":
        return "mentioned"
    return "none"


def _base_tier(match: str, context: Association) -> str:
    persistent = context in PERSISTENT
    if match == "exact":
        return "high" if persistent else "medium" if context in (Association.REGISTRATION, Association.UNKNOWN) else "low"
    if match == "partial_strong":
        return "high" if persistent else "medium" if context == Association.REGISTRATION else "low"
    if match == "partial_weak":
        return "medium" if persistent else "low"
    if match == "mentioned":
        return "medium" if persistent else "low"
    return "none"  # a different number or no phone evidence at all


@dataclass(frozen=True)
class Relevance:
    match: str
    context: str
    tier: str
    score: int  # for ordering only
    stale: bool  # classified under older rules (or the number changed): context is not trustworthy


def assess(finding: dict, current_version: int) -> Relevance:
    """finding: a stored row (level, detail, context, version, rule, feedback, sent_at)."""
    match = match_category(finding["level"], finding.get("detail"))
    raw = finding.get("context")
    stale = finding.get("version") != current_version or raw is None
    try:
        context = Association(raw) if raw and not stale else Association.UNKNOWN
    except ValueError:
        context, stale = Association.UNKNOWN, True
    tier = _base_tier(match, context)
    if stale and TIER_RANK[tier] > TIER_RANK["medium"]:
        tier = "medium"  # never "high" on rules that have not looked at the context
    if stale and finding.get("rule") == "phone_mentioned_in_account_email":
        tier = "low"  # the old keyword rule fired on any mention (e.g. a product called "Handy ...")
    feedback = finding.get("feedback")
    if feedback == "relevant":
        tier = "high"
    elif feedback in ("not_relevant", "incorrect"):
        tier = "none"
    score = TIER_RANK[tier] * 100 + _MATCH_WEIGHT[match] * 10 + _CONTEXT_WEIGHT[context]
    return Relevance(match, context.value, tier, score, stale)
