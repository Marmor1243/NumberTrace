"""Provider-independent, read-only mail interface (NumberTrace 1.0, milestone M1).

Nothing in the application uses this package yet: the scan engine, re-analysis and re-attribution still talk to the Gmail
client directly. It exists so a second provider (Microsoft Graph, IMAP) can be added behind one small contract, and so that
contract can be tested on its own first.

Design rules:
  * Read-only. There is no method that sends, moves, labels or deletes mail.
  * The analyzer keeps consuming `EmailRecord`. A provider hands it over unchanged inside `NormalizedMessage`.
  * A message is identified by provider + mailbox + the provider's own id (`MessageRef`). Two messages from the same service
    are never assumed to belong to the same account, and `native_id` is exactly the id the database stores today.
  * Errors are provider-neutral (`ProviderError`) but keep the original provider code, so nothing useful is lost.
  * No credentials, tokens or message content appear in any error text or `repr`.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable

from app.analysis.models import EmailRecord

GMAIL = "gmail"


# --- identity ------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MailboxRef:
    """Which mailbox. `mailbox_id` is an opaque, app-assigned string that is stable for the life of a connection
    (never an email address: addresses change and have aliases)."""

    provider: str
    mailbox_id: str


@dataclass(frozen=True)
class MailboxIdentity:
    ref: MailboxRef
    address: str | None  # display only; never used as a key


@dataclass(frozen=True)
class MessageRef:
    """One message in one mailbox. `native_id` is the provider's own id, untouched (for Gmail: the id stored in the
    database today). Equality and hashing include the mailbox, so the same native id in two mailboxes never collides."""

    mailbox: MailboxRef
    native_id: str

    @property
    def qualified(self) -> str:
        """Globally unambiguous text form. Not what the database stores today; reserved for a later milestone."""
        return f"{self.mailbox.provider}:{self.mailbox.mailbox_id}:{self.native_id}"


# --- capabilities --------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ProviderCapabilities:
    server_side_search: bool  # `list(query=...)` is filtered by the provider (otherwise only "" is meaningful)
    headers_only_fetch: bool  # `fetch_headers` is cheaper than `fetch_full`
    mailbox_total: bool  # `stats()` can report a total
    result_estimate: bool  # list pages carry a rough result estimate (never a count)
    stable_message_ids: bool  # ids survive moves between folders/labels
    max_page_size: int


@dataclass(frozen=True)
class MailboxStats:
    messages_total: int | None


# --- listing and messages --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MessagePage:
    refs: tuple[MessageRef, ...]
    next_cursor: str | None  # opaque; pass it back unchanged
    estimate: int | None  # a guess, never a count (Gmail: resultSizeEstimate)


FetchLevel = Literal["headers", "full"]


@dataclass(frozen=True)
class NormalizedMessage:
    """A message as the rest of NumberTrace sees it. `record` is the analyzer's existing input, unchanged: for Gmail it is
    exactly what `parse_message` returns today. Kept in memory only, like `EmailRecord` itself."""

    ref: MessageRef
    record: EmailRecord
    level: FetchLevel


# --- errors ----------------------------------------------------------------------------------------------------------
class ErrorCode(StrEnum):
    AUTH_REQUIRED = "auth_required"  # not connected, expired or revoked: reconnecting is the fix
    INSUFFICIENT_PERMISSIONS = "insufficient_permissions"  # connected, but the read permission is missing
    FORBIDDEN = "forbidden"  # the provider refused the request (including a disabled API)
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"  # temporary provider-side failure
    NETWORK = "network"  # could not reach the provider
    NOT_FOUND = "not_found"  # the message no longer exists
    INVALID_REQUEST = "invalid_request"  # our request was rejected (a bug on our side)
    UNKNOWN = "unknown"


_FATAL = {ErrorCode.AUTH_REQUIRED, ErrorCode.INSUFFICIENT_PERMISSIONS, ErrorCode.FORBIDDEN}
_RETRYABLE = {ErrorCode.RATE_LIMITED, ErrorCode.UNAVAILABLE, ErrorCode.NETWORK}


class ProviderError(Exception):
    """`code` is the neutral category. `provider_code` is the provider's own short identifier exactly as before (for Gmail,
    e.g. "gmail_api_disabled"), `status` the HTTP status and `reason` the provider's machine-readable reason. All three are
    safe diagnostics: never tokens, URLs or message content. `str(error)` is just the neutral code."""

    def __init__(self, code: ErrorCode, provider_code: str | None = None, status: int | None = None,
                 reason: str | None = None) -> None:
        super().__init__(code.value)
        self.code = code
        self.provider_code = provider_code
        self.status = status
        self.reason = reason

    @property
    def retryable(self) -> bool:
        """Transient: trying again later can succeed. (Retries with backoff already happen inside the provider's client.)"""
        return self.code in _RETRYABLE

    @property
    def fatal(self) -> bool:
        """Would fail every further request of the same scan until the user acts (reconnect, grant permission)."""
        return self.code in _FATAL


# --- the contract -----------------------------------------------------------------------------------------------------
@runtime_checkable
class MailProvider(Protocol):
    """A read-only mailbox. Every method raises `ProviderError` (and nothing provider-specific) for provider failures."""

    id: str
    mailbox: MailboxRef
    capabilities: ProviderCapabilities

    def identity(self) -> MailboxIdentity: ...

    def stats(self) -> MailboxStats | None: ...

    def list(self, query: str, cursor: str | None = None, limit: int = 500) -> MessagePage:
        """One page of message references. `query` is in the provider's own search language ("" = everything in scope);
        a neutral search description is a later milestone. Pass `next_cursor` back to continue."""
        ...

    def fetch_headers(self, ref: MessageRef) -> NormalizedMessage: ...

    def fetch_full(self, ref: MessageRef) -> NormalizedMessage: ...


def iter_pages(provider: MailProvider, query: str, limit: int = 500) -> Iterator[MessagePage]:
    """Follows `next_cursor` to the last page. Convenience for callers and tests; the scan engine keeps its own loop."""
    cursor: str | None = None
    while True:
        page = provider.list(query, cursor, limit)
        yield page
        cursor = page.next_cursor
        if not cursor:
            return
