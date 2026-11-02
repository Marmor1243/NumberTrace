"""Encrypted-at-rest storage of the user's phone numbers (DPAPI on Windows). Never in SQLite."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from app.gmail.tokens import TokenProtectionError, default_protector
from app.phone.numbers import DEFAULT_REGION, OldNumber, mask


@dataclass
class PhoneConfig:
    old_e164: str | None = None
    new_e164: str | None = None
    region: str = DEFAULT_REGION

    def old_number(self) -> OldNumber | None:
        return OldNumber(self.old_e164) if self.old_e164 else None


class PhoneStore:
    def __init__(self, path: Path, protector=None) -> None:
        self.path = path
        self.protector = protector or default_protector()

    def load(self) -> PhoneConfig:
        if not self.path.exists():
            return PhoneConfig()
        try:
            data = json.loads(self.protector.unprotect(self.path.read_bytes()))
            return PhoneConfig(data.get("old"), data.get("new"), data.get("region", DEFAULT_REGION))
        except (TokenProtectionError, ValueError, TypeError, OSError):
            return PhoneConfig()

    def save(self, cfg: PhoneConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        blob = self.protector.protect(json.dumps({"old": cfg.old_e164, "new": cfg.new_e164, "region": cfg.region}).encode())
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, self.path)

    def delete(self) -> bool:
        existed = self.path.exists()
        self.path.unlink(missing_ok=True)
        self.path.with_suffix(".tmp").unlink(missing_ok=True)
        return existed


def public_view(cfg: PhoneConfig) -> dict:
    """What the API may reveal: masked forms only."""
    return {
        "configured": cfg.old_e164 is not None,
        "old_masked": mask(cfg.old_e164) if cfg.old_e164 else None,
        "new_masked": mask(cfg.new_e164) if cfg.new_e164 else None,
        "region": cfg.region,
    }
