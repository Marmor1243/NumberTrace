"""Configured mailboxes: who is connected, never the credentials (NumberTrace 1.0, milestone M3).

A mailbox is described by non-secret metadata only. Its identity (`MailboxRef`: provider + an opaque, app-assigned id) is separate
from its credentials (a `SecretRef` with the same provider and id) and from its display address, which is just a label: an email
address can change, be an alias, or be shared by two accounts at one provider, so it is never used as a key.

Today exactly one mailbox can exist: the Gmail connection from earlier versions, read through the read-only adapter over its
existing token file. Nothing here discovers, creates or connects mailboxes, and nothing here talks to the network: "connected"
means "credentials are stored and readable on this computer". Whether Google still accepts them is only known when they are used.

Future-mailbox safety (design rules for later milestones, not behaviour today):
  * every mailbox gets its own credentials (its own `SecretRef`); nothing is shared;
  * two mailboxes never share service statuses, migration decisions or vendor groups unless the user explicitly links them.
"""

import dataclasses
import json
from dataclasses import dataclass
from enum import StrEnum

from app.gmail.tokens import TokenStore
from app.mail.gmail_provider import GmailProvider
from app.mail.types import MailboxRef, ProviderCapabilities
from app.security.legacy import GMAIL, LEGACY_MAILBOX_ID, LEGACY_REF, LegacyGmailSecretReader
from app.security.secret_store import SecretReader, SecretRef, SecretStatus, SecretStoreUnavailable, SecretUnreadable


class ConnectionState(StrEnum):
    CONNECTED = "connected"  # credentials are stored and readable (not verified against the provider)
    NEEDS_REAUTH = "needs_reauth"  # the provider rejected the grant earlier: the user has to reconnect
    CREDENTIALS_UNREADABLE = "credentials_unreadable"  # something is stored but cannot be used on this computer
    STORAGE_UNAVAILABLE = "storage_unavailable"  # this platform has no usable secure storage
    NOT_CONNECTED = "not_connected"


@dataclass(frozen=True)
class MailboxInfo:
    ref: MailboxRef
    display_address: str | None  # a label only
    state: ConnectionState
    capabilities: ProviderCapabilities
    credential_storage: dict  # {"backend", "encrypted", "available"}: how the credentials are protected, never where
    legacy: bool  # true for the connection created by earlier versions

    def to_public(self) -> dict:
        """The ONLY serialisation used by the API: an explicit whitelist, so nothing else can leak by accident."""
        return {
            "provider": self.ref.provider,
            "mailbox_id": self.ref.mailbox_id,
            "display_address": self.display_address,
            "address_is_identity": False,
            "state": self.state.value,
            "legacy": self.legacy,
            "capabilities": dataclasses.asdict(self.capabilities),
            "credential_storage": dict(self.credential_storage),
        }


class MailboxRegistry:
    """Read-only. Built from the credential readers that exist; today a single reader for the legacy Gmail connection."""

    def __init__(self, gmail_reader: SecretReader, gmail_storage: dict) -> None:
        self._gmail = gmail_reader
        self._gmail_storage = gmail_storage

    @classmethod
    def for_tokens(cls, tokens: TokenStore) -> "MailboxRegistry":
        reader = LegacyGmailSecretReader(tokens)
        return cls(reader, reader.backend)

    def _gmail_info(self) -> MailboxInfo | None:
        ref = LEGACY_REF
        try:
            status = self._gmail.status(ref)
        except SecretStoreUnavailable:
            status = SecretStatus.UNAVAILABLE
        address, state = None, ConnectionState.NOT_CONNECTED
        if status is SecretStatus.AVAILABLE:
            try:
                data = json.loads(self._gmail.get(ref) or b"{}")  # held in memory only to read two non-secret fields
                address = data.get("email") if isinstance(data.get("email"), str) and data.get("email") else None
                state = ConnectionState.NEEDS_REAUTH if data.get("needs_reauth") else ConnectionState.CONNECTED
            except (SecretUnreadable, SecretStoreUnavailable, ValueError, AttributeError):
                state = ConnectionState.CREDENTIALS_UNREADABLE
        elif status is SecretStatus.UNREADABLE:
            state = ConnectionState.CREDENTIALS_UNREADABLE
        elif status is SecretStatus.UNAVAILABLE:
            state = ConnectionState.STORAGE_UNAVAILABLE
        if state is ConnectionState.NOT_CONNECTED:
            return None  # nothing is configured: the list stays empty rather than inventing a mailbox
        return MailboxInfo(MailboxRef(GMAIL, LEGACY_MAILBOX_ID), address, state, GmailProvider.capabilities, self._gmail_storage, True)

    def list(self) -> list[MailboxInfo]:
        info = self._gmail_info()
        return [info] if info else []

    def get(self, ref: MailboxRef) -> MailboxInfo | None:
        return next((m for m in self.list() if m.ref == ref), None)
