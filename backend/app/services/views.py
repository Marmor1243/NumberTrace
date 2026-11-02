"""Turns stored service rows into API payloads: explanations, Gmail links, settings links, summary stats."""

import json
import re
from urllib.parse import quote

from app.analysis.explain import explain
from app.analysis.models import EvidenceLevel
from app.analysis.relay import INTERMEDIARY_DOMAINS, RELAY_LABEL
from app.services.known_services import settings_url
from app.services.priority import assess, assess_automatic, excluded_from_queue, has_account_evidence, rank
from app.services.registry import guide_id_for, lookup
from app.services.repository import MIGRATION_STATUSES

_MESSAGE_ID = re.compile(r"^[0-9a-f]{6,32}$")
RESOLVED = {"updated", "not_linked", "no_longer_used"}
UNRESOLVED = {"not_reviewed", "needs_update", "unable_to_verify"}


def gmail_link(email: str | None, message_id: str) -> str | None:
    """Best-effort deep link to the message in Gmail's web UI (only for well-formed Gmail ids)."""
    if not email or not _MESSAGE_ID.match(message_id):
        return None
    return f"https://mail.google.com/mail/?authuser={quote(email)}#all/{message_id}"


_SIGNAL_TEXT = {"encoded_sender": "the encoded original sender in the relay address", "display_name": "the sender name"}


def _meta(e: dict) -> dict:
    try:
        info = json.loads(e.get("meta") or "{}")
    except ValueError:
        return {}
    return info if isinstance(info, dict) else {}


def _attribution(e: dict, service_name: str | None) -> dict | None:
    """Why this email is filed under this service, when it came through a privacy relay. Never an address."""
    info = _meta(e)
    via = info.get("via")
    if not via:
        return None
    signals = [s for s in info.get("signals", []) if s in _SIGNAL_TEXT]
    origin = info.get("origin") or ""
    label = RELAY_LABEL.get(via, via)
    why = (f"This email was forwarded by {label}, which is only a technical sender, not an account service. "
           f"NumberTrace filed it under {service_name or origin} because " +
           (" and ".join(_SIGNAL_TEXT[s] for s in signals) + f" both point to {origin}." if len(signals) > 1
            else (_SIGNAL_TEXT[signals[0]] + f" points to {origin}." if signals else "the relay address names it.")))
    return {"via": via, "via_label": label, "via_domain": info.get("via_domain"), "display_name": info.get("display"),
            "origin_domain": origin, "signals": signals, "reason": why}


def _evidence_view(e: dict, email: str | None, service_name: str | None = None) -> dict:
    info = _meta(e)
    return {
        "attribution": _attribution(e, service_name),
        "sms_security": bool(info.get("sms_security")),
        "message_id": e["message_id"],
        "subject": e["subject"],
        "sent_at": e["sent_at"],
        "kind": e["kind"],
        "level": e["level"],
        "rule": e["rule"],
        "hint": e["hint"],
        "match": e["match"],
        "context": e["assoc"],
        "relevance": e["relevance"],
        "stale": e["stale"],
        "feedback": e.get("feedback"),
        "stale_reason": e.get("issue_code") if e["stale"] else None,
        "stale_detail": e.get("issue_detail") if e["stale"] else None,
        "explanation": explain(e["level"], e["rule"], e["kind"], e["sent_at"], e["hint"], e["detail"], e["assoc"], e["stale"], bool(info.get("sms_security"))),
        "gmail_url": gmail_link(email, e["message_id"]),
    }


def annotate(service: dict) -> dict:
    """Adds importance (priority), queue membership and account-evidence labels. Idempotent."""
    if "importance" in service:
        return service
    imp = assess(service)
    service["importance"] = imp.level
    service["importance_reason"] = imp.reason
    service["importance_source"] = imp.source
    auto = assess_automatic(service)
    service["automatic_importance"] = auto.level
    service["automatic_reason"] = auto.reason
    service["category"] = imp.category
    service["category_label"] = imp.category_label
    service["excluded"] = excluded_from_queue(service)
    if service.get("confirmed"):
        service["account_evidence"] = "confirmed"
    elif service.get("source") == "manual":
        service["account_evidence"] = "manual"
    elif service.get("marketing_only"):
        service["account_evidence"] = "marketing_only"
    elif has_account_evidence(service):
        service["account_evidence"] = "emails"
    else:
        service["account_evidence"] = "none"
    return service


def group_key(s: dict) -> str:
    """Services that are the same vendor in the registry (paypal.com + paypal.de, google.com + gmail.com) share a key, INSIDE one
    mailbox: the key starts with the mailbox, so a group, and everything applied to a group (status, priority, undo), can never reach
    a service of another mailbox. A schema-7 service has no mailbox_id; it belongs to the legacy mailbox (1).
    Unknown services never group: grouping is only ever done on registry knowledge, never on guesses."""
    known = lookup(s["domain"])
    vendor = f"vendor:{known.name.lower()}" if known else f"domain:{s['domain']}"
    return f"mailbox:{s.get('mailbox_id', 1)}|{vendor}"


def assign_groups(services: list[dict]) -> None:
    """Marks, per vendor, ONE representative that carries the queue entry; the other rows keep all of their evidence,
    notes, decisions and feedback and point at it. Nothing is merged or deleted. The representative is the member that
    still needs work, then the more important / better evidenced one."""
    groups: dict[str, list[dict]] = {}
    for s in services:
        annotate(s)
        s["grouped_under"] = None
        s["group_members"] = []
        if not s["dismissed"] and not s["excluded"]:
            groups.setdefault(group_key(s), []).append(s)
    for members in groups.values():
        if len(members) < 2:
            continue
        rep = min(members, key=lambda m: (m["migration_status"] not in UNRESOLVED, rank(m["importance"]), -m["email_count"], m["id"]))
        for m in members:
            m["group_members"] = [{"id": o["id"], "domain": o["domain"], "migration_status": o["migration_status"],
                                   "importance": o["importance"], "importance_source": o["importance_source"]} for o in members if o is not m]
            if m is not rep:
                m["grouped_under"] = rep["id"]


def queue_key(s: dict):
    """Order of the migration queue: importance first, then work already known to be needed, then phone evidence."""
    status_order = {"needs_update": 0, "not_reviewed": 1, "unable_to_verify": 2}
    return (rank(s["importance"]), status_order.get(s["migration_status"], 3), -s["score_for_queue"], s["service_name"].lower())


def queue(services: list[dict]) -> list[dict]:
    """The required migration queue: live, unresolved, not excluded (marketing-only), in order."""
    assign_groups(services)
    for s in services:
        s["score_for_queue"] = s["priority"]
    items = [s for s in services if not s["dismissed"] and not s["excluded"] and not s["grouped_under"]
             and s["migration_status"] in UNRESOLVED]
    return sorted(items, key=queue_key)


def account_view(service: dict, email: str | None) -> dict:
    annotate(service)
    evidence = [_evidence_view(e, email, service["service_name"]) for e in sorted(service["evidence"], key=lambda e: (e["score"], e["sent_at"] or ""), reverse=True)]
    if evidence:
        explanation = evidence[0]["explanation"]
        if service["has_conflict"] and evidence[0]["level"] != "conflicting":
            explanation += " A different phone number was also shown in another email; that is not a match."
        if service["marketing_only"]:
            explanation = ("Only promotional emails were found from this sender. They show that it has your address, "
                           "not that you have an account.")
        if service["relevance"] == "none" and service["level"] != "discovered":
            explanation += " It is not ranked as relevant to your number change."
    elif service["source"] == "manual":
        explanation = "Added manually. NumberTrace has no email evidence for this service."
    else:
        explanation = "No stored evidence. Run a scan to look for emails from this service."
    return {
        "id": service["id"],
        "domain": service["domain"],
        "service_name": service["service_name"],
        "source": service["source"],
        "migration_status": service["migration_status"],
        "notes": service["notes"],
        "dismissed": service["dismissed"],
        "level": service["level"],
        "match": service["match"],
        "context": service["context"],
        "relevance": service["relevance"],
        "priority": service["priority"],
        "marketing_only": service["marketing_only"],
        "importance": service["importance"],
        "importance_reason": service["importance_reason"],
        "importance_source": service["importance_source"],
        "importance_override": service.get("importance_override"),
        "automatic_importance": service["automatic_importance"],
        "automatic_reason": service["automatic_reason"],
        "category": service["category"],
        "category_label": service["category_label"],
        "confirmed": bool(service.get("confirmed")),
        "account_evidence": service["account_evidence"],
        "in_queue": not service["dismissed"] and not service["excluded"] and not service.get("grouped_under"),
        "grouped_under": service.get("grouped_under"),
        "group_members": service.get("group_members", []),
        "queue_position": service.get("queue_position"),
        "guide_id": guide_id_for(service["domain"]),
        "needs_reanalysis": service["top_stale"],
        "stale_count": service["stale_count"],
        "has_conflict": service["has_conflict"],
        "email_count": service["email_count"],
        "kinds": service["kinds"],
        "first_seen": service["first_seen"],
        "last_seen": service["last_seen"],
        "explanation": explanation,
        "settings_url": settings_url(service["domain"]),
        # A row stored under a relay's technical domain (e.g. appleid.com) is a leftover from before relay attribution:
        # its emails may belong to another service. NumberTrace offers a check; it never moves anything on its own.
        "intermediary": INTERMEDIARY_DOMAINS.get(service["domain"]),
        "intermediary_label": RELAY_LABEL.get(INTERMEDIARY_DOMAINS.get(service["domain"], ""), None),
        "evidence": evidence,
    }


def build_summary(services: list[dict]) -> dict:
    live = [s for s in services if not s["dismissed"]]
    levels = {lvl.value: 0 for lvl in EvidenceLevel}
    relevance = {"high": 0, "medium": 0, "low": 0, "none": 0}
    statuses = {s: 0 for s in MIGRATION_STATUSES}
    for s in live:
        levels[s["level"]] += 1
        relevance[s["relevance"]] += 1
        statuses[s["migration_status"]] += 1
    total = len(live)
    resolved = sum(statuses[s] for s in RESOLVED)
    pending = queue(services)
    in_scope = [s for s in live if not s["excluded"] and not s.get("grouped_under")]
    by_status = {st: sum(1 for s in in_scope if s["migration_status"] == st) for st in MIGRATION_STATUSES}
    done = by_status["updated"] + by_status["not_linked"] + by_status["no_longer_used"]
    reviewed = len(in_scope) - by_status["not_reviewed"]
    pct = lambda n: round(100 * n / len(in_scope)) if in_scope else 0  # noqa: E731
    nxt = pending[0] if pending else None
    return {
        "total": total,
        "levels": levels,
        "relevance": relevance,
        "needs_reanalysis": sum(1 for s in live if s["stale_count"]),
        "conflicting_seen": sum(1 for s in live if s["has_conflict"]),
        "migration": statuses,
        "needs_review": statuses["not_reviewed"],
        "resolved": resolved,
        "progress_percent": round(100 * resolved / total) if total else 0,
        # v0.4: the required queue. Marketing-only services are left out unless you confirm them. "Reviewed" (you looked at
        # it) is not the same as "updated" (you changed the number), so both are reported.
        "queue": {
            "in_scope": len(in_scope),
            "excluded_marketing_only": sum(1 for s in live if s["excluded"]),
            "remaining": len(pending),
            "critical_remaining": sum(1 for s in pending if s["importance"] == "critical"),
            "high_remaining": sum(1 for s in pending if s["importance"] == "high"),
            "medium_remaining": sum(1 for s in pending if s["importance"] == "medium"),
            "low_remaining": sum(1 for s in pending if s["importance"] == "low"),
            "needs_update": by_status["needs_update"],
            "updated": by_status["updated"],
            "not_linked": by_status["not_linked"],
            "no_longer_used": by_status["no_longer_used"],
            "unable_to_verify": by_status["unable_to_verify"],
            "not_reviewed": by_status["not_reviewed"],
            "reviewed": reviewed,
            "resolved": done,
            "reviewed_percent": pct(reviewed),
            "updated_percent": pct(by_status["updated"]),
            "resolved_percent": pct(done),
            "next": {"id": nxt["id"], "service_name": nxt["service_name"], "importance": nxt["importance"],
                     "reason": nxt["importance_reason"]} if nxt else None,
        },
    }
