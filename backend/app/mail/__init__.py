"""Provider-independent, read-only mail access (M1: interface plus a Gmail adapter; not yet used by the application)."""

from app.mail.types import (ErrorCode, MailboxIdentity, MailboxRef, MailboxStats, MailProvider, MessagePage, MessageRef,
                            NormalizedMessage, ProviderCapabilities, ProviderError, iter_pages)

__all__ = ["ErrorCode", "MailboxIdentity", "MailboxRef", "MailboxStats", "MailProvider", "MessagePage", "MessageRef",
           "NormalizedMessage", "ProviderCapabilities", "ProviderError", "iter_pages"]
