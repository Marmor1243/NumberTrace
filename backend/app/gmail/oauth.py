"""Google OAuth 2.0 for installed (Desktop) apps: authorization code + PKCE + loopback redirect.

Only the Gmail read-only scope is requested. Error messages carry short machine codes only;
Google response bodies are never echoed to callers or logs.
"""

import base64
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx

from app.gmail.tokens import StoredCredentials

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"
_ALLOWED_AUTH_PREFIX = "https://accounts.google.com/"
_ALLOWED_TOKEN_PREFIX = "https://oauth2.googleapis.com/"


class OAuthError(Exception):
    """`code` is a short, safe identifier (e.g. `invalid_grant`, `invalid_state`)."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True)
class OAuthClientConfig:
    client_id: str
    client_secret: str
    auth_uri: str
    token_uri: str


def load_client_config(path: Path) -> OAuthClientConfig:
    if not path.exists():
        raise OAuthError("client_secrets_missing", f"OAuth client file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OAuthError("client_secrets_invalid", "OAuth client file is not valid JSON") from exc
    if "installed" not in data:
        raise OAuthError(
            "client_secrets_wrong_type",
            'The OAuth client must be of type "Desktop app" (the JSON must contain an "installed" key).',
        )
    section = data["installed"]
    try:
        cfg = OAuthClientConfig(
            client_id=section["client_id"],
            client_secret=section["client_secret"],
            auth_uri=section.get("auth_uri", _ALLOWED_AUTH_PREFIX + "o/oauth2/v2/auth"),
            token_uri=section.get("token_uri", _ALLOWED_TOKEN_PREFIX + "token"),
        )
    except KeyError as exc:
        raise OAuthError("client_secrets_invalid", "OAuth client file is missing client_id/client_secret") from exc
    if not cfg.auth_uri.startswith(_ALLOWED_AUTH_PREFIX) or not cfg.token_uri.startswith(_ALLOWED_TOKEN_PREFIX):
        raise OAuthError("client_secrets_invalid", "OAuth client file points at an unexpected endpoint")
    return cfg


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class PendingAuthorizations:
    """In-memory, single-use, expiring `state` -> PKCE verifier map."""

    def __init__(self, ttl_seconds: int, clock=time.monotonic) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._items: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def create(self) -> tuple[str, str]:
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        now = self._clock()
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if now - v[1] < self._ttl}
            self._items[state] = (verifier, now)
        return state, verifier

    def consume(self, state: str | None) -> str | None:
        """Returns the verifier once for a valid, unexpired state; otherwise None."""
        if not state:
            return None
        with self._lock:
            item = self._items.pop(state, None)
        if item is None or self._clock() - item[1] >= self._ttl:
            return None
        return item[0]


def build_authorization_url(cfg: OAuthClientConfig, redirect_uri: str, state: str, verifier: str) -> str:
    params = {
        "client_id": cfg.client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GMAIL_READONLY_SCOPE,
        "state": state,
        "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "access_type": "offline",  # request a refresh token
        "prompt": "consent",  # make Google return the refresh token every time
    }
    return f"{cfg.auth_uri}?{urlencode(params)}"


def _post_token(http: httpx.Client, cfg: OAuthClientConfig, data: dict) -> dict:
    try:
        resp = http.post(cfg.token_uri, data=data, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OAuthError("network_error", "Could not reach Google") from exc
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code != 200:
        error = body.get("error") if isinstance(body, dict) else None
        safe = error if isinstance(error, str) and error.replace("_", "").isalnum() else "token_request_failed"
        raise OAuthError(safe)
    if not isinstance(body, dict) or "access_token" not in body:
        raise OAuthError("token_request_failed")
    return body


def exchange_code(
    http: httpx.Client, cfg: OAuthClientConfig, code: str, verifier: str, redirect_uri: str
) -> dict:
    body = _post_token(
        http,
        cfg,
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "client_id": cfg.client_id,
            "client_secret": cfg.client_secret,
        },
    )
    granted = body.get("scope", "").split()
    if GMAIL_READONLY_SCOPE not in granted:
        raise OAuthError("scope_not_granted")
    if not body.get("refresh_token"):
        raise OAuthError("no_refresh_token")
    return body


def refresh_access_token(http: httpx.Client, cfg: OAuthClientConfig, creds: StoredCredentials) -> StoredCredentials:
    body = _post_token(
        http,
        cfg,
        {
            "grant_type": "refresh_token",
            "refresh_token": creds.refresh_token,
            "client_id": cfg.client_id,
            "client_secret": cfg.client_secret,
        },
    )
    return StoredCredentials(
        email=creds.email,
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token", creds.refresh_token),
        expires_at=time.time() + int(body.get("expires_in", 3600)),
        scope=body.get("scope", creds.scope),
        connected_at=creds.connected_at,
    )


def revoke_token(http: httpx.Client, token: str) -> bool:
    """Best effort: ask Google to invalidate the grant. Returns whether Google confirmed."""
    try:
        resp = http.post(REVOKE_URI, data={"token": token})
        return resp.status_code == 200
    except httpx.HTTPError:
        return False
