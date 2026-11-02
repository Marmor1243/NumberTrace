from fastapi import APIRouter, Depends

from app.context import AppContext, get_ctx
from app.security.secret_store import default_secret_protector, describe_protector

router = APIRouter(prefix="/api", tags=["mailboxes"])


@router.get("/mailboxes")
def list_mailboxes(ctx: AppContext = Depends(get_ctx)):
    """Which mailboxes are configured, as safe metadata only: no tokens, no credential locations, no network requests.
    Read-only by design: connecting and disconnecting stay in the existing /api/gmail/* routes. An empty list means nothing is
    configured; `state` says exactly what is known (it is never guessed): stored credentials are not verified against the provider."""
    return {
        "mailboxes": [m.to_public() for m in ctx.mailbox_registry().list()],
        # What the neutral secret store (for future mailboxes) can use on this computer. Not the Gmail token file.
        "secret_storage": describe_protector(default_secret_protector()),
    }
