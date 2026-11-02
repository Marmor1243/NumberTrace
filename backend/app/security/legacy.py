"""Read-only view of the Gmail credentials that already exist (the single `tokens.bin`), behind the `SecretReader` interface.

This is an adapter, not a migration. Nothing is copied, moved, re-encrypted or deleted: the existing `TokenStore` keeps owning the
file, the OAuth flow keeps writing it, and the Gmail routes keep working untouched. The adapter only lets newer code ask "is there a
credential for this mailbox, and can it be read?" through the neutral interface. It cannot write or delete (it deliberately has no
`put` or `delete`), so a bug elsewhere cannot damage the user's Gmail connection through it.
"""

import json
from dataclasses import asdict

from app.gmail.tokens import TokenStore
from app.security.secret_store import SecretRef, SecretStatus, SecretUnreadable

GMAIL = "gmail"
LEGACY_MAILBOX_ID = "default"  # the stable, opaque id of the one Gmail connection that exists today (same as M1's DEFAULT_MAILBOX)
LEGACY_REF = SecretRef(GMAIL, LEGACY_MAILBOX_ID)


class LegacyGmailSecretReader:
    def __init__(self, store: TokenStore) -> None:
        self._store = store

    @property
    def backend(self) -> dict:
        p = self._store.protector
        return {"backend": p.name, "encrypted": bool(getattr(p, "encrypted", False)), "available": True}

    def _owns(self, ref: SecretRef) -> bool:
        return ref == LEGACY_REF

    def get(self, ref: SecretRef) -> bytes | None:
        """The stored Gmail credentials as JSON bytes (the same fields `StoredCredentials` has), or None if never connected."""
        if not self._owns(ref) or not self._store.path.exists():
            return None
        creds = self._store.load()
        if creds is None:  # a file is there but cannot be decrypted or parsed (e.g. copied from another Windows user)
            raise SecretUnreadable()
        return json.dumps(asdict(creds)).encode("utf-8")

    def status(self, ref: SecretRef) -> SecretStatus:
        if not self._owns(ref) or not self._store.path.exists():
            return SecretStatus.MISSING
        return SecretStatus.AVAILABLE if self._store.load() is not None else SecretStatus.UNREADABLE
