"""Message keys: what the database stores in `message_id` (NumberTrace 1.0, milestone M4b).

  * The existing Gmail mailbox (provider "gmail", mailbox key "default") keeps its RAW Gmail ids, unchanged. They never contain ":".
  * Every other mailbox uses `provider:mailbox_key:native_id`. The native id may itself contain ":" (IMAP folder:uidvalidity:uid),
    but provider and mailbox key never do, so a key splits unambiguously.
  * The same native id in two mailboxes therefore produces two different keys and can never collide.

The mailbox key is an opaque, app-assigned identifier. It is never an email address.
"""

import re

LEGACY_PROVIDER = "gmail"
LEGACY_MAILBOX_KEY = "default"  # the stable key of the one Gmail connection that exists since v0.1
LEGACY_MAILBOX_ROW_ID = 1  # its row in the `mailboxes` table (schema 8)
_PART = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def valid_part(value: str) -> bool:
    return isinstance(value, str) and bool(_PART.match(value))


def message_key(provider: str, mailbox_key: str, native_id: str) -> str:
    if not valid_part(provider) or not valid_part(mailbox_key) or not native_id:
        raise ValueError("invalid message reference")
    if (provider, mailbox_key) == (LEGACY_PROVIDER, LEGACY_MAILBOX_KEY):
        if ":" in native_id:
            raise ValueError("legacy Gmail ids never contain ':'")
        return native_id  # unchanged: every existing row stays valid
    return f"{provider}:{mailbox_key}:{native_id}"


def split_message_key(key: str) -> tuple[str, str, str] | None:
    """None for a legacy raw Gmail id; otherwise (provider, mailbox_key, native_id)."""
    if ":" not in key:
        return None
    provider, mailbox_key, native = key.split(":", 2)
    return provider, mailbox_key, native


def key_belongs_to(key: str, provider: str, mailbox_key: str) -> bool:
    """Does this stored key belong to that mailbox? (Used to scope caches and ledgers per mailbox.)"""
    parts = split_message_key(key)
    if (provider, mailbox_key) == (LEGACY_PROVIDER, LEGACY_MAILBOX_KEY):
        return parts is None
    return parts is not None and parts[0] == provider and parts[1] == mailbox_key
