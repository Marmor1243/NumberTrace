"""Transparent, rule-based migration priority ("importance").

Importance answers "how much does it matter that my number is right on this account?". It is evaluated separately
from phone evidence (what old emails showed): an important account is prioritised even with no phone evidence, and an
exact number in a one-off reservation does not make an unimportant service important. No percentages or scores are
shown; every result carries a plain-language reason and its source (you, the registry, or a rule).
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from app.services.registry import IMPORTANCE, IMPORTANCE_RANK, lookup

ACCOUNT_CONTEXTS = {"registration", "security_2fa", "account_recovery", "profile_phone"}
ACCOUNT_KINDS = {"registration", "verification", "security"}
INACTIVE_YEARS = 4
OVERRIDES = (*IMPORTANCE,)


@dataclass(frozen=True)
class Importance:
    level: str  # critical | high | medium | low
    reason: str
    source: str  # user | registry | rule
    category: str | None  # registry category id
    category_label: str | None
    known_name: str | None


def _years_ago(iso: str | None, now: datetime) -> float | None:
    if not iso:
        return None
    try:
        then = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return (now - then).days / 365.25


def has_account_evidence(service: dict) -> bool:
    """Does something show that you actually registered here (not just got mail from them)?

    Counts: you confirmed it, you added it yourself, or an email of a registration / verification / security kind or
    context exists. Marketing, order/reservation, business-contact and unknown contexts do not count."""
    if service.get("confirmed") or service.get("source") == "manual":
        return True
    for e in service.get("evidence", []):
        if e["assoc"] in ACCOUNT_CONTEXTS or (e["kind"] in ACCOUNT_KINDS and e["assoc"] != "marketing"):
            return True
    return False


def excluded_from_queue(service: dict) -> bool:
    """Marketing-only services stay out of the required queue unless you confirm the account or set a priority."""
    return bool(service.get("marketing_only")) and not service.get("confirmed") and service.get("importance_override") is None


def assess(service: dict, now: datetime | None = None) -> Importance:
    now = now or datetime.now(UTC)
    known = lookup(service["domain"])
    cat = known.category if known else None
    cid, clabel, kname = (cat.id, cat.label, known.name) if known and cat else (None, None, None)

    def result(level: str, reason: str, source: str) -> Importance:
        return Importance(level, reason, source, cid, clabel, kname)

    override = service.get("importance_override")
    if override in IMPORTANCE:
        return result(override, f"You set this priority to {override}.", "user")

    if service.get("marketing_only") and not service.get("confirmed"):
        return result("low", "Only marketing mail was found. That does not show that you have an account here.", "rule")

    stale_only = bool(service.get("evidence")) and all(e["stale"] for e in service["evidence"])
    evidence = has_account_evidence(service)
    years = _years_ago(service.get("last_seen"), now)

    if known and cat:
        if not evidence and not service.get("evidence") and service.get("source") != "manual":
            return result("low", f"{cat.label}, but no emails from this service are stored, so there is no sign of an account.", "rule")
        level = cat.importance
        reason = f"{cat.label}: {cat.why}."
        if level != "critical" and not service.get("confirmed") and years is not None and years > INACTIVE_YEARS:
            return result("low", f"{cat.label}, but the last email is about {int(years)} years old; it may be inactive. Mark it important if you still use it.", "rule")
        if years is not None and years > INACTIVE_YEARS and level == "critical":
            reason += f" (Last email about {int(years)} years ago, but accounts like this are checked anyway.)"
        return result(level, reason, "registry")

    # Unknown service: conservative defaults.
    if evidence:
        reason = "Unrecognised service that sent registration, verification or security emails, so you probably have an account."
        if service.get("confirmed"):
            reason = "Unrecognised service; you confirmed that this is your account."
        elif service.get("source") == "manual":
            reason = "Unrecognised service that you added yourself."
        if stale_only and not service.get("confirmed"):
            reason += " (Based on an older classification; re-analyse to confirm.)"
        if years is not None and years > INACTIVE_YEARS and not service.get("confirmed"):
            return result("low", f"Unrecognised service whose last email is about {int(years)} years old; it may be inactive.", "rule")
        return result("medium", reason, "rule")
    contexts = {e["assoc"] for e in service.get("evidence", [])}
    if "transaction" in contexts:
        return result("low", "Only order, reservation or other one-off transactional mail was found, which does not show a registered account.", "rule")
    return result("low", "No established account evidence for this service.", "rule")


def assess_automatic(service: dict, now: datetime | None = None) -> Importance:
    """What the rules alone would say, ignoring any manual override (what "Reset to automatic" would restore)."""
    return assess({**service, "importance_override": None}, now)


def rank(level: str) -> int:
    return IMPORTANCE_RANK[level]
