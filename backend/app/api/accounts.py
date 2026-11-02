import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.analysis.domains import registrable_domain, service_name_for
from app.context import AppContext, get_ctx
from app.services import registry
from app.services.views import account_view, build_summary, group_key, queue

router = APIRouter(prefix="/api", tags=["accounts"])

MigrationStatus = Literal["not_reviewed", "needs_update", "updated", "not_linked", "unable_to_verify", "no_longer_used"]


class NewAccount(BaseModel):
    domain: str = Field(max_length=253)
    service_name: str | None = Field(None, max_length=80)


Verdict = Literal["relevant", "not_relevant", "incorrect", "unsure"]
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


class FeedbackBody(BaseModel):
    verdict: Verdict


Importance = Literal["critical", "high", "medium", "low"]


class AccountPatch(BaseModel):
    migration_status: MigrationStatus | None = None
    notes: str | None = Field(None, max_length=2000)
    # "auto" removes your override. Omit the field to leave it alone.
    importance: Importance | Literal["auto"] | None = None
    confirmed: bool | None = None  # "this is my account" / back to "just a discovered service"
    # Apply the new status AND/OR priority to the same vendor's other rows (paypal.de for paypal.com) that still hold the
    # previous value. A row you decided on separately is never overwritten; it is reported back instead.
    apply_to_group: bool = False


def _email(ctx: AppContext) -> str | None:
    creds = ctx.tokens.load()
    return creds.email if creds else None


def _not_found() -> HTTPException:
    return HTTPException(404, {"code": "not_found", "message": "Account not found."})


@router.get("/accounts")
def list_accounts(include_dismissed: bool = False, ctx: AppContext = Depends(get_ctx)):
    email = _email(ctx)
    everything = ctx.repo.list_services(include_dismissed=True)
    visible = [s for s in everything if include_dismissed or not s["dismissed"]]
    summary = build_summary(everything)  # annotates every service with its priority
    for position, s in enumerate(queue(everything), start=1):
        s["queue_position"] = position
    return {
        "summary": summary,
        "removed_count": sum(1 for s in everything if s["dismissed"]),
        "accounts": [account_view(s, email) for s in visible],
    }


@router.get("/guides")
def list_guides():
    """Static, local migration guidance. Unverified guides carry no links (enforced when the data loads)."""
    return registry.all_guides()


@router.post("/accounts", status_code=201)
def add_account(body: NewAccount, ctx: AppContext = Depends(get_ctx)):
    domain = registrable_domain(body.domain.strip().lower().removeprefix("www."))
    if domain is None:
        raise HTTPException(422, {"code": "invalid_domain", "message": "Enter a website domain such as example.com."})
    name = (body.service_name or "").strip() or service_name_for(domain)
    service_id, _ = ctx.repo.add_manual_service(domain, name)
    return account_view(ctx.repo.get_service(service_id), _email(ctx))


class UndoStep(BaseModel):
    id: int
    expect: MigrationStatus  # what the row must still be (the status the quick action set)
    restore: MigrationStatus  # the status it had before


class UndoBody(BaseModel):
    steps: list[UndoStep] = Field(min_length=1, max_length=50)


@router.post("/accounts/undo-status")
def undo_status(body: UndoBody, ctx: AppContext = Depends(get_ctx)):
    """Undo for the quick "not linked" action: atomic and idempotent. Rows changed since (any other status) are reported as
    conflicts and never overwritten; rows already restored by an earlier, interrupted attempt count as `already`."""
    return ctx.repo.restore_statuses([(s.id, s.expect, s.restore) for s in body.steps])


@router.patch("/accounts/{service_id}")
def patch_account(service_id: int, body: AccountPatch, ctx: AppContext = Depends(get_ctx)):
    fields = body.model_fields_set
    kwargs: dict = {}
    if "importance" in fields and body.importance is not None:
        kwargs["importance_override"] = None if body.importance == "auto" else body.importance
    before = ctx.repo.get_service(service_id)
    if before is None:
        raise _not_found()
    previous = before["migration_status"]
    if not ctx.repo.update_service(service_id, body.migration_status, body.notes, confirmed=body.confirmed, **kwargs):
        raise _not_found()
    skipped: list[dict] = []
    if body.apply_to_group:
        # Same vendor, same decision: only rows that still carry the value this one just left are changed, so a row
        # you decided on separately is never overwritten.
        mine = group_key(before)
        siblings = [o for o in ctx.repo.list_services() if o["id"] != service_id and group_key(o) == mine]
        if body.migration_status is not None and body.migration_status != previous:
            for other in siblings:
                if other["migration_status"] == previous:
                    ctx.repo.update_service(other["id"], body.migration_status)
        if "importance_override" in kwargs and kwargs["importance_override"] != before.get("importance_override"):
            for other in siblings:
                if other.get("importance_override") == before.get("importance_override"):
                    ctx.repo.update_service(other["id"], importance_override=kwargs["importance_override"])
                elif other.get("importance_override") != kwargs["importance_override"]:
                    skipped.append({"id": other["id"], "domain": other["domain"], "importance": other["importance_override"]})
    view = account_view(ctx.repo.get_service(service_id), _email(ctx))
    view["group_skipped"] = skipped  # rows of the same vendor that keep their own, different priority
    return view


class AttributionBody(BaseModel):
    confirm: bool = False  # false: only show what would change. true: apply it.
    expect_moves: int | None = Field(None, ge=0, le=1000)  # the number the user confirmed; a different result is refused


@router.post("/accounts/{service_id}/attribution")
def check_attribution(service_id: int, body: AttributionBody | None = None, ctx: AppContext = Depends(get_ctx)):
    """Re-reads only the Gmail messages behind this service's findings (read-only, no scan) and checks which service each
    really came from. Without `confirm` nothing is changed; with it, the confirmed plan is applied in one transaction."""
    from app.services import reattribution  # local: keeps API import order simple

    body = body or AttributionBody()
    if ctx.repo.get_service(service_id) is None:
        raise _not_found()
    creds = ctx.tokens.load()
    if creds is None or creds.needs_reauth:
        raise HTTPException(409, {"code": "not_connected", "message": "Connect Gmail before checking this service."})
    ctx.reconcile_scans()
    if ctx.repo.running_scan_id() is not None:
        raise HTTPException(409, {"code": "scan_running", "message": "Wait for the running scan to finish first."})
    running = ctx.reanalysis.current()
    if running is not None and running.status == "running":
        raise HTTPException(409, {"code": "reanalysis_running", "message": "A re-analysis is running. Try again when it is done."})
    try:
        return reattribution.run(ctx.repo, ctx.scan_provider(), ctx.phone.load().old_number(), service_id, body.confirm, body.expect_moves)
    except reattribution.NotFound:
        raise _not_found() from None
    except reattribution.PlanChanged:
        raise HTTPException(409, {"code": "plan_changed", "message": "The result changed since you looked at it. Check again."}) from None
    except reattribution.MailboxNotSupported:
        raise HTTPException(409, {"code": "mailbox_not_supported", "message": "This mailbox cannot be checked yet."}) from None


@router.delete("/accounts/{service_id}")
def remove_account(service_id: int, ctx: AppContext = Depends(get_ctx)):
    result = ctx.repo.remove_service(service_id)
    if result is None:
        raise _not_found()
    return {"result": result}


@router.post("/accounts/{service_id}/restore")
def restore_account(service_id: int, ctx: AppContext = Depends(get_ctx)):
    if not ctx.repo.restore_service(service_id):
        raise _not_found()
    return account_view(ctx.repo.get_service(service_id), _email(ctx))


@router.put("/findings/{message_id}/feedback")
def set_feedback(message_id: str, body: FeedbackBody, ctx: AppContext = Depends(get_ctx)):
    """Stored locally only. It changes how this finding is ranked for you; it is never used to train anything."""
    service_id = ctx.repo.finding_service_id(message_id) if _MESSAGE_ID.match(message_id) else None
    if service_id is None:
        raise HTTPException(404, {"code": "not_found", "message": "Finding not found."})
    ctx.repo.set_feedback(message_id, body.verdict)
    return account_view(ctx.repo.get_service(service_id), _email(ctx))


@router.delete("/findings/{message_id}/feedback")
def clear_feedback(message_id: str, ctx: AppContext = Depends(get_ctx)):
    service_id = ctx.repo.finding_service_id(message_id) if _MESSAGE_ID.match(message_id) else None
    if service_id is None:
        raise HTTPException(404, {"code": "not_found", "message": "Finding not found."})
    ctx.repo.clear_feedback(message_id)
    return account_view(ctx.repo.get_service(service_id), _email(ctx))
