"""Provider-neutral storage for mailbox credentials (NumberTrace 1.0, milestone M3).

What this is: a small interface (`SecretStore`) plus one real implementation, `FileSecretStore`, that keeps one encrypted file per
secret. Secrets are separated by `SecretRef` = provider + mailbox id + name, never by an email address.

What it is NOT (yet): used by the Gmail flow. Existing Gmail tokens stay exactly where and how they are (see
`app.security.legacy`); this store is the foundation for credentials of mailboxes that do not exist yet.

Security rules, enforced here and covered by tests:
  * Nothing is ever stored in plaintext. The store refuses a protector that does not encrypt, and where no real encryption is
    available it reports `unavailable` and refuses to store anything. There is no silent fallback.
  * "Missing" (no such secret), "unreadable" (a file exists but cannot be decrypted or does not belong to this reference) and
    "unavailable" (the platform has no usable encryption) are three different outcomes.
  * Each blob carries its own provider/mailbox/name inside the ciphertext, so a file copied onto another mailbox's path is
    rejected instead of being used as that mailbox's credentials.
  * Exceptions and reprs never contain secret material; error text is a short code.

Platforms. Implemented: Windows (DPAPI, bound to the signed-in Windows user, via the same tested `DpapiProtector` the Gmail tokens
use). NOT implemented, and therefore reported as unavailable rather than emulated: macOS Keychain, Linux Secret Service, Android
Keystore, iOS Keychain. Each of those later needs only a `SecretProtector` (protect/unprotect with a key held by the OS), or its own
`SecretStore`, behind this same interface.
"""

import base64
import json
import os
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.gmail.tokens import DpapiProtector, TokenProtectionError

_PART = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ENVELOPE_VERSION = 1


def _is_windows() -> bool:
    return os.name == "nt"


# --- identity ---------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class SecretRef:
    """Which secret. `provider` and `mailbox_id` are opaque, app-assigned identifiers (the same ones as `MailboxRef`), never an
    email address. Each part is restricted to a small safe alphabet, so a reference can never address a path outside the store."""

    provider: str
    mailbox_id: str
    name: str = "credentials"

    def __post_init__(self) -> None:
        for value in (self.provider, self.mailbox_id, self.name):
            if not isinstance(value, str) or not _PART.match(value):
                raise ValueError("invalid secret reference")


# --- outcomes ---------------------------------------------------------------------------------------------------------
class SecretStatus(StrEnum):
    MISSING = "missing"  # nothing stored under this reference
    AVAILABLE = "available"  # stored and readable
    UNREADABLE = "unreadable"  # something is stored but cannot be used (corrupted, other user, wrong reference)
    UNAVAILABLE = "unavailable"  # this platform has no usable secure storage


class SecretStoreError(Exception):
    """Base class. `code` is a short, safe identifier; `str(error)` is just that code."""

    code = "secret_store_error"

    def __init__(self) -> None:
        super().__init__(self.code)


class SecretStoreUnavailable(SecretStoreError):
    code = "secret_storage_unavailable"


class SecretUnreadable(SecretStoreError):
    code = "secret_unreadable"


# --- protectors ---------------------------------------------------------------------------------------------------------
@runtime_checkable
class SecretProtector(Protocol):
    """Encrypts bytes with a key the operating system holds for the current user. Same shape as the existing Gmail token
    protectors (`DpapiProtector`)."""

    name: str
    encrypted: bool

    def protect(self, data: bytes) -> bytes: ...

    def unprotect(self, data: bytes) -> bytes: ...


class UnavailableProtector:
    """Stands in where there is no secure storage. It can never store or read anything, and it never writes plaintext."""

    name = "unavailable"
    encrypted = False
    available = False

    def protect(self, data: bytes) -> bytes:
        raise SecretStoreUnavailable()

    def unprotect(self, data: bytes) -> bytes:
        raise SecretStoreUnavailable()


def default_secret_protector() -> SecretProtector:
    """Windows DPAPI where it exists; otherwise a protector that refuses everything. Never a plaintext fallback."""
    if _is_windows():
        try:
            return DpapiProtector()
        except (OSError, AttributeError):
            return UnavailableProtector()
    return UnavailableProtector()


def describe_protector(protector) -> dict:
    """Safe, non-secret facts about a protector, for status displays."""
    return {"backend": protector.name, "encrypted": bool(getattr(protector, "encrypted", False)),
            "available": bool(getattr(protector, "available", True))}


# --- the interface -------------------------------------------------------------------------------------------------------
@runtime_checkable
class SecretReader(Protocol):
    def get(self, ref: SecretRef) -> bytes | None:
        """The secret, or None if there is none. Raises SecretUnreadable / SecretStoreUnavailable, never returns garbage."""
        ...

    def status(self, ref: SecretRef) -> SecretStatus: ...


@runtime_checkable
class SecretStore(SecretReader, Protocol):
    def put(self, ref: SecretRef, data: bytes) -> None: ...

    def delete(self, ref: SecretRef) -> bool:
        """True if something was removed."""
        ...


# --- implementation -------------------------------------------------------------------------------------------------------
class FileSecretStore:
    """One encrypted file per secret: `<root>/<provider>/<mailbox_id>/<name>.bin`. The directory is created on first write only."""

    def __init__(self, root: Path, protector: SecretProtector | None = None) -> None:
        self._root = Path(root)
        self._protector = protector if protector is not None else default_secret_protector()
        if not isinstance(self._protector, UnavailableProtector) and getattr(self._protector, "encrypted", False) is not True:
            raise SecretStoreUnavailable()  # a protector that does not encrypt is refused outright

    @property
    def backend(self) -> dict:
        return describe_protector(self._protector)

    # -- helpers --
    def _path(self, ref: SecretRef) -> Path:
        path = (self._root / ref.provider / ref.mailbox_id / f"{ref.name}.bin").resolve()
        if self._root.resolve() not in path.parents:  # defence in depth; SecretRef already restricts every part
            raise ValueError("invalid secret reference")
        return path

    def _require_backend(self) -> None:
        if not getattr(self._protector, "available", True):
            raise SecretStoreUnavailable()

    @staticmethod
    def _envelope(ref: SecretRef, data: bytes) -> bytes:
        return json.dumps({"v": _ENVELOPE_VERSION, "provider": ref.provider, "mailbox": ref.mailbox_id, "name": ref.name,
                           "data": base64.b64encode(data).decode("ascii")}).encode("utf-8")

    # -- interface --
    def put(self, ref: SecretRef, data: bytes) -> None:
        self._require_backend()
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError("a secret must be non-empty bytes")
        try:
            blob = self._protector.protect(self._envelope(ref, bytes(data)))
        except TokenProtectionError:
            raise SecretStoreUnavailable() from None
        path = self._path(ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, path)

    def get(self, ref: SecretRef) -> bytes | None:
        self._require_backend()
        path = self._path(ref)
        if not path.exists():
            return None
        try:
            envelope = json.loads(self._protector.unprotect(path.read_bytes()))
            if (envelope.get("v"), envelope.get("provider"), envelope.get("mailbox"), envelope.get("name")) != (
                    _ENVELOPE_VERSION, ref.provider, ref.mailbox_id, ref.name):
                raise SecretUnreadable()  # a blob that belongs to another reference is never handed out
            return base64.b64decode(envelope["data"], validate=True)
        except SecretStoreError:
            raise
        except (TokenProtectionError, ValueError, TypeError, KeyError, AttributeError, OSError):
            raise SecretUnreadable() from None

    def delete(self, ref: SecretRef) -> bool:
        path = self._path(ref)
        existed = path.exists()
        path.unlink(missing_ok=True)
        path.with_suffix(".tmp").unlink(missing_ok=True)
        for folder in (path.parent, path.parent.parent):  # tidy empty folders, never anything else
            try:
                folder.rmdir()
            except OSError:
                break
        return existed

    def status(self, ref: SecretRef) -> SecretStatus:
        if not getattr(self._protector, "available", True):
            return SecretStatus.UNAVAILABLE
        try:
            return SecretStatus.MISSING if self.get(ref) is None else SecretStatus.AVAILABLE
        except SecretUnreadable:
            return SecretStatus.UNREADABLE
        except SecretStoreUnavailable:
            return SecretStatus.UNAVAILABLE
