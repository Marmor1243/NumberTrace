from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app import __version__
from app.api.scans import MESSAGE_LIMIT_KEY, SAMPLE_SIZE_KEY, message_limit, sample_size, scan_view
from app.context import AppContext, get_ctx
from app.gmail import oauth
from app.services.views import build_summary

router = APIRouter(prefix="/api", tags=["system"])

COVERAGE = {
    "included": ["Inbox", "Archived mail (All Mail)", "Any label", "Promotions/Updates tabs (deep scan)"],
    "excluded": ["Spam", "Trash", "Drafts", "Chats", "Messages you sent yourself"],
}


@router.get("/health")
def health(ctx: AppContext = Depends(get_ctx)):
    # `version` is the application release; `schema_version` is the SQLite migration level (they change independently).
    return {"status": "ok", "version": __version__, "schema_version": ctx.repo.schema_version()}


class SettingsUpdate(BaseModel):
    scan_sample_size: int | None = Field(None, ge=5, le=50)
    message_limit: int | None = Field(None, ge=100, le=200_000)


def _settings_payload(ctx: AppContext) -> dict:
    return {
        "scan_sample_size": sample_size(ctx),
        "scan_max_messages": ctx.settings.scan_max_messages,
        "message_limit": message_limit(ctx),
        "token_protection": ctx.tokens.protector.name,
        "redirect_uri": ctx.settings.redirect_uri,
        "data_dir": str(ctx.settings.data_dir),
        "coverage": COVERAGE,
    }


@router.get("/settings")
def get_settings(ctx: AppContext = Depends(get_ctx)):
    return _settings_payload(ctx)


@router.put("/settings")
def update_settings(body: SettingsUpdate, ctx: AppContext = Depends(get_ctx)):
    if body.scan_sample_size is not None:
        ctx.repo.set_setting(SAMPLE_SIZE_KEY, str(min(body.scan_sample_size, ctx.settings.scan_max_messages)))
    if body.message_limit is not None:
        ctx.repo.set_setting(MESSAGE_LIMIT_KEY, str(body.message_limit))
    return _settings_payload(ctx)


@router.get("/summary")
def summary(ctx: AppContext = Depends(get_ctx)):
    """Everything the dashboard needs, including the single most useful next step."""
    stats = build_summary(ctx.repo.list_services(include_dismissed=True))
    creds = ctx.tokens.load()
    connected = creds is not None and not creds.needs_reauth
    phone_configured = ctx.phone.load().old_e164 is not None
    ctx.reconcile_scans()
    scans = ctx.repo.list_scans(limit=1)
    last = scans[0] if scans else None
    has_scan = any(s["status"] in ("completed", "cancelled") for s in ctx.repo.list_scans(limit=50))

    if not phone_configured:
        action = "setup_phone"
    elif not connected:
        action = "connect_gmail"
    elif not has_scan:
        action = "run_scan"
    elif stats["queue"]["remaining"] > 0:
        action = "continue_migration"
    else:
        action = "all_done"
    return {**stats, "phone_configured": phone_configured, "gmail_connected": connected,
            "last_scan": scan_view(last), "next_action": action}


@router.delete("/data")
def delete_scan_results(ctx: AppContext = Depends(get_ctx)):
    """Deletes scans, findings and the cache. Accounts you reviewed or added yourself are kept."""
    return ctx.repo.delete_scan_results()


@router.delete("/data/all")
def delete_everything(ctx: AppContext = Depends(get_ctx)):
    """Deletes ALL local data: database content, phone numbers, and Gmail tokens (revoked at Google first)."""
    creds = ctx.tokens.load()
    revoked = oauth.revoke_token(ctx.http, creds.refresh_token) if creds else False
    tokens_deleted = ctx.tokens.delete()
    phone_deleted = ctx.phone.delete()
    ctx.repo.delete_everything()
    return {"deleted": True, "local_tokens_deleted": tokens_deleted, "revoked_at_google": revoked,
            "phone_deleted": phone_deleted}
