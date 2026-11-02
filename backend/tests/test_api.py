import json
from pathlib import Path

from app import __version__
from app.db import LATEST_VERSION
import sqlite3
from urllib.parse import parse_qs, urlparse

import httpx

from app.gmail.oauth import GMAIL_READONLY_SCOPE
from tests.conftest import gmail_resource, make_app, store_credentials

H = {"X-NumberTrace": "1"}
OLD = "0176 12345678"
FULL_NUMBER = "+49 170 5551234"
BODY = f"Your verification code is 482913. We sent it by SMS to your phone number {FULL_NUMBER}. Private body text XYZZY."

MESSAGES = {
    "aaa111": gmail_resource("aaa111", "PayPal <service@mail.paypal.com>", "Your verification code", BODY),
    "aaa222": gmail_resource("aaa222", "Forum <hi@forum.org>", "Welcome to Forum", "Glad you joined."),
    "aaa333": gmail_resource("aaa333", "Deals <deals@shop.de>", "50% off!", "buy"),
}


def fake_google(req: httpx.Request) -> httpx.Response:
    url = str(req.url)
    if url.startswith("https://oauth2.googleapis.com/token"):
        return httpx.Response(200, json={"access_token": "AT", "refresh_token": "RT", "expires_in": 3600,
                                         "scope": GMAIL_READONLY_SCOPE})
    if url.startswith("https://oauth2.googleapis.com/revoke"):
        return httpx.Response(200)
    if url.endswith("/users/me/profile"):
        return httpx.Response(200, json={"emailAddress": "me@gmail.com", "messagesTotal": 3})
    if url.split("?")[0].endswith("/messages"):
        return httpx.Response(200, json={"messages": [{"id": m} for m in MESSAGES]})
    mid = url.split("/messages/")[-1].split("?")[0]
    if mid in MESSAGES:
        return httpx.Response(200, json=MESSAGES[mid])
    return httpx.Response(404)


def connect(app, client):
    state = parse_qs(urlparse(client.post("/api/gmail/authorize", headers=H).json()["authorization_url"]).query)["state"][0]
    return state, client.get("/api/gmail/callback", params={"code": "CODE", "state": state})


# --- basics / guards -----------------------------------------------------------------------------
def test_health_and_security_headers(settings):
    _, client = make_app(settings, fake_google)
    r = client.get("/api/health")
    assert r.json() == {"status": "ok", "version": __version__, "schema_version": LATEST_VERSION}
    assert r.headers["cache-control"] == "no-store"


def test_app_version_is_single_sourced_and_separate_from_the_schema_version():
    package = json.loads((Path(__file__).parents[2] / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert package["version"] == __version__  # bump app/__init__.py and package.json together
    assert isinstance(LATEST_VERSION, int) and str(LATEST_VERSION) != __version__


def test_foreign_host_header_is_rejected(settings):
    _, client = make_app(settings, fake_google)
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400


def test_state_changing_requests_need_custom_header_and_allowed_origin(settings):
    _, client = make_app(settings, fake_google)
    assert client.post("/api/gmail/authorize").status_code == 403
    assert client.post("/api/gmail/authorize", headers={**H, "Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/gmail/authorize", headers={**H, "Origin": "http://localhost:5173"}).status_code == 200
    assert client.delete("/api/data").status_code == 403
    assert client.delete("/api/data/all").status_code == 403


def test_cors_allows_only_the_frontend_origin(settings):
    _, client = make_app(settings, fake_google)
    pre = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-numbertrace"}
    ok = client.options("/api/gmail/authorize", headers={"Origin": "http://localhost:5173", **pre})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"
    bad = client.options("/api/gmail/authorize", headers={"Origin": "https://evil.example", **pre})
    assert "access-control-allow-origin" not in bad.headers


# --- gmail connection -------------------------------------------------------------------------------
def test_status_reports_missing_oauth_client_file(settings):
    settings.google_client_secrets_file.unlink()
    _, client = make_app(settings, fake_google)
    s = client.get("/api/gmail/status").json()
    assert s["oauth_configured"] is False and s["config_error"]["code"] == "client_secrets_missing"
    assert s["connected"] is False
    assert client.post("/api/gmail/authorize", headers=H).status_code == 400


def test_full_connect_flow_stores_tokens_locally_and_never_exposes_them(settings):
    app, client = make_app(settings, fake_google)
    assert client.get("/api/gmail/status").json()["connected"] is False
    _, cb = connect(app, client)
    assert cb.status_code == 303 and cb.headers["location"].endswith("/gmail?connect=success")
    status = client.get("/api/gmail/status")
    assert status.json()["connected"] is True and status.json()["email"] == "me@gmail.com"
    assert '"RT"' not in status.text and "access_token" not in status.text
    assert app.state.ctx.tokens.load().refresh_token == "RT"
    assert client.get("/api/gmail/verify").json() == {"ok": True, "email": "me@gmail.com", "messages_total": 3}


def test_callback_rejects_bad_state_and_replay(settings):
    app, client = make_app(settings, fake_google)
    assert "reason=invalid_state" in client.get("/api/gmail/callback", params={"code": "c", "state": "forged"}).headers["location"]
    state, ok = connect(app, client)
    assert "connect=success" in ok.headers["location"]
    assert "reason=invalid_state" in client.get("/api/gmail/callback", params={"code": "c", "state": state}).headers["location"]
    assert "reason=invalid_state" in client.get("/api/gmail/callback", params={"code": "c"}).headers["location"]


def test_callback_still_works_for_googles_cross_site_redirect(settings):
    app, client = make_app(settings, fake_google)
    state = parse_qs(urlparse(client.post("/api/gmail/authorize", headers=H).json()["authorization_url"]).query)["state"][0]
    r = client.get("/api/gmail/callback", params={"code": "CODE", "state": state}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 303 and "connect=success" in r.headers["location"]


def test_callback_user_denied_consent(settings):
    app, client = make_app(settings, fake_google)
    state = parse_qs(urlparse(client.post("/api/gmail/authorize", headers=H).json()["authorization_url"]).query)["state"][0]
    r = client.get("/api/gmail/callback", params={"error": "access_denied", "state": state})
    assert "reason=access_denied" in r.headers["location"] and app.state.ctx.tokens.load() is None


def test_callback_reports_gmail_api_disabled_and_stores_nothing(settings):
    def handler(req):
        if str(req.url).endswith("/users/me/profile"):
            return httpx.Response(403, json={"error": {"errors": [{"reason": "accessNotConfigured"}]}})
        return fake_google(req)

    app, client = make_app(settings, handler)
    _, cb = connect(app, client)
    assert "reason=gmail_api_disabled" in cb.headers["location"] and app.state.ctx.tokens.load() is None


def test_disconnect_revokes_and_deletes_local_tokens(settings):
    revoked = []

    def handler(req):
        if "revoke" in str(req.url):
            revoked.append(req.content.decode())
        return fake_google(req)

    app, client = make_app(settings, handler)
    connect(app, client)
    r = client.post("/api/gmail/disconnect", headers=H).json()
    assert r == {"disconnected": True, "local_tokens_deleted": True, "revoked_at_google": True}
    assert revoked == ["token=RT"] and app.state.ctx.tokens.load() is None


def test_verify_when_not_connected(settings):
    _, client = make_app(settings, fake_google)
    assert client.get("/api/gmail/verify").json() == {"ok": False, "code": "reauth_required"}


# --- phone number ------------------------------------------------------------------------------------------
def test_phone_setup_normalises_and_only_ever_returns_masked_numbers(settings):
    _, client = make_app(settings, fake_google)
    assert client.get("/api/phone").json()["configured"] is False
    r = client.put("/api/phone", headers=H, json={"old_number": OLD})
    assert r.status_code == 200 and r.json()["configured"] and r.json()["old_masked"].endswith("78")
    for form in ("+49 176 12345678", "0049176 12345678", "+4917612345678"):
        assert client.put("/api/phone", headers=H, json={"old_number": form}).json()["evidence_reset"] is False  # same number
    assert "176" not in client.get("/api/phone").text and "12345678" not in client.get("/api/phone").text


def test_phone_validation_rejects_bad_input_without_echoing_it(settings):
    _, client = make_app(settings, fake_google)
    r = client.put("/api/phone", headers=H, json={"old_number": "0176 99"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_old_number" and "0176 99" not in r.text
    assert client.put("/api/phone", headers=H, json={}).json()["detail"]["code"] == "old_number_required"
    too_long = "9" * 41
    r = client.put("/api/phone", headers=H, json={"old_number": too_long})
    assert r.status_code == 422 and too_long not in r.text  # pydantic's default 422 would echo it
    assert client.put("/api/phone", headers=H, json={"old_number": OLD, "new_number": OLD}).json()["detail"]["code"] == "numbers_identical"


def test_new_number_is_optional_and_can_be_cleared(settings):
    _, client = make_app(settings, fake_google)
    client.put("/api/phone", headers=H, json={"old_number": OLD})
    assert client.put("/api/phone", headers=H, json={"new_number": "0151 98765432"}).json()["new_masked"].endswith("32")
    assert client.put("/api/phone", headers=H, json={"new_number": ""}).json()["new_masked"] is None
    assert client.get("/api/phone").json()["old_masked"].endswith("78")  # old number kept


def test_changing_or_removing_the_old_number_invalidates_evidence_but_keeps_decisions(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    client.put("/api/phone", headers=H, json={"old_number": OLD})
    client.post("/api/scans", headers=H, json={"mode": "quick"})
    pp = next(a for a in client.get("/api/accounts").json()["accounts"] if a["domain"] == "paypal.com")
    client.patch(f"/api/accounts/{pp['id']}", headers=H, json={"migration_status": "needs_update"})
    assert pp["evidence"]

    changed = client.put("/api/phone", headers=H, json={"old_number": "0151 98765432"}).json()
    assert changed["evidence_reset"] is True
    pp2 = next(a for a in client.get("/api/accounts").json()["accounts"] if a["domain"] == "paypal.com")
    assert pp2["evidence"] == [] and pp2["migration_status"] == "needs_update"
    assert client.delete("/api/phone", headers=H).json() == {"deleted": True}
    assert client.get("/api/phone").json()["configured"] is False


# --- scans ----------------------------------------------------------------------------------------------------------
def test_scan_requires_connection(settings):
    _, client = make_app(settings, fake_google)
    r = client.post("/api/scans", headers=H)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_connected"


def test_scan_end_to_end_with_old_number_and_privacy(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    client.put("/api/phone", headers=H, json={"old_number": OLD})
    assert client.post("/api/scans", headers=H, json={"mode": "quick"}).status_code == 202

    scan = client.get("/api/scans/1").json()
    assert scan["status"] == "completed" and scan["mode"] == "quick" and scan["matching_enabled"] == 1
    assert scan["messages_examined"] == 3 and scan["accounts_found"] == 2

    data = client.get("/api/accounts").json()
    by = {a["domain"]: a for a in data["accounts"]}
    assert set(by) == {"paypal.com", "forum.org"}
    # PayPal showed a *different* full number: informational conflict, never a match
    assert by["paypal.com"]["level"] == "conflicting" and by["paypal.com"]["evidence"][0]["hint"] == "ends in 34"
    assert "does not prove" in by["paypal.com"]["explanation"]
    assert by["forum.org"]["level"] == "discovered"
    assert by["paypal.com"]["evidence"][0]["gmail_url"].endswith("#all/aaa111")
    assert by["paypal.com"]["settings_url"] == "https://www.paypal.com/myaccount/settings/" and by["forum.org"]["settings_url"] is None
    assert data["summary"]["levels"]["conflicting"] == 1

    raw = settings.db_path.read_bytes()
    for secret in (b"XYZZY", b"482913", b"5551234", b"12345678", b"1761234"):
        assert secret not in raw
    assert client.delete("/api/data", headers=H).json()["deleted_scans"] == 1
    assert client.get("/api/accounts").json()["accounts"] == [] and client.get("/api/scans").json() == []


def test_scan_modes_and_validation(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    assert client.post("/api/scans", headers=H, json={"mode": "bogus"}).status_code == 422
    assert client.post("/api/scans", headers=H, json={"mode": "historical", "period": "12m"}).json()["period"] == "12m"
    assert client.post("/api/scans", headers=H, json={"mode": "deep"}).json()["period"] == "all"
    assert client.post("/api/scans", headers=H, json={"mode": "quick", "period": "3y"}).json()["period"] is None


def test_scan_without_phone_number_runs_but_is_flagged(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    client.post("/api/scans", headers=H)
    assert client.get("/api/scans/1").json()["matching_enabled"] == 0
    pp = next(a for a in client.get("/api/accounts").json()["accounts"] if a["domain"] == "paypal.com")
    assert pp["level"] == "phone_related" and "no old number is configured" in pp["explanation"]


def test_scan_failure_is_recorded_with_safe_message(settings):
    def handler(req):
        if "/messages" in str(req.url):
            return httpx.Response(403, json={"error": {"errors": [{"reason": "accessNotConfigured"}]}})
        return fake_google(req)

    app, client = make_app(settings, handler)
    store_credentials(app)
    client.post("/api/scans", headers=H)
    scan = client.get("/api/scans/1").json()
    assert scan["status"] == "failed" and scan["error_code"] == "gmail_api_disabled"


def test_only_one_scan_at_a_time_and_cancel_needs_a_running_scan(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    app.state.ctx.repo.create_scan("quick", None, 10, False)  # leaves a 'running' scan
    r = client.post("/api/scans", headers=H)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "scan_running"
    assert client.post("/api/scans/1/cancel", headers=H).json()["detail"]["code"] == "not_running"


def test_cancel_endpoint_signals_a_running_scan(settings):
    import threading

    app, client = make_app(settings, fake_google)
    scan_id = app.state.ctx.repo.create_scan("deep", "all", 100, False)
    event = app.state.ctx.scan_controls[scan_id] = threading.Event()
    r = client.post(f"/api/scans/{scan_id}/cancel", headers=H)
    assert r.status_code == 200 and r.json()["id"] == scan_id and event.is_set()


def test_interrupted_scans_are_failed_on_startup(settings):
    app, client = make_app(settings, fake_google)
    app.state.ctx.repo.create_scan("deep", "all", 10, False)
    conn = sqlite3.connect(app.state.ctx.repo.db_path)  # the previous process died long ago: its heartbeat is stale
    conn.execute("UPDATE scans SET started_at='2020-01-01T00:00:00+00:00'")
    conn.commit()
    conn.close()
    with client:
        pass
    assert client.get("/api/scans/1").json()["error_code"] == "interrupted"


# --- migration tracker API ------------------------------------------------------------------------------------------
def test_account_tracker_endpoints(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    client.post("/api/scans", headers=H)
    accounts = client.get("/api/accounts").json()["accounts"]
    forum = next(a for a in accounts if a["domain"] == "forum.org")
    assert forum["migration_status"] == "not_reviewed"

    p = client.patch(f"/api/accounts/{forum['id']}", headers=H, json={"migration_status": "updated", "notes": "<b>done</b> Mar 2026"})
    assert p.json()["migration_status"] == "updated" and p.json()["notes"] == "<b>done</b> Mar 2026"  # stored verbatim, escaped by the UI
    assert client.patch(f"/api/accounts/{forum['id']}", headers=H, json={"migration_status": "weird"}).status_code == 422
    assert client.patch("/api/accounts/999", headers=H, json={"notes": "x"}).status_code == 404

    added = client.post("/api/accounts", headers=H, json={"domain": "https://www.Example.com"})
    assert added.status_code == 422
    added = client.post("/api/accounts", headers=H, json={"domain": "www.Example.com", "service_name": "Example"})
    assert added.status_code == 201 and added.json()["source"] == "manual" and added.json()["domain"] == "example.com"
    assert client.post("/api/accounts", headers=H, json={"domain": "not a domain"}).status_code == 422

    assert client.delete(f"/api/accounts/{added.json()['id']}", headers=H).json() == {"result": "deleted"}
    assert client.delete(f"/api/accounts/{forum['id']}", headers=H).json() == {"result": "dismissed"}
    listing = client.get("/api/accounts").json()
    assert all(a["domain"] != "forum.org" for a in listing["accounts"]) and listing["removed_count"] == 1
    assert any(a["dismissed"] for a in client.get("/api/accounts?include_dismissed=true").json()["accounts"])
    assert client.post(f"/api/accounts/{forum['id']}/restore", headers=H).json()["dismissed"] is False

    client.post("/api/scans", headers=H)  # rescan: decisions stay
    again = next(a for a in client.get("/api/accounts").json()["accounts"] if a["domain"] == "forum.org")
    assert again["migration_status"] == "updated"


def test_summary_progress_and_next_action_sequence(settings):
    app, client = make_app(settings, fake_google)
    assert client.get("/api/summary").json()["next_action"] == "setup_phone"
    client.put("/api/phone", headers=H, json={"old_number": OLD})
    assert client.get("/api/summary").json()["next_action"] == "connect_gmail"
    store_credentials(app)
    assert client.get("/api/summary").json()["next_action"] == "run_scan"
    client.post("/api/scans", headers=H)
    s = client.get("/api/summary").json()
    assert s["next_action"] == "continue_migration" and s["total"] == 2 and s["needs_review"] == 2 and s["progress_percent"] == 0
    accounts = client.get("/api/accounts").json()["accounts"]
    client.patch(f"/api/accounts/{accounts[0]['id']}", headers=H, json={"migration_status": "updated"})
    client.patch(f"/api/accounts/{accounts[1]['id']}", headers=H, json={"migration_status": "needs_update"})
    s = client.get("/api/summary").json()
    assert s["next_action"] == "continue_migration" and s["queue"]["remaining"] == 1 and s["progress_percent"] == 50 and s["resolved"] == 1
    client.patch(f"/api/accounts/{accounts[1]['id']}", headers=H, json={"migration_status": "no_longer_used"})
    s = client.get("/api/summary").json()
    assert s["next_action"] == "all_done" and s["progress_percent"] == 100 and s["last_scan"]["status"] == "completed"


# --- settings / deletion -----------------------------------------------------------------------------------------------------
def test_settings_roundtrip_and_coverage_doc(settings):
    _, client = make_app(settings, fake_google)
    s = client.get("/api/settings").json()
    assert s["scan_sample_size"] == 25 and s["message_limit"] == 20_000
    assert "Archived mail (All Mail)" in s["coverage"]["included"] and "Spam" in s["coverage"]["excluded"]
    out = client.put("/api/settings", headers=H, json={"scan_sample_size": 40, "message_limit": 5000}).json()
    assert out["scan_sample_size"] == 40 and out["message_limit"] == 5000
    assert client.put("/api/settings", headers=H, json={"scan_sample_size": 1}).status_code == 422
    assert client.put("/api/settings", headers=H, json={"message_limit": 10}).status_code == 422


def test_delete_everything_removes_database_content_phone_and_tokens(settings):
    app, client = make_app(settings, fake_google)
    connect(app, client)
    client.put("/api/phone", headers=H, json={"old_number": OLD})
    client.post("/api/scans", headers=H)
    client.post("/api/accounts", headers=H, json={"domain": "example.com"})
    out = client.delete("/api/data/all", headers=H).json()
    assert out == {"deleted": True, "local_tokens_deleted": True, "revoked_at_google": True, "phone_deleted": True}
    assert not settings.token_path.exists() and not settings.phone_path.exists()
    assert client.get("/api/accounts").json()["accounts"] == [] and client.get("/api/scans").json() == []
    assert client.get("/api/gmail/status").json()["connected"] is False and client.get("/api/phone").json()["configured"] is False


def test_scan_completes_when_some_gmail_searches_return_204_no_content(settings):
    """End-to-end regression for the reported bug, through the real client, engine and API."""
    def handler(req):
        url = str(req.url)
        if url.split("?")[0].endswith("/messages") and "account+recovery" in url.replace("%20", "+"):
            return httpx.Response(204)  # zero hits: empty body, exactly as Gmail answered the real account
        return fake_google(req)

    app, client = make_app(settings, handler)
    store_credentials(app)
    client.post("/api/scans", headers=H, json={"mode": "quick"})
    scan = client.get("/api/scans/1").json()
    assert scan["status"] == "completed" and scan["error_code"] is None and scan["messages_examined"] == 3


def test_api_rejection_shows_a_specific_message_and_leaks_nothing(settings, caplog):
    import logging

    caplog.set_level(logging.DEBUG)

    def handler(req):
        if "/messages" in str(req.url):
            return httpx.Response(400, json={"error": {"message": "echo: Bearer AT-SECRET"}})
        return fake_google(req)

    app, client = make_app(settings, handler)
    store_credentials(app, access_token="AT-SECRET")
    client.put("/api/phone", headers=H, json={"old_number": OLD})
    client.post("/api/scans", headers=H)
    scan = client.get("/api/scans/1").json()
    assert scan["error_code"] == "invalid_request" and "HTTP 400" in scan["error_message"]
    for needle in ("AT-SECRET", "12345678"):
        assert needle not in scan["error_message"] and needle not in caplog.text


# --- v0.3: outcomes, diagnostics, comprehensive option ------------------------------------------------------------------------
def test_scan_outcome_distinguishes_clean_completion_from_warnings(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    client.post("/api/scans", headers=H, json={"mode": "quick"})
    clean = client.get("/api/scans/1").json()
    assert clean["outcome"] == "completed" and clean["warnings"] == []
    assert clean["discovered"] == clean["messages_cached"] + clean["messages_examined"] + clean["messages_failed"] + clean["skipped_limit"]

    repo = app.state.ctx.repo
    warned = repo.create_scan("deep", "all", 100, True)
    repo.finish_scan(warned, "completed", warnings=["unreadable"])
    failed = repo.create_scan("deep", "all", 100, True)
    repo.finish_scan(failed, "failed", "rate_limited", "x")
    cancelled = repo.create_scan("deep", "all", 100, True)
    repo.finish_scan(cancelled, "cancelled")
    outcomes = {s["id"]: s["outcome"] for s in client.get("/api/scans").json()}
    assert outcomes[warned] == "completed_with_warnings" and outcomes[failed] == "failed" and outcomes[cancelled] == "cancelled"
    assert client.get("/api/summary").json()["last_scan"]["outcome"] == "cancelled"


def test_comprehensive_option_is_explicit_and_needs_history_mode(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    r = client.post("/api/scans", headers=H, json={"mode": "quick", "comprehensive": True})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "comprehensive_needs_history"
    assert client.post("/api/scans", headers=H, json={"mode": "historical"}).json()["comprehensive"] == 0  # never on by default
    ok = client.post("/api/scans", headers=H, json={"mode": "deep", "comprehensive": True})
    assert ok.status_code == 202 and ok.json()["comprehensive"] == 1 and client.get("/api/scans/2").json()["status"] == "completed"


def test_diagnostics_label_the_mailbox_total_and_cache_state(settings):
    app, client = make_app(settings, fake_google)
    d = client.get("/api/scans/diagnostics").json()  # not connected: no Gmail call, no guess
    assert d["mailbox_total"] is None and d["known_messages"] == 0 and d["estimated_minutes_comprehensive"] is None
    store_credentials(app)
    client.post("/api/scans", headers=H, json={"mode": "quick"})
    d = client.get("/api/scans/diagnostics").json()
    assert d["mailbox_total"] == 3 and d["cache"]["failed_pending_retry"] == 0
    assert d["known_messages"] == d["cache"]["analysed_current"] + d["cache"]["metadata_only"] + d["cache"]["not_account_related"] > 0
    assert d["estimated_minutes_comprehensive"] >= 1


def test_diagnostics_survives_a_gmail_error_without_leaking_it(settings):
    def handler(req):
        if str(req.url).endswith("/profile"):
            return httpx.Response(403, json={"error": {"errors": [{"reason": "insufficientPermissions"}], "message": "TOKEN-LEAK"}})
        return fake_google(req)

    app, client = make_app(settings, handler)
    store_credentials(app)
    r = client.get("/api/scans/diagnostics")
    assert r.status_code == 200 and r.json()["mailbox_total"] is None and r.json()["mailbox_total_error"] == "insufficient_permissions"
    assert "TOKEN-LEAK" not in r.text
