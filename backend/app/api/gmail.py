import time
from datetime import UTC, datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse

from app.context import AppContext, get_ctx
from app.gmail import oauth
from app.gmail.client import GmailApiError
from app.gmail.session import ReauthRequired
from app.gmail.tokens import StoredCredentials

router = APIRouter(prefix="/api/gmail", tags=["gmail"])

_OAUTH_ERROR_HELP = {
    "client_secrets_missing": "Google OAuth client file not found.",
    "client_secrets_invalid": "The Google OAuth client file is invalid.",
    "client_secrets_wrong_type": 'The OAuth client must be of type "Desktop app".',
}


@router.get("/status")
def status(ctx: AppContext = Depends(get_ctx)):
    config_error = None
    try:
        ctx.oauth_config()
    except oauth.OAuthError as exc:
        config_error = {"code": exc.code, "message": _OAUTH_ERROR_HELP.get(exc.code, str(exc))}
    creds = ctx.tokens.load()
    return {
        "oauth_configured": config_error is None,
        "config_error": config_error,
        "connected": creds is not None and not creds.needs_reauth,
        "needs_reauth": bool(creds and creds.needs_reauth),
        "email": creds.email if creds else None,
        "connected_at": creds.connected_at if creds else None,
        "scope": oauth.GMAIL_READONLY_SCOPE,
        "token_protection": ctx.tokens.protector.name,
        "redirect_uri": ctx.settings.redirect_uri,
    }


@router.post("/authorize")
def authorize(ctx: AppContext = Depends(get_ctx)):
    try:
        cfg = ctx.oauth_config()
    except oauth.OAuthError as exc:
        raise HTTPException(400, {"code": exc.code, "message": _OAUTH_ERROR_HELP.get(exc.code, str(exc))})
    state, verifier = ctx.pending.create()
    url = oauth.build_authorization_url(cfg, ctx.settings.redirect_uri, state, verifier)
    return {"authorization_url": url}


def _back_to_app(ctx: AppContext, **params: str) -> RedirectResponse:
    return RedirectResponse(f"{ctx.settings.frontend_url}/gmail?{urlencode(params)}", status_code=303)


@router.get("/callback", include_in_schema=False)
def callback(
    code: str | None = Query(None, max_length=2048),
    state: str | None = Query(None, max_length=256),
    error: str | None = Query(None, max_length=100),
    ctx: AppContext = Depends(get_ctx),
):
    """Loopback redirect target. The state is consumed first so it can never be replayed."""
    verifier = ctx.pending.consume(state)
    if verifier is None:
        return _back_to_app(ctx, connect="error", reason="invalid_state")
    if error:
        return _back_to_app(ctx, connect="error", reason="access_denied" if error == "access_denied" else "oauth_error")
    if not code:
        return _back_to_app(ctx, connect="error", reason="missing_code")

    try:
        tokens = oauth.exchange_code(ctx.http, ctx.oauth_config(), code, verifier, ctx.settings.redirect_uri)
        access_token = tokens["access_token"]
        profile = ctx.gmail_client(lambda force_refresh=False: access_token).profile()
        email = profile.get("emailAddress")
        if not isinstance(email, str) or not email:
            raise GmailApiError("gmail_api_error")
    except oauth.OAuthError as exc:
        return _back_to_app(ctx, connect="error", reason=exc.code)
    except GmailApiError as exc:
        return _back_to_app(ctx, connect="error", reason=exc.code)

    ctx.tokens.save(
        StoredCredentials(
            email=email,
            access_token=access_token,
            refresh_token=tokens["refresh_token"],
            expires_at=time.time() + int(tokens.get("expires_in", 3600)),
            scope=tokens.get("scope", ""),
            connected_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
    )
    return _back_to_app(ctx, connect="success")


@router.get("/verify")
def verify(ctx: AppContext = Depends(get_ctx)):
    """Live check that the Gmail API answers with the stored credentials."""
    try:
        profile = ctx.gmail_client().profile()
    except ReauthRequired:
        return {"ok": False, "code": "reauth_required"}
    except (GmailApiError, oauth.OAuthError) as exc:
        return {"ok": False, "code": exc.code}
    return {
        "ok": True,
        "email": profile.get("emailAddress"),
        "messages_total": profile.get("messagesTotal"),
    }


@router.post("/disconnect")
def disconnect(ctx: AppContext = Depends(get_ctx)):
    creds = ctx.tokens.load()
    revoked = oauth.revoke_token(ctx.http, creds.refresh_token) if creds else False
    deleted = ctx.tokens.delete()
    return {"disconnected": True, "local_tokens_deleted": deleted, "revoked_at_google": revoked}
