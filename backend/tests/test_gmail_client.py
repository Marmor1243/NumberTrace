import httpx
import pytest

from app.gmail.client import GmailApiError, GmailClient, RateLimiter
from app.gmail.messages import extract_text, html_to_text, parse_message
from tests.conftest import b64, gmail_resource


def client_for(handler, tokens=None, **kw):
    seq = iter(tokens or ["tok"] * 1000)
    calls = []
    sleeps = []

    def provider(force_refresh=False):
        calls.append(force_refresh)
        return next(seq)

    client = GmailClient(httpx.Client(transport=httpx.MockTransport(handler)), provider,
                         sleep=sleeps.append, rng=lambda: 1.0, **kw)
    client.sleeps = sleeps  # test hook: recorded backoff delays (nothing really sleeps)
    return client, calls


def test_profile_sends_bearer_token():
    def handler(req):
        assert req.headers["authorization"] == "Bearer tok" and req.url.path.endswith("/users/me/profile")
        return httpx.Response(200, json={"emailAddress": "me@gmail.com", "messagesTotal": 7})

    client, _ = client_for(handler)
    assert client.profile()["emailAddress"] == "me@gmail.com"


def test_list_message_ids_passes_query_and_limit_and_excludes_spam():
    def handler(req):
        assert req.url.params["q"] == "subject:welcome" and req.url.params["maxResults"] == "5"
        assert req.url.params["includeSpamTrash"] == "false"
        return httpx.Response(200, json={"messages": [{"id": "a"}, {"id": "b"}]})

    client, _ = client_for(handler)
    assert client.list_message_ids("subject:welcome", 5) == ["a", "b"]


def test_empty_result_has_no_messages_key():
    client, _ = client_for(lambda r: httpx.Response(200, json={"resultSizeEstimate": 0}))
    assert client.list_message_ids("q", 5) == []


def test_401_triggers_one_forced_refresh_then_succeeds():
    attempts = []

    def handler(req):
        attempts.append(req.headers["authorization"])
        return httpx.Response(401) if len(attempts) == 1 else httpx.Response(200, json={"emailAddress": "x"})

    client, calls = client_for(handler, ["stale", "fresh"])
    assert client.profile()["emailAddress"] == "x"
    assert attempts == ["Bearer stale", "Bearer fresh"] and calls == [False, True]


@pytest.mark.parametrize(
    "resp,code",
    [
        (httpx.Response(429), "rate_limited"),
        (httpx.Response(403, json={"error": {"errors": [{"reason": "accessNotConfigured"}]}}), "gmail_api_disabled"),
        (httpx.Response(403, json={"error": {}}), "forbidden"),
        (httpx.Response(500, text="boom"), "gmail_unavailable"),
        (httpx.Response(418), "gmail_api_error"),
        (httpx.Response(403, json={"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}), "rate_limited"),
    ],
)
def test_error_mapping(resp, code):
    client, _ = client_for(lambda r: resp)
    with pytest.raises(GmailApiError) as e:
        client.profile()
    assert e.value.code == code


def test_network_failure_maps_to_network_error():
    def down(req):
        raise httpx.ConnectError("offline")

    client, _ = client_for(down)
    with pytest.raises(GmailApiError) as e:
        client.profile()
    assert e.value.code == "network_error"


# --- message parsing ------------------------------------------------------------------------
def test_parse_message_extracts_headers_date_and_text():
    rec = parse_message(gmail_resource("id1", "Acme <a@acme.com>", "Hi", body="Hello  world"))
    assert (rec.message_id, rec.from_header, rec.subject, rec.text) == ("id1", "Acme <a@acme.com>", "Hi", "Hello world")
    assert rec.sent_at.year == 2025


def test_html_only_message_is_converted_without_scripts():
    html = "<html><style>p{}</style><script>alert(1)</script><p>Code&nbsp;is <b>1234</b></p></html>"
    payload = {"mimeType": "text/html", "body": {"size": len(html), "data": b64(html)}}
    text = extract_text(payload)
    assert "alert" not in text and "1234" in text and "<" not in text
    assert html_to_text("<a href='x'>link</a>") == "link"


def test_attachments_oversized_parts_and_bad_base64_are_skipped():
    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            {"mimeType": "text/plain", "filename": "a.txt", "body": {"size": 5, "data": b64("attach")}},
            {"mimeType": "text/plain", "body": {"size": 10_000_000, "data": b64("huge")}},
            {"mimeType": "text/plain", "body": {"size": 3, "data": "!!!notbase64***"}},
            {"mimeType": "text/plain", "body": {"size": 2, "data": b64("ok")}},
        ],
    }
    assert extract_text(payload) == "ok"


def test_malformed_resource_does_not_crash():
    rec = parse_message({"id": "x", "payload": {"headers": [None, {"name": "From"}]}, "internalDate": "nan"})
    assert rec.message_id == "x" and rec.sent_at is None and rec.text == ""


def test_text_is_capped_and_nesting_depth_limited():
    big = "a " * 50_000
    payload = {"mimeType": "text/plain", "body": {"size": 100, "data": b64(big)}}
    assert len(extract_text(payload)) <= 20_000
    deep = {"mimeType": "text/plain", "body": {"size": 2, "data": b64("deep")}}
    for _ in range(20):
        deep = {"mimeType": "multipart/mixed", "parts": [deep]}
    assert extract_text(deep) == ""


# --- retries, backoff, pagination, quota ----------------------------------------------------
def test_transient_errors_are_retried_with_exponential_backoff_then_succeed():
    seen = iter([429, 503, 500, 200])

    def handler(req):
        code = next(seen)
        return httpx.Response(code, json={"emailAddress": "x"} if code == 200 else {})

    client, _ = client_for(handler)
    assert client.profile()["emailAddress"] == "x"
    assert client.sleeps == [1.0, 2.0, 4.0]  # rng=1.0 -> full delay: 1s, 2s, 4s


def test_jitter_keeps_delays_within_bounds_and_nonzero():
    def handler(req):
        return httpx.Response(503)

    for r in (0.0, 0.5, 1.0):
        client = GmailClient(httpx.Client(transport=httpx.MockTransport(handler)), lambda force_refresh=False: "t",
                             sleep=lambda s: None, rng=lambda r=r: r, max_retries=3)
        delays = []
        client._sleep = delays.append
        with pytest.raises(GmailApiError):
            client.profile()
        assert len(delays) == 3 and all(0.5 * 2**i <= d <= 2**i for i, d in enumerate(delays))


def test_retry_after_header_is_honoured():
    seen = iter([429, 200])

    def handler(req):
        return httpx.Response(next(seen), headers={"retry-after": "30"}, json={"emailAddress": "x"})

    client, _ = client_for(handler)
    client.profile()
    assert client.sleeps == [30.0]


def test_retries_are_bounded_and_failure_is_reported():
    attempts = []

    def handler(req):
        attempts.append(1)
        return httpx.Response(429)

    client, _ = client_for(handler, max_retries=3)
    with pytest.raises(GmailApiError) as e:
        client.profile()
    assert e.value.code == "rate_limited" and len(attempts) == 4 and len(client.sleeps) == 3


def test_non_transient_errors_are_not_retried():
    attempts = []

    def handler(req):
        attempts.append(1)
        return httpx.Response(404)

    client, _ = client_for(handler)
    with pytest.raises(GmailApiError) as e:
        client.get_message("gone")
    assert e.value.code == "not_found" and len(attempts) == 1 and client.sleeps == []


def test_list_messages_page_returns_ids_and_next_token_and_sends_page_token():
    def handler(req):
        if req.url.params.get("pageToken") == "T2":
            return httpx.Response(200, json={"messages": [{"id": "c"}]})
        return httpx.Response(200, json={"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "T2"})

    client, _ = client_for(handler)
    assert client.list_messages_page("q") == (["a", "b"], "T2")
    assert client.list_messages_page("q", "T2") == (["c"], None)


def test_metadata_fetch_requests_only_needed_headers():
    def handler(req):
        p = req.url.params
        assert p["format"] == "metadata" and "List-Unsubscribe" in p.get_list("metadataHeaders")
        assert "body" not in p["fields"]
        return httpx.Response(200, json={"id": "x"})

    client, _ = client_for(handler)
    assert client.get_message_metadata("x") == {"id": "x"}


def test_rate_limiter_spaces_requests_evenly():
    now, slept = [0.0], []
    limiter = RateLimiter(10, clock=lambda: now[0], sleep=slept.append)  # 10 req/s -> 0.1s apart
    for _ in range(4):
        limiter.wait()
    assert [round(s, 3) for s in slept] == [0.1, 0.2, 0.3]


def test_metadata_flags_newsletters():
    res = gmail_resource("id1", "Shop <a@shop.de>", "Hi")
    res["payload"]["headers"] += [{"name": "List-Unsubscribe", "value": "<mailto:x>"}, {"name": "Precedence", "value": "bulk"}]
    rec = parse_message(res)
    assert rec.list_unsubscribe and rec.bulk


# --- REGRESSION: "scans fail immediately" (v0.2) ---------------------------------------------------------------
def test_search_with_no_hits_is_an_empty_result_not_an_error():
    """Gmail answers a zero-hit list with `204 No Content` and an empty body when a `fields` filter is used.
    The client used to accept only 200, so the first query without hits failed the whole scan (gmail_api_error)."""
    client, _ = client_for(lambda r: httpx.Response(204))
    assert client.list_messages_page("account recovery -in:chats") == ([], None)
    assert client.list_message_ids("q", 5) == []


def test_empty_200_body_is_also_an_empty_result():
    client, _ = client_for(lambda r: httpx.Response(200, content=b""))
    assert client.list_messages_page("q") == ([], None)


@pytest.mark.parametrize(
    "resp,code,status",
    [
        (httpx.Response(400, json={"error": {"errors": [{"reason": "invalidArgument"}]}}), "invalid_request", 400),
        (httpx.Response(403, json={"error": {"errors": [{"reason": "insufficientPermissions"}]}}), "insufficient_permissions", 403),
        (httpx.Response(418), "gmail_api_error", 418),
    ],
)
def test_errors_carry_safe_status_and_reason(resp, code, status):
    client, _ = client_for(lambda r: resp)
    with pytest.raises(GmailApiError) as e:
        client.profile()
    assert (e.value.code, e.value.status) == (code, status)


def test_failure_log_contains_no_tokens_queries_or_bodies(caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    client, _ = client_for(lambda r: httpx.Response(400, json={"error": {"message": "SECRET-BODY q=my phone +49 176 12345678"}}),
                           tokens=["TOKEN-SECRET"] * 5)
    with pytest.raises(GmailApiError):
        client.list_messages_page("phone +49 176 12345678")
    for needle in ("TOKEN-SECRET", "SECRET-BODY", "12345678"):
        assert needle not in caplog.text
    assert "code=invalid_request" in caplog.text and "status=400" in caplog.text
