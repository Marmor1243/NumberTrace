"""Correct a wrongly attributed service without a mailbox scan (v0.4.4).

Example: emails stored under "Appleid" (the technical domain of Apple Private Relay) really came from Vinted.

For one service, only the Gmail messages behind its stored findings are re-read (read-only, by stored id, analysed in
memory and discarded). Each is attributed again with the current rules. The result is a PLAN that the user must confirm:
nothing is moved by looking at it. Applying it changes only the owning service and the classification of the affected
findings (Gmail message ids, scan provenance and your feedback are kept) and never copies a status, note or priority
from one service to another. A service that still has its own evidence stays; one that is left empty is hidden (not
deleted, restorable) only when it carries none of your decisions.
"""

import dataclasses

from app.analysis.classifier import analyze_email, build_meta
from app.analysis.domains import parse_sender_ex
from app.phone.numbers import OldNumber
from app.services.reanalysis import _fallback, _read
from app.services.repository import MailboxNotSupported, Repository

MAX_MESSAGES = 60  # a re-attribution is a small, interactive check, not a scan


class NotFound(Exception):
    pass


class PlanChanged(Exception):
    """What would move differs from the plan the user confirmed (the mailbox or the rules changed in between)."""


def _decisions(svc: dict) -> list[str]:
    out = []
    if svc["migration_status"] != "not_reviewed":
        out.append(f"status “{svc['migration_status'].replace('_', ' ')}”")
    if svc.get("notes"):
        out.append("notes")
    if svc.get("importance_override"):
        out.append("your priority")
    if svc.get("confirmed"):
        out.append("“this is my account”")
    return out


def _summary(svc: dict) -> dict:
    return {"id": svc["id"], "domain": svc["domain"], "service_name": svc["service_name"], "status": svc["migration_status"],
            "has_notes": bool(svc.get("notes")), "importance_override": svc.get("importance_override"),
            "confirmed": bool(svc.get("confirmed")), "dismissed": bool(svc.get("dismissed")), "emails": svc.get("email_count", 0)}


def build_plan(repo: Repository, client, old: OldNumber | None, service_id: int) -> tuple[dict, list]:
    svc = repo.get_service(service_id)
    if svc is None:
        raise NotFound()
    mailbox_id = svc.get("mailbox_id", 1)
    if mailbox_id != 1:  # messages are re-read through the legacy Gmail provider only; other mailboxes have none yet
        raise MailboxNotSupported()
    evidence = svc["evidence"]
    items, moves = [], []
    counts = {"moves": 0, "stays": 0, "unresolved": 0, "unreadable": 0}
    for e in evidence[:MAX_MESSAGES]:
        item = {"message_id": e["message_id"], "subject": e["subject"], "sent_at": e["sent_at"], "outcome": "stays",
                "to_domain": None, "to_name": None}
        status, payload = _read(client, e["message_id"])
        if status != "ok":
            item["outcome"] = "unreadable"
            counts["unreadable"] += 1
        else:
            sender, how = parse_sender_ex(payload.from_header)
            if sender is None or sender.is_personal:
                # An unresolvable relay: stay conservative. The email is neither moved nor given a guessed service.
                item["outcome"] = "unresolved" if how == "relay_unresolved" else "stays"
                counts["unresolved" if how == "relay_unresolved" else "stays"] += 1
            elif sender.domain == svc["domain"]:
                counts["stays"] += 1
            else:
                finding = analyze_email(payload, old) or dataclasses.replace(
                    _fallback(payload, sender.domain, sender.service_name), meta=build_meta(sender))
                moves.append(finding)
                item.update(outcome="moves", to_domain=finding.domain, to_name=finding.service_name)
                counts["moves"] += 1
        items.append(item)

    by_domain = {s["domain"]: s for s in repo.list_services(include_dismissed=True, mailbox_id=mailbox_id)}  # this mailbox's services only
    targets, conflicts = [], []
    src_decisions = _decisions(svc)
    for domain in dict.fromkeys(f.domain for f in moves):
        name = next(f.service_name for f in moves if f.domain == domain)
        existing = by_domain.get(domain)
        t = {"domain": domain, "service_name": existing["service_name"] if existing else name, "exists": existing is not None,
             "incoming": sum(1 for f in moves if f.domain == domain)}
        if existing:
            t.update(_summary(existing))
            dec = _decisions(existing)
            if dec:
                conflicts.append(f"{t['service_name']} already exists with your own decisions ({', '.join(dec)}). They are kept exactly as they are.")
            if existing["dismissed"]:
                conflicts.append(f"{t['service_name']} was removed from your list. The emails are attached to it, and it stays removed until you restore it.")
        targets.append(t)
    remaining = len(evidence) - len(moves)
    if moves and src_decisions:
        conflicts.append(f"{svc['service_name']} has your own decisions ({', '.join(src_decisions)}). They stay on {svc['service_name']}; "
                         "nothing is copied to the other service, so decide there separately if needed.")
    if moves and remaining > 0:
        conflicts.append(f"{svc['service_name']} keeps {remaining} email{'s' if remaining != 1 else ''} that still belong to it, so it is not hidden.")
    will_hide = bool(moves) and remaining == 0 and not src_decisions and svc["source"] != "manual" and not svc.get("dismissed")
    plan = {
        "service": _summary(svc), "items": items, **counts, "truncated": len(evidence) > MAX_MESSAGES,
        "targets": targets, "conflicts": conflicts,
        "source_after": {"remaining": remaining, "will_hide": will_hide, "has_decisions": bool(src_decisions)},
        "requires_confirmation": bool(moves), "applied": None,
    }
    return plan, moves


def run(repo: Repository, client, old: OldNumber | None, service_id: int, confirm: bool, expect_moves: int | None = None) -> dict:
    plan, moves = build_plan(repo, client, old, service_id)
    if confirm and moves:
        if expect_moves is not None and expect_moves != len(moves):
            raise PlanChanged()
        plan["applied"] = repo.move_findings(service_id, moves)
    return plan
