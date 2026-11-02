"""Turns a Gmail API message resource into a bounded, plain-text `EmailRecord` (in memory only)."""

import base64
import binascii
import html
import re
from datetime import UTC, datetime

from app.analysis.models import EmailRecord

MAX_TEXT_CHARS = 20_000
MAX_PART_BYTES = 500_000
MAX_DEPTH = 6
_TAG_RE = re.compile(r"<(script|style)\b.*?</\1>|<[^>]{0,2000}>", re.I | re.S)
_WS_RE = re.compile(r"\s+")


def _decode(data: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return ""
    return raw.decode("utf-8", errors="replace")


def _collect(part: dict, plain: list[str], markup: list[str], depth: int = 0) -> None:
    if depth > MAX_DEPTH or not isinstance(part, dict):
        return
    mime = part.get("mimeType", "")
    body = part.get("body") or {}
    data = body.get("data")
    if data and not part.get("filename") and int(body.get("size", 0) or 0) <= MAX_PART_BYTES:
        if mime == "text/plain":
            plain.append(_decode(data))
        elif mime == "text/html":
            markup.append(_decode(data))
    for child in part.get("parts") or []:
        _collect(child, plain, markup, depth + 1)


def html_to_text(markup: str) -> str:
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", markup))).strip()


def extract_text(payload: dict) -> str:
    plain: list[str] = []
    markup: list[str] = []
    _collect(payload, plain, markup)
    text = "\n".join(plain) if plain else " ".join(html_to_text(m) for m in markup)
    return _WS_RE.sub(" ", text).strip()[:MAX_TEXT_CHARS]


def parse_message(resource: dict) -> EmailRecord:
    payload = resource.get("payload") or {}
    headers = {
        str(h.get("name", "")).lower(): str(h.get("value", ""))
        for h in payload.get("headers") or []
        if isinstance(h, dict)
    }
    sent_at = None
    try:
        sent_at = datetime.fromtimestamp(int(resource["internalDate"]) / 1000, tz=UTC)
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        pass
    return EmailRecord(
        message_id=str(resource.get("id", "")),
        from_header=headers.get("from", ""),
        subject=headers.get("subject", ""),
        sent_at=sent_at,
        snippet=html.unescape(str(resource.get("snippet", ""))),
        text=extract_text(payload),
        list_unsubscribe="list-unsubscribe" in headers,
        bulk=headers.get("precedence", "").lower() in {"bulk", "list", "junk"},
    )
