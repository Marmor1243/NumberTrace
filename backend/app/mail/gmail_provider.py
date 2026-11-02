"""Gmail behind the provider-neutral interface: a thin adapter, no behaviour of its own.

Everything real still happens in the existing code: authentication and token refresh (`GmailSession` supplies the client's
token provider), pagination, retries and rate limiting (`GmailClient`), search semantics (the query string is passed to Gmail
untouched) and MIME parsing (`parse_message`). This class only translates shapes and errors. It does NOT retry, so
the client's backoff is not applied twice, and it never calls anything that changes a mailbox.
"""

from collections.abc import Callable
from typing import TypeVar

from app.gmail.client import GmailApiError, GmailClient
from app.gmail.messages import parse_message
from app.gmail.session import ReauthRequired
from app.mail.types import (GMAIL, ErrorCode, MailboxIdentity, MailboxRef, MailboxStats, MessagePage, MessageRef,
                            MailProvider, NormalizedMessage, ProviderCapabilities, ProviderError)

T = TypeVar("T")

DEFAULT_MAILBOX = MailboxRef(GMAIL, "default")  # the single Gmail mailbox that exists today

# Gmail's own short codes (GmailApiError.code) -> neutral category. The original code is always kept as `provider_code`.
_CODE_MAP = {
    "unauthorized": ErrorCode.AUTH_REQUIRED,
    "insufficient_permissions": ErrorCode.INSUFFICIENT_PERMISSIONS,
    "forbidden": ErrorCode.FORBIDDEN,
    "gmail_api_disabled": ErrorCode.FORBIDDEN,  # not a login problem: the API is switched off for the Google project
    "rate_limited": ErrorCode.RATE_LIMITED,
    "gmail_unavailable": ErrorCode.UNAVAILABLE,
    "network_error": ErrorCode.NETWORK,
    "not_found": ErrorCode.NOT_FOUND,
    "invalid_request": ErrorCode.INVALID_REQUEST,
}


def map_error(exc: Exception) -> ProviderError:
    """Translate what the existing Gmail stack raises. Lossless for GmailApiError: code, HTTP status and reason survive."""
    if isinstance(exc, GmailApiError):
        return ProviderError(_CODE_MAP.get(exc.code, ErrorCode.UNKNOWN), exc.code, exc.status, exc.reason)
    if isinstance(exc, ReauthRequired):
        return ProviderError(ErrorCode.AUTH_REQUIRED, "reauth_required")
    # Anything else (including an OAuthError from a failed token refresh, which the application has always reported as an
    # internal error) is deliberately NOT translated: a bug must never look like a provider condition.
    raise exc


REAUTH_CODE = "reauth_required"


def gmail_code(err: ProviderError) -> str:
    """The error code the application has always used for this failure (e.g. "gmail_unavailable"): exactly the code the
    Gmail client raised, so scan failure messages and stored failure codes stay what they were."""
    return err.provider_code or err.code.value


def is_reauth_required(err: ProviderError) -> bool:
    return err.provider_code == REAUTH_CODE


def error_from_gmail_code(code: str, status: int | None = None, reason: str | None = None) -> ProviderError:
    """Rebuilds a ProviderError from a stored/legacy Gmail code (the scan engine passes failure codes around as text)."""
    if code == REAUTH_CODE:
        return ProviderError(ErrorCode.AUTH_REQUIRED, REAUTH_CODE)
    return map_error(GmailApiError(code, status, reason))


def ensure_provider(source) -> "MailProvider":
    """A MailProvider as is; a bare Gmail client (the production client or a test double with the same methods) is wrapped.
    This keeps every existing caller and test working while the engine itself only knows the provider interface."""
    return source if isinstance(source, MailProvider) else GmailProvider(source)


def _guarded(call: Callable[[], T]) -> T:
    try:
        return call()
    except (GmailApiError, ReauthRequired) as exc:
        raise map_error(exc) from exc


class GmailProvider:
    id = GMAIL
    capabilities = ProviderCapabilities(
        server_side_search=True, headers_only_fetch=True, mailbox_total=True, result_estimate=True,
        stable_message_ids=True, max_page_size=500,
    )

    def __init__(self, client: GmailClient, mailbox: MailboxRef = DEFAULT_MAILBOX) -> None:
        if mailbox.provider != GMAIL:
            raise ValueError("a Gmail provider needs a Gmail mailbox reference")
        self._client = client
        self.mailbox = mailbox

    def identity(self) -> MailboxIdentity:
        profile = _guarded(self._client.profile)
        address = profile.get("emailAddress")
        return MailboxIdentity(self.mailbox, address if isinstance(address, str) and address else None)

    def stats(self) -> MailboxStats | None:
        total = _guarded(self._client.profile).get("messagesTotal")
        return MailboxStats(total if isinstance(total, int) else None)

    def list(self, query: str, cursor: str | None = None, limit: int = 500) -> MessagePage:
        page = _guarded(lambda: self._client.list_page(query, cursor, min(max(limit, 1), self.capabilities.max_page_size)))
        return MessagePage(tuple(MessageRef(self.mailbox, i) for i in page.ids), page.next_token, page.estimate)

    def fetch_headers(self, ref: MessageRef) -> NormalizedMessage:
        self._own(ref)
        return self._normalize(ref, _guarded(lambda: self._client.get_message_metadata(ref.native_id)), "headers")

    def fetch_full(self, ref: MessageRef) -> NormalizedMessage:
        self._own(ref)
        return self._normalize(ref, _guarded(lambda: self._client.get_message(ref.native_id)), "full")

    # --- internals -----------------------------------------------------------------------------------------------
    def _own(self, ref: MessageRef) -> None:
        if ref.mailbox != self.mailbox:  # a reference from another mailbox must never be answered with this one's mail
            raise ValueError("message reference belongs to a different mailbox")

    @staticmethod
    def _normalize(ref: MessageRef, resource: dict, level) -> NormalizedMessage:
        record = parse_message(resource)  # the existing parser, unchanged: this is the analyzer's input
        if record.message_id != ref.native_id:  # identity must round-trip exactly
            raise ProviderError(ErrorCode.UNKNOWN, "id_mismatch")
        return NormalizedMessage(ref, record, level)
