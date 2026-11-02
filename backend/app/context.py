import threading
from dataclasses import dataclass, field

import httpx
from fastapi import Request

from app.config import Settings
from app.gmail import oauth
from app.gmail.client import GmailClient, RateLimiter
from app.gmail.session import GmailSession
from app.gmail.tokens import TokenStore
from app.mail import MailProvider
from app.mail.gmail_provider import ensure_provider
from app.mail.mailboxes import MailboxRegistry
from app.phone.store import PhoneStore
from app.services.reanalysis import ReanalysisJobs
from app.services.repository import Repository


@dataclass
class AppContext:
    settings: Settings
    http: httpx.Client
    repo: Repository
    tokens: TokenStore
    phone: PhoneStore
    pending: oauth.PendingAuthorizations
    session: GmailSession
    scan_controls: dict[int, threading.Event] = field(default_factory=dict)
    reanalysis: ReanalysisJobs = field(default_factory=ReanalysisJobs)
    reanalysis_retry_pause: float = 3.0  # seconds before the single retry round (tests set 0)

    def reconcile_scans(self) -> list[int]:
        """Scans recorded as running that have no worker (this process's workers are in `scan_controls`) are failed."""
        return self.repo.fail_interrupted_scans(active_ids=set(self.scan_controls))

    def oauth_config(self) -> oauth.OAuthClientConfig:
        return oauth.load_client_config(self.settings.google_client_secrets_file)

    def gmail_client(self, token_provider=None, **kwargs) -> GmailClient:
        return GmailClient(self.http, token_provider or self.session.access_token, **kwargs)

    def scan_client(self) -> GmailClient:
        """Client for long scans: shares one rate limiter across worker threads (~25 requests/s)."""
        return self.gmail_client(limiter=RateLimiter(per_second=25))

    def mailbox_registry(self) -> MailboxRegistry:
        """Read-only view of the configured mailboxes (today: the existing Gmail connection). No network, no secrets."""
        return MailboxRegistry.for_tokens(self.tokens)

    def mail_provider(self, token_provider=None, **kwargs) -> MailProvider:
        """The active mailbox behind the provider-independent interface (today: the single Gmail mailbox)."""
        return ensure_provider(self.gmail_client(token_provider, **kwargs))

    def scan_provider(self) -> MailProvider:
        """Like `scan_client`, for long scans and re-reads: one shared rate limiter across worker threads."""
        return ensure_provider(self.scan_client())


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx
