"""v0.4.1: the browser could not save anything because CORS rejected PATCH; Step 2 status transitions; vendor grouping."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.analysis.models import EmailKind
from tests.conftest import make_app
from tests.test_api import H, fake_google
from tests.test_migration_assistant import acc, add, fnd

ORIGIN = "http://localhost:5173"


# --- CORS: the regression that made the wizard (and the Accounts status dropdown) silently do nothing ---------------------------
@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
def test_browser_preflight_is_accepted_for_every_method_the_frontend_uses(settings, method):
    _, client = make_app(settings, fake_google)
    r = client.options("/api/accounts/1", headers={"Origin": ORIGIN, "Access-Control-Request-Method": method,
                                                    "Access-Control-Request-Headers": "content-type,x-numbertrace"})
    assert r.status_code == 200, r.text  # a real browser sends this before PATCH/PUT/DELETE and aborts on anything else
    assert method in r.headers["access-control-allow-methods"]
    assert r.headers["access-control-allow-origin"] == ORIGIN
    assert "x-numbertrace" in r.headers["access-control-allow-headers"].lower()


def test_every_http_method_in_the_frontend_api_client_is_allowed_by_cors(settings):
    source = (Path(__file__).parents[2] / "frontend" / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
    used = set(re.findall(r'method: "([A-Z]+)"', source)) | {"GET"}
    assert {"PATCH", "PUT", "POST", "DELETE"} <= used  # the scan covers what it should
    _, client = make_app(settings, fake_google)
    for method in used:
        r = client.options("/api/health", headers={"Origin": ORIGIN, "Access-Control-Request-Method": method})
        assert r.status_code == 200, f"CORS would block {method} from the browser"


def test_preflight_is_still_refused_for_foreign_origins_and_unknown_methods(settings):
    _, client = make_app(settings, fake_google)
    bad = client.options("/api/accounts/1", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "PATCH"})
    assert bad.status_code in (400, 403) and "access-control-allow-origin" not in bad.headers  # refused, never granted
    assert client.options("/api/accounts/1", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "TRACE"}).status_code == 400


def test_a_cross_origin_patch_from_the_frontend_origin_works_end_to_end(settings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, fnd("g0000001", "google.com", "Google"))
    gid = acc(client, "google.com")["id"]
    r = client.patch(f"/api/accounts/{gid}", headers={**H, "Origin": ORIGIN}, json={"migration_status": "needs_update"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == ORIGIN
    assert r.json()["migration_status"] == "needs_update"


# --- Step 2: the three answers, persistence, undo ---------------------------------------------------------------------------------
def _google(settings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, fnd("g0000001", "google.com", "Google"), fnd("w0000001", "whatsapp.com", "WhatsApp"))
    return app, client, acc(client, "google.com")["id"], acc(client, "whatsapp.com")["id"]


def test_step_two_answers_set_the_right_status_and_queue_membership(settings):
    app, client, gid, wid = _google(settings)
    patch = lambda i, s: client.patch(f"/api/accounts/{i}", headers=H, json={"migration_status": s}).json()  # noqa: E731
    queue = lambda: client.get("/api/accounts").json()["summary"]["queue"]  # noqa: E731
    assert queue()["remaining"] == 2

    assert patch(gid, "needs_update")["migration_status"] == "needs_update"
    q = queue()
    assert q["remaining"] == 2 and q["needs_update"] == 1 and q["reviewed"] == 1 and q["resolved"] == 0 and q["updated"] == 0  # never "updated"

    assert patch(gid, "not_linked")["migration_status"] == "not_linked"
    q = queue()
    assert q["remaining"] == 1 and q["not_linked"] == 1 and q["resolved"] == 1 and q["updated"] == 0  # finished, but not "migrated"
    assert acc(client, "google.com")["queue_position"] is None

    assert patch(gid, "unable_to_verify")["migration_status"] == "unable_to_verify"
    q = queue()
    assert q["remaining"] == 2 and q["unable_to_verify"] == 1 and q["resolved"] == 0  # still in the queue, not counted as migrated
    assert acc(client, "google.com")["queue_position"] is not None

    assert patch(gid, "not_reviewed")["migration_status"] == "not_reviewed"  # undo
    assert queue()["reviewed"] == 0


def test_decisions_are_stored_in_sqlite_and_survive_a_backend_restart(settings):
    app, client, gid, wid = _google(settings)
    client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "needs_update", "notes": "check recovery phone"})
    client.patch(f"/api/accounts/{wid}", headers=H, json={"migration_status": "not_linked"})
    app2, client2 = make_app(settings, fake_google)  # same data directory = a restart or a browser refresh
    again = {a["domain"]: a for a in client2.get("/api/accounts").json()["accounts"]}
    assert (again["google.com"]["migration_status"], again["google.com"]["notes"]) == ("needs_update", "check recovery phone")
    assert again["whatsapp.com"]["migration_status"] == "not_linked"


def test_each_account_keeps_its_own_state(settings):
    app, client, gid, wid = _google(settings)
    client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "updated"})
    assert acc(client, "whatsapp.com")["migration_status"] == "not_reviewed"


def test_invalid_status_is_rejected_with_an_error_not_silently(settings):
    app, client, gid, _ = _google(settings)
    r = client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "done"})
    assert r.status_code == 422
    assert client.patch("/api/accounts/9999", headers=H, json={"migration_status": "updated"}).status_code == 404
    assert acc(client, "google.com")["migration_status"] == "not_reviewed"


# --- duplicate vendor rows (paypal.com + paypal.de) ------------------------------------------------------------------------------
def _paypal(settings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, fnd("p0000001", "paypal.com", "PayPal"), fnd("p0000002", "paypal.de", "PayPal"),
        fnd("p0000003", "paypal.de", "PayPal", EmailKind.VERIFICATION, context="security_2fa"),
        fnd("m0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"),
        fnd("m0000002", "mystery.org", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    return app, client


def test_same_vendor_rows_share_one_queue_entry_without_losing_anything(settings):
    app, client = _paypal(settings)
    body = client.get("/api/accounts").json()
    rows = {a["domain"]: a for a in body["accounts"]}
    assert len(rows["paypal.com"]["evidence"]) + len(rows["paypal.de"]["evidence"]) == 3  # every finding is still there
    in_queue = [a for a in body["accounts"] if a["domain"].startswith("paypal") and a["in_queue"]]
    assert len(in_queue) == 1 and in_queue[0]["domain"] == "paypal.de"  # the better-evidenced row represents the vendor
    other = rows["paypal.com"]
    assert other["grouped_under"] == in_queue[0]["id"] and other["in_queue"] is False and other["queue_position"] is None
    assert [m["domain"] for m in in_queue[0]["group_members"]] == ["paypal.com"]  # enough information to tell them apart
    q = body["summary"]["queue"]
    assert q["remaining"] == 3 and q["critical_remaining"] == 1  # PayPal counts once; the two unknown services stay separate


def test_unknown_services_never_group_even_with_the_same_name(settings):
    app, client = _paypal(settings)
    rows = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    assert rows["mystery.example"]["grouped_under"] is None and rows["mystery.org"]["grouped_under"] is None
    assert rows["mystery.example"]["in_queue"] and rows["mystery.org"]["in_queue"]


def test_decision_on_the_group_applies_to_untouched_siblings_only_and_is_undoable(settings):
    app, client = _paypal(settings)
    rows = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    de, com = rows["paypal.de"], rows["paypal.com"]
    client.patch(f"/api/accounts/{com['id']}", headers=H, json={"notes": "my own note on .com"})
    r = client.patch(f"/api/accounts/{de['id']}", headers=H, json={"migration_status": "updated", "apply_to_group": True})
    assert r.json()["migration_status"] == "updated"
    after = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    assert after["paypal.com"]["migration_status"] == "updated" and after["paypal.com"]["notes"] == "my own note on .com"
    assert client.get("/api/accounts").json()["summary"]["queue"]["updated"] == 1  # one vendor, one update
    client.patch(f"/api/accounts/{de['id']}", headers=H, json={"migration_status": "needs_update", "apply_to_group": True})  # correction
    assert {a["domain"]: a["migration_status"] for a in client.get("/api/accounts").json()["accounts"] if a["domain"].startswith("paypal")} == {
        "paypal.de": "needs_update", "paypal.com": "needs_update"}


def test_a_sibling_you_decided_separately_is_never_overwritten(settings):
    app, client = _paypal(settings)
    rows = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    client.patch(f"/api/accounts/{rows['paypal.com']['id']}", headers=H, json={"migration_status": "no_longer_used"})
    client.patch(f"/api/accounts/{rows['paypal.de']['id']}", headers=H, json={"migration_status": "needs_update", "apply_to_group": True})
    after = {a["domain"]: a["migration_status"] for a in client.get("/api/accounts").json()["accounts"]}
    assert after["paypal.com"] == "no_longer_used" and after["paypal.de"] == "needs_update"


def test_without_apply_to_group_siblings_are_untouched(settings):
    app, client = _paypal(settings)
    rows = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    client.patch(f"/api/accounts/{rows['paypal.de']['id']}", headers=H, json={"migration_status": "updated"})
    assert acc(client, "paypal.com")["migration_status"] == "not_reviewed"


def test_representative_is_the_member_that_still_needs_work(settings):
    app, client = _paypal(settings)
    rows = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    client.patch(f"/api/accounts/{rows['paypal.de']['id']}", headers=H, json={"migration_status": "updated"})  # .de done, .com not
    now = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    assert now["paypal.com"]["in_queue"] is True and now["paypal.de"]["grouped_under"] == now["paypal.com"]["id"]  # open work stays visible
