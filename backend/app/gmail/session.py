import threading
import time

import httpx

from app.gmail import oauth
from app.gmail.tokens import StoredCredentials, TokenStore

_REFRESH_MARGIN_SECONDS = 60


class ReauthRequired(Exception):
    """Not connected, or Google no longer honours the stored refresh token."""


class GmailSession:
    """Hands out valid access tokens, refreshing and re-persisting them when needed."""

    def __init__(self, store: TokenStore, config_loader, http: httpx.Client) -> None:
        self._store = store
        self._load_config = config_loader
        self._http = http
        self._lock = threading.Lock()

    def access_token(self, force_refresh: bool = False) -> str:
        with self._lock:
            creds = self._store.load()
            if creds is None or creds.needs_reauth:
                raise ReauthRequired()
            if force_refresh or creds.expires_at - time.time() < _REFRESH_MARGIN_SECONDS:
                creds = self._refresh(creds)
            return creds.access_token

    def _refresh(self, creds: StoredCredentials) -> StoredCredentials:
        try:
            fresh = oauth.refresh_access_token(self._http, self._load_config(), creds)
        except oauth.OAuthError as exc:
            if exc.code in {"invalid_grant", "invalid_client", "unauthorized_client"}:
                self._store.mark_needs_reauth()
                raise ReauthRequired() from exc
            raise
        self._store.save(fresh)
        return fresh
