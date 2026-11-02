from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class EvidenceLevel(StrEnum):
    EXACT = "exact"  # A: the complete configured old number appears in account-related content
    PARTIAL = "partial"  # B: a masked number whose visible digits are consistent with the old number
    PHONE_RELATED = "phone_related"  # C: SMS/phone mentioned, but nothing ties it to the old number
    DISCOVERED = "discovered"  # D: the account likely exists; no old-number association found
    CONFLICTING = "conflicting"  # E: a *different* number was shown. NOT a match, NOT proof of migration


# Used to pick an account's headline level. "Conflicting" is informational, so it only outranks "discovered".
LEVEL_RANK = {
    EvidenceLevel.DISCOVERED: 0,
    EvidenceLevel.CONFLICTING: 1,
    EvidenceLevel.PHONE_RELATED: 2,
    EvidenceLevel.PARTIAL: 3,
    EvidenceLevel.EXACT: 4,
}


class EmailKind(StrEnum):
    REGISTRATION = "registration"
    VERIFICATION = "verification"
    SECURITY = "security"
    ACCOUNT_ACTIVITY = "account_activity"
    MARKETING = "marketing"  # promotional mail: never evidence that an account exists


@dataclass(frozen=True)
class EmailRecord:
    """Transient, in-memory view of one message (metadata-only when `text` is empty). Never persisted whole."""

    message_id: str
    from_header: str
    subject: str
    sent_at: datetime | None
    snippet: str
    text: str = ""
    list_unsubscribe: bool = False  # bulk/newsletter indicator
    bulk: bool = False


@dataclass(frozen=True)
class Finding:
    message_id: str
    domain: str
    service_name: str
    kind: EmailKind
    level: EvidenceLevel
    rule: str
    hint: str | None  # masked, e.g. "ends in 80"; never a full phone number
    detail: str | None  # small JSON with match provenance (no phone numbers)
    subject: str
    sent_at: datetime | None
    context: str = "unknown"  # association context (app.analysis.association.Association value)
    # Small JSON about HOW the finding was attributed/understood: relay (technical domain, display name, signals) and
    # whether SMS security is mentioned. Never an address, a phone number or message text.
    meta: str | None = None
