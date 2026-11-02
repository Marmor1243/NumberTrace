"""Gmail REST client (read-only endpoints) with quota-friendly behaviour.

* shared rate limiter (Gmail allows ~250 quota units/s per user; messages.get costs 5)
* retries with exponential backoff + jitter for 429 / 5xx / rate-limit 403 / network errors, honouring Retry-After
* one forced token refresh on 401
"""

import logging
import random
import threading
import time
from collections.abc import Callable

from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)
# httpx logs every request URL at INFO. Keep that out of any log, regardless of how the client is used.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
METADATA_HEADERS = ["From", "Subject", "Date", "List-Unsubscribe", "Precedence"]
_TRANSIENT_STATUS = {429, 500, 502, 503, 504}
_RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}
_PERMISSION_REASONS = {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}


class GmailApiError(Exception):
    """`code` is a short, safe identifier suitable for showing in the UI. `status` (HTTP) and `reason` (Google's
    machine-readable reason, e.g. "insufficientPermissions") are safe diagnostics: never tokens or message content."""

    def __init__(self, code: str, status: int | None = None, reason: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class Page:
    """One page of search results. `estimate` is Gmail's resultSizeEstimate: a rough guess that can be off by
    several times in either direction. It is never a count; only `ids` are real."""

    ids: list[str]
    next_token: str | None
    estimate: int | None


class RateLimiter:
    """Evenly spaces requests across threads: at most `per_second` calls per second in total."""

    def __init__(self, per_second: float, clock=time.monotonic, sleep=time.sleep) -> None:
        self._interval = 1.0 / per_second
        self._clock, self._sleep = clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            slot = max(now, self._next)
            self._next = slot + self._interval
        if slot > now:
            self._sleep(slot - now)


def _reason(resp: httpx.Response) -> str | None:
    try:
        errors = resp.json().get("error", {}).get("errors", [])
        return errors[0].get("reason") if errors else None
    except (ValueError, AttributeError, IndexError):
        return None


def _error_code(resp: httpx.Response) -> str:
    reason = _reason(resp)
    if reason in {"accessNotConfigured", "SERVICE_DISABLED"}:
        return "gmail_api_disabled"
    if reason in _RATE_REASONS:
        return "rate_limited"
    if reason in _PERMISSION_REASONS:
        return "insufficient_permissions"
    return {400: "invalid_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 429: "rate_limited",
            500: "gmail_unavailable", 502: "gmail_unavailable", 503: "gmail_unavailable", 504: "gmail_unavailable",
            }.get(resp.status_code, "gmail_api_error")


class GmailClient:
    def __init__(
        self,
        http: httpx.Client,
        token_provider: Callable[..., str],
        *,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
        max_retries: int = 5,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._http = http
        self._token = token_provider
        self._sleep, self._rng, self._max_retries = sleep, rng, max_retries
        self._limiter = limiter

    def _backoff(self, attempt: int, resp: httpx.Response | None) -> float:
        capped = min(60.0, 1.0 * 2**attempt)
        delay = capped * (0.5 + self._rng() / 2)  # "equal jitter": never zero, never synchronised
        if resp is not None:
            try:
                delay = max(delay, min(float(resp.headers.get("retry-after", 0)), 120.0))
            except ValueError:
                pass
        return delay

    def _get(self, path: str, params: dict | list | None = None) -> dict:
        refreshed = force = False
        attempt = 0
        while True:
            token = self._token(force_refresh=force)
            force = False
            if self._limiter:
                self._limiter.wait()
            resp: httpx.Response | None = None
            reason = None
            try:
                resp = self._http.get(f"{API_BASE}/{path}", params=params, headers={"Authorization": f"Bearer {token}"})
            except httpx.HTTPError:
                code, transient = "network_error", True
            else:
                if resp.status_code in (200, 204):
                    # A search with no hits is "204 No Content" (empty body) when a `fields` filter is used.
                    # That is a successful, empty result, not an error.
                    if not resp.content:
                        return {}
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise GmailApiError("gmail_api_error", resp.status_code) from exc
                if resp.status_code == 401 and not refreshed:
                    refreshed = force = True  # refresh once, then retry immediately with the new token
                    continue
                code = _error_code(resp)
                reason = _reason(resp)
                transient = resp.status_code in _TRANSIENT_STATUS or code == "rate_limited"
            status = resp.status_code if resp is not None else None
            if not transient or attempt >= self._max_retries:
                # Only the endpoint kind, numeric status and Google's reason code are logged: no URL query,
                # headers, tokens or response body.
                log.warning("Gmail API request failed: code=%s status=%s reason=%s endpoint=%s",
                            code, status, reason, path.split("/")[0])
                raise GmailApiError(code, status, reason)
            self._sleep(self._backoff(attempt, resp))
            attempt += 1

    def profile(self) -> dict:
        return self._get("profile")

    def list_page(self, query: str, page_token: str | None = None, max_results: int = 500) -> Page:
        params = {"q": query, "maxResults": max_results, "includeSpamTrash": "false",
                  "fields": "messages/id,nextPageToken,resultSizeEstimate"}
        if page_token:
            params["pageToken"] = page_token
        data = self._get("messages", params)
        ids = [m["id"] for m in data.get("messages", []) if isinstance(m.get("id"), str)]
        est = data.get("resultSizeEstimate")
        return Page(ids, data.get("nextPageToken"), est if isinstance(est, int) else None)

    def list_messages_page(self, query: str, page_token: str | None = None, max_results: int = 500) -> tuple[list[str], str | None]:
        page = self.list_page(query, page_token, max_results)
        return page.ids, page.next_token

    def list_message_ids(self, query: str, max_results: int) -> list[str]:
        return self.list_messages_page(query, None, min(max_results, 500))[0]

    def get_message_metadata(self, message_id: str) -> dict:
        params = [("format", "metadata"), ("fields", "id,snippet,internalDate,payload/headers")]
        params += [("metadataHeaders", h) for h in METADATA_HEADERS]
        return self._get(f"messages/{message_id}", params)

    def get_message(self, message_id: str) -> dict:
        return self._get(f"messages/{message_id}", {"format": "full"})
