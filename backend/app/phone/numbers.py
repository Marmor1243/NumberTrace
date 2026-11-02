"""Phone number parsing, normalisation and masking.

Errors carry only a short code - never the number the user typed.
"""

from dataclasses import dataclass

import phonenumbers
from phonenumbers import PhoneNumberFormat

DEFAULT_REGION = "DE"
SUPPORTED_REGIONS = ["DE", "AT", "CH", "NL", "FR", "IT", "ES", "PL", "BE", "LU", "DK", "GB", "IE", "US", "CA"]


class PhoneError(ValueError):
    def __init__(self, code: str = "invalid_number") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OldNumber:
    """The user's number in the forms emails commonly show it. Lives in memory only, briefly."""

    e164: str  # "+491761234567"

    @property
    def digits(self) -> str:
        return self.e164.lstrip("+")

    @property
    def _parsed(self) -> phonenumbers.PhoneNumber:
        return phonenumbers.parse(self.e164, None)

    @property
    def nsn(self) -> str:
        """National significant number, no trunk prefix: "1761234567"."""
        return str(self._parsed.national_number)

    @property
    def national(self) -> str:
        """Digits of the national format, including the trunk prefix if any: "01761234567"."""
        return "".join(c for c in phonenumbers.format_number(self._parsed, PhoneNumberFormat.NATIONAL) if c.isdigit())

    @property
    def representations(self) -> list[str]:
        """Digit strings an email might use for this number (international, 00-prefixed, national, bare)."""
        reps = [self.digits, "00" + self.digits, self.national, self.nsn]
        return list(dict.fromkeys(reps))

    @property
    def country_code(self) -> int:
        return self._parsed.country_code

    @property
    def region(self) -> str | None:
        return phonenumbers.region_code_for_number(self._parsed)


def normalize(raw: str, region: str = DEFAULT_REGION) -> str:
    """Parse and validate a user-typed number; returns E.164. Handles 0176…, +49176…, 0049176…, spaces, dashes."""
    region = region.upper()
    if region not in SUPPORTED_REGIONS or len(raw) > 40:
        raise PhoneError()
    try:
        parsed = phonenumbers.parse(raw.strip(), region)
    except phonenumbers.NumberParseException:
        raise PhoneError() from None
    if not phonenumbers.is_valid_number(parsed):
        raise PhoneError()
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164)


def parse_for_comparison(candidate: str, region: str = DEFAULT_REGION) -> str | None:
    """E.164 for a number found in email text, or None if it isn't a valid phone number."""
    try:
        parsed = phonenumbers.parse(candidate.strip(), region)
    except phonenumbers.NumberParseException:
        return None
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164) if phonenumbers.is_valid_number(parsed) else None


def mask(e164: str) -> str:
    """"+49 ••••••••80": country code and last two digits only."""
    parsed = phonenumbers.parse(e164, None)
    national = str(parsed.national_number)
    return f"+{parsed.country_code} {'•' * max(len(national) - 2, 0)}{national[-2:]}"
