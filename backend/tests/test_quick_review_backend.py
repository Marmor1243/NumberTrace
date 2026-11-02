"""v0.4.6: the quick "Old number is not linked" flow and its undo run on the EXISTING PATCH API; no new endpoint or schema.
Synthetic data only."""

from tests.conftest import make_app
from tests.test_api import H, fake_google
from tests.test_migration_assistant import acc, add, fnd


def _setup(settings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, fnd("g0000001", "google.com", "Google"), fnd("w0000001", "whatsapp.com", "WhatsApp"))
    return client, acc(client, "google.com")["id"], acc(client, "whatsapp.com")["id"]


def test_not_linked_means_done_and_undo_restores_the_exact_previous_status_without_touching_notes_or_priority(settings):
    client, gid, _ = _setup(settings)
    client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "unable_to_verify", "notes": "ask support", "importance": "high"})
    r = client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "not_linked", "apply_to_group": False})
    assert r.json()["migration_status"] == "not_linked" and acc(client, "google.com")["queue_position"] is None  # finished: leaves the queue
    r = client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "unable_to_verify", "apply_to_group": False})  # the undo
    body = r.json()
    assert body["migration_status"] == "unable_to_verify" and acc(client, "google.com")["queue_position"] is not None  # back in the queue
    assert body["notes"] == "ask support" and body["importance"] == "high" and body["importance_override"] == "high"


def test_a_quick_decision_never_marks_an_account_updated_and_other_accounts_stay_untouched(settings):
    client, gid, wid = _setup(settings)
    client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "not_linked"})
    assert acc(client, "google.com")["migration_status"] == "not_linked"
    assert acc(client, "whatsapp.com")["migration_status"] == "not_reviewed"
    summary = client.get("/api/accounts").json()["summary"]["queue"]
    assert summary["updated"] == 0 and summary["not_linked"] == 1  # reviewed, but not "updated"


def test_group_decision_moves_only_siblings_with_the_same_status_and_undoing_the_rows_individually_is_exact(settings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, fnd("p0000001", "paypal.com", "PayPal"), fnd("p0000002", "paypal.de", "PayPal"))
    com, de = acc(client, "paypal.com"), acc(client, "paypal.de")
    head, other = (com, de) if com["in_queue"] else (de, com)
    client.patch(f"/api/accounts/{other['id']}", headers=H, json={"migration_status": "needs_update"})  # decided separately
    client.patch(f"/api/accounts/{head['id']}", headers=H, json={"migration_status": "not_linked", "apply_to_group": True})
    rows = {a["id"]: a["migration_status"] for a in client.get("/api/accounts").json()["accounts"]}
    assert rows[head["id"]] == "not_linked" and rows[other["id"]] == "needs_update"  # the sibling's own decision survives
    client.patch(f"/api/accounts/{head['id']}", headers=H, json={"migration_status": "not_reviewed", "apply_to_group": False})
    rows = {a["id"]: a["migration_status"] for a in client.get("/api/accounts").json()["accounts"]}
    assert rows[head["id"]] == "not_reviewed" and rows[other["id"]] == "needs_update"


# --- undo: atomic, idempotent, conflict-aware (the v0.4.6 fix for partial undo failures) --------------------------------------------
def _two(settings):
    client, gid, wid = _setup(settings)
    client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "unable_to_verify", "notes": "n-g", "importance": "critical"})
    client.patch(f"/api/accounts/{wid}", headers=H, json={"migration_status": "needs_update", "notes": "n-w"})
    for i in (gid, wid):
        client.patch(f"/api/accounts/{i}", headers=H, json={"migration_status": "not_linked"})
    return client, gid, wid


def _undo(client, *steps):
    return client.post("/api/accounts/undo-status", headers=H, json={"steps": [{"id": i, "expect": e, "restore": r} for i, e, r in steps]})


def test_undo_restores_every_row_in_one_request_and_keeps_notes_and_priority(settings):
    client, gid, wid = _two(settings)
    r = _undo(client, (gid, "not_linked", "unable_to_verify"), (wid, "not_linked", "needs_update"))
    assert r.status_code == 200 and r.json() == {"restored": [gid, wid], "already": [], "conflicts": []}
    g, w = acc(client, "google.com"), acc(client, "whatsapp.com")
    assert (g["migration_status"], w["migration_status"]) == ("unable_to_verify", "needs_update")
    assert (g["notes"], w["notes"], g["importance_override"]) == ("n-g", "n-w", "critical")


def test_repeating_an_undo_is_idempotent_and_never_a_conflict(settings):
    client, gid, wid = _two(settings)
    steps = ((gid, "not_linked", "unable_to_verify"), (wid, "not_linked", "needs_update"))
    _undo(client, *steps)  # e.g. the first answer was lost on the way back to the browser
    again = _undo(client, *steps).json()
    assert again == {"restored": [], "already": [gid, wid], "conflicts": []}
    assert acc(client, "google.com")["migration_status"] == "unable_to_verify"


def test_a_partly_restored_group_is_completed_by_a_retry(settings):
    client, gid, wid = _two(settings)
    client.patch(f"/api/accounts/{gid}", headers=H, json={"migration_status": "unable_to_verify"})  # an earlier attempt got this far
    r = _undo(client, (gid, "not_linked", "unable_to_verify"), (wid, "not_linked", "needs_update")).json()
    assert r == {"restored": [wid], "already": [gid], "conflicts": []}


def test_rows_changed_by_the_user_since_are_conflicts_and_stay_untouched(settings):
    client, gid, wid = _two(settings)
    client.patch(f"/api/accounts/{wid}", headers=H, json={"migration_status": "updated"})  # a genuine later decision
    r = _undo(client, (gid, "not_linked", "unable_to_verify"), (wid, "not_linked", "needs_update")).json()
    assert r == {"restored": [gid], "already": [], "conflicts": [wid]}
    assert acc(client, "whatsapp.com")["migration_status"] == "updated"
    assert _undo(client, (999999, "not_linked", "needs_update")).json()["conflicts"] == [999999]  # unknown rows never created or touched


def test_the_undo_is_all_or_nothing_when_the_database_fails_midway(settings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, fnd("g0000001", "google.com", "Google"), fnd("w0000001", "whatsapp.com", "WhatsApp"))
    repo = app.state.ctx.repo
    a, b = acc(client, "google.com")["id"], acc(client, "whatsapp.com")["id"]
    for i in (a, b):
        repo.update_service(i, "not_linked")
    import sqlite3

    import pytest
    with pytest.raises(sqlite3.IntegrityError):  # the second step cannot be applied (NOT NULL), so the first must roll back too
        repo.restore_statuses([(a, "not_linked", "needs_update"), (b, "not_linked", None)])  # type: ignore[list-item]
    assert {s["domain"]: s["migration_status"] for s in repo.list_services()} == {"google.com": "not_linked", "whatsapp.com": "not_linked"}


def test_undo_endpoint_validates_input_and_requires_the_local_header(settings):
    client, gid, _ = _two(settings)
    assert client.post("/api/accounts/undo-status", json={"steps": [{"id": gid, "expect": "not_linked", "restore": "needs_update"}]}).status_code in (400, 403)
    assert _undo(client, (gid, "not_linked", "bogus")).status_code == 422
    assert client.post("/api/accounts/undo-status", headers=H, json={"steps": []}).status_code == 422
    assert acc(client, "google.com")["migration_status"] == "not_linked"
