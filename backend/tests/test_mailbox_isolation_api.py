"""M4b: through the real API on a schema-8 database holding TWO mailboxes that both have PayPal. A decision, group update, quick-review
action, undo, dismissal or re-attribution in one mailbox must never touch the other. Also: the API contract the frontend relies on is
unchanged. Synthetic data only; disposable databases in temporary folders."""

import sqlite3
from pathlib import Path

import pytest

from app.db import SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE, init_db
from app.mail.keys import message_key
from tests import m2_scenarios as m2
from tests.conftest import make_app, store_credentials
from tests.m2_scenarios import Logged, api_settings
from tests.test_api import H, fake_google
from tests.test_migration_assistant import fnd
from tests.test_relay_attribution import BODY, SUBJECT, VINTED_RELAY
from tests.fakes import msg


def key2(native):
    return message_key("outlook", "box-2", native)


@pytest.fixture
def world(settings, monkeypatch):
    """Mailbox 1 (legacy Gmail) and mailbox 2 both have paypal.de + paypal.com, plus a few other services."""
    monkeypatch.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)
    init_db(settings.db_path, target_version=8)
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    repo = app.state.ctx.repo
    box = repo.create_mailbox("outlook", "box-2", "second@example.org")
    s1, s2 = repo.create_scan("deep", "all", 10, True), repo.create_scan("deep", "all", 10, True, mailbox_id=box)
    repo.finish_scan(s1, "completed")
    repo.finish_scan(s2, "completed")
    repo.save_findings(s1, [fnd("a0000001", "paypal.de", "PayPal"), fnd("a0000002", "paypal.com", "PayPal"), fnd("a0000003", "sparkasse.de", "Sparkasse")])
    repo.save_findings(s2, [fnd(key2("a0000001"), "paypal.de", "PayPal"), fnd(key2("a0000002"), "paypal.com", "PayPal"),
                            fnd(key2("a0000003"), "sparkasse.de", "Sparkasse")], mailbox_id=box)

    class World:
        pass

    w = World()
    w.app, w.client, w.repo, w.box = app, client, repo, box
    w.rows = lambda mailbox: {s["domain"]: s for s in repo.list_services(include_dismissed=True, mailbox_id=mailbox)}
    w.accounts = lambda: client.get("/api/accounts").json()["accounts"]
    return w


def api_row(w, mailbox, domain):
    sid = w.rows(mailbox)[domain]["id"]
    return next(a for a in w.accounts() if a["id"] == sid)


def patch(w, mailbox, domain, **body):
    return w.client.patch(f"/api/accounts/{w.rows(mailbox)[domain]['id']}", headers=H, json=body)


def state(w, mailbox):
    return {d: (s["migration_status"], s["notes"], s["importance_override"], s["confirmed"], s["dismissed"]) for d, s in w.rows(mailbox).items()}


# --- the contract the frontend relies on --------------------------------------------------------------------------------------------------
def test_the_accounts_api_has_the_same_shape_on_schema_8_and_exposes_no_mailbox_field(world, tmp_path):
    (tmp_path / "v7").mkdir()
    v7_app, v7_client = make_app(api_settings(str(tmp_path / "v7")), fake_google)
    v7_app.state.ctx.repo.save_findings(v7_app.state.ctx.repo.create_scan("deep", "all", 10, True), [fnd("a0000001", "paypal.de", "PayPal")])
    v7 = v7_client.get("/api/accounts").json()
    v8 = world.client.get("/api/accounts").json()
    assert set(v7["accounts"][0]) == set(v8["accounts"][0]) and "mailbox_id" not in v8["accounts"][0]
    assert set(v7) == set(v8) and set(v7["summary"]) == set(v8["summary"])
    assert world.client.get("/api/health").json()["schema_version"] == 8  # honest about the database actually in use
    assert "mailbox_id" not in world.client.get("/api/scans").json()[0]
    assert world.client.get("/api/gmail/status").json()["connected"] is True and world.client.get("/api/mailboxes").status_code == 200


def test_each_mailbox_has_its_own_vendor_group_and_queue_entry(world):
    accounts = world.accounts()
    paypals = [a for a in accounts if a["service_name"] == "PayPal"]
    assert len(paypals) == 4 and sum(1 for a in paypals if a["in_queue"]) == 2  # one head per mailbox
    owner = {s["id"]: mb for mb in (1, world.box) for s in world.rows(mb).values()}
    for a in paypals:
        assert {owner[m["id"]] for m in a["group_members"]} == {owner[a["id"]]}  # every group member is from the same mailbox


# --- decisions, groups, priority, quick review, undo ------------------------------------------------------------------------------------------
def test_a_group_status_change_stays_inside_its_mailbox(world):
    before2 = state(world, world.box)
    r = patch(world, 1, "paypal.de", migration_status="needs_update", apply_to_group=True)
    assert r.status_code == 200
    s1 = state(world, 1)
    assert s1["paypal.de"][0] == "needs_update" and s1["paypal.com"][0] == "needs_update"  # the group in mailbox 1 moved together, as before
    assert state(world, world.box) == before2  # and mailbox 2's identical vendor did not move at all


def test_a_group_priority_change_stays_inside_its_mailbox(world):
    r = patch(world, 1, "paypal.com", importance="critical", apply_to_group=True)
    assert r.status_code == 200
    assert world.rows(1)["paypal.de"]["importance_override"] == "critical" and world.rows(1)["paypal.com"]["importance_override"] == "critical"
    assert {s["importance_override"] for s in world.rows(world.box).values()} == {None}


def test_notes_and_confirmation_are_per_service_and_per_mailbox(world):
    patch(world, 1, "sparkasse.de", notes="mailbox one note", confirmed=True)
    assert state(world, world.box)["sparkasse.de"] == ("not_reviewed", "", None, False, False)
    assert api_row(world, 1, "sparkasse.de")["notes"] == "mailbox one note" and api_row(world, world.box, "sparkasse.de")["notes"] == ""


def test_quick_review_and_atomic_undo_never_touch_the_other_mailbox(world):
    before2 = state(world, world.box)
    head = api_row(world, 1, "paypal.de")
    r = patch(world, 1, "paypal.de", migration_status="not_linked", apply_to_group=True)
    assert r.status_code == 200 and state(world, 1)["paypal.com"][0] == "not_linked" and state(world, world.box) == before2
    steps = [{"id": i, "expect": "not_linked", "restore": "not_reviewed"} for i in [head["id"], *[m["id"] for m in head["group_members"]]]]
    undo = world.client.post("/api/accounts/undo-status", headers=H, json={"steps": steps})
    assert undo.status_code == 200 and len(undo.json()["restored"]) == 2 and undo.json()["conflicts"] == []
    assert state(world, 1)["paypal.de"][0] == "not_reviewed" and state(world, world.box) == before2
    # an undo step that points at the other mailbox's row can only act if that row really holds the expected status
    other = world.rows(world.box)["paypal.de"]["id"]
    step = {"steps": [{"id": other, "expect": "not_linked", "restore": "not_reviewed"}]}
    harmless = world.client.post("/api/accounts/undo-status", headers=H, json=step)
    assert harmless.json() == {"restored": [], "already": [other], "conflicts": []} and state(world, world.box) == before2
    patch(world, world.box, "paypal.de", migration_status="updated")  # a real decision there: a stray step must not override it
    refused = world.client.post("/api/accounts/undo-status", headers=H, json=step)
    assert refused.json()["conflicts"] == [other] and state(world, world.box)["paypal.de"][0] == "updated"


def test_dismissing_and_restoring_a_service_affects_only_that_row(world):
    dismissed = world.rows(1)["sparkasse.de"]["id"]
    assert world.client.delete(f"/api/accounts/{dismissed}", headers=H).json() == {"result": "dismissed"}
    assert world.rows(1)["sparkasse.de"]["dismissed"] and not world.rows(world.box)["sparkasse.de"]["dismissed"]
    assert next(a for a in world.accounts() if a["id"] == world.rows(world.box)["sparkasse.de"]["id"])["in_queue"] is True
    assert world.client.post(f"/api/accounts/{dismissed}/restore", headers=H).status_code == 200
    assert not world.rows(1)["sparkasse.de"]["dismissed"]


def test_deleting_scan_results_through_the_api_still_clears_everything_but_keeps_decided_services(world):
    patch(world, world.box, "sparkasse.de", migration_status="updated")
    assert world.client.delete("/api/data", headers=H).status_code == 200
    assert world.rows(world.box).keys() == {"sparkasse.de"}  # the one with a decision stays; undecided scan results are gone
    assert sqlite3.connect(world.repo.db_path).execute("SELECT COUNT(*) FROM findings").fetchone() == (0,)


# --- re-attribution and re-analysis ---------------------------------------------------------------------------------------------------------
def test_reattribution_is_refused_for_a_mailbox_without_a_provider_and_works_for_the_legacy_one(world):
    other = world.rows(world.box)["paypal.de"]["id"]
    r = world.client.post(f"/api/accounts/{other}/attribution", headers=H, json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mailbox_not_supported"
    fake = Logged([msg(1, "PayPal <service@paypal.de>", "Willkommen", "Hallo")])
    world.app.state.ctx.scan_client = lambda: fake
    legacy = world.rows(1)["paypal.de"]["id"]
    ok = world.client.post(f"/api/accounts/{legacy}/attribution", headers=H, json={})
    assert ok.status_code == 200 and ok.json()["service"]["domain"] == "paypal.de"


def test_reattribution_inside_a_mailbox_never_uses_the_other_mailboxes_services(world):
    repo = world.repo
    sid = repo.create_scan("deep", "all", 10, True)
    repo.finish_scan(sid, "completed")
    repo.save_findings(sid, [fnd("b0000001", "appleid.com", "Appleid")])
    repo.save_findings(sid, [fnd("b0000002", "vinted.de", "Vinted")])
    conn = sqlite3.connect(repo.db_path)
    conn.execute("UPDATE findings SET version = 5")
    conn.commit()
    conn.close()
    sid2 = repo.create_scan("deep", "all", 10, True, mailbox_id=world.box)
    repo.finish_scan(sid2, "completed")
    other_vinted = repo.save_findings(sid2, [fnd(key2("b0000002"), "vinted.de", "Vinted")], mailbox_id=world.box)
    assert other_vinted.created == ["vinted.de"]
    repo.update_service(world.rows(world.box)["vinted.de"]["id"], "updated", "mailbox two decision")
    world.client.put("/api/phone", headers=H, json={"old_number": "0176 12345699", "region": "DE"})
    fake = Logged([msg(0xb0000001, VINTED_RELAY, SUBJECT, BODY), msg(0xb0000002, "Vinted <info@vinted.de>", SUBJECT, BODY)])
    world.app.state.ctx.scan_client = lambda: fake
    appleid = world.rows(1)["appleid.com"]["id"]
    plan = world.client.post(f"/api/accounts/{appleid}/attribution", headers=H, json={}).json()
    assert plan["moves"] == 1 and plan["targets"][0]["exists"] is True and plan["targets"][0]["id"] == world.rows(1)["vinted.de"]["id"]  # mailbox 1's Vinted
    done = world.client.post(f"/api/accounts/{appleid}/attribution", headers=H, json={"confirm": True, "expect_moves": 1})
    assert done.status_code == 200
    two = world.rows(world.box)["vinted.de"]
    assert (two["migration_status"], two["notes"], len(two["evidence"])) == ("updated", "mailbox two decision", 1)  # untouched


def test_reanalysis_through_the_api_only_reads_the_legacy_mailbox(world):
    conn = sqlite3.connect(world.repo.db_path)
    conn.execute("UPDATE findings SET version = 0")
    conn.commit()
    conn.close()
    fake = Logged([msg(0xa0000001 + i, "PayPal <service@paypal.de>", "Willkommen", "Hallo") for i in range(3)])  # ids a0000001..a0000003
    world.app.state.ctx.scan_client = lambda: fake
    world.app.state.ctx.reanalysis_retry_pause = 0
    assert world.client.post("/api/reanalysis", headers=H, json={}).status_code == 202
    done = world.client.get("/api/reanalysis/current").json()
    assert done["total"] == 3 and done["failed"] == 0  # the three legacy findings, not the six findings of two mailboxes
    assert sorted(fake.full_calls) == ["a0000001", "a0000002", "a0000003"]  # and no namespaced key was ever sent to Gmail
