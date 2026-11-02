"""v0.4.5: manual priority has four levels (low / medium / high / critical) plus "automatic". Synthetic data only.

The column was always able to hold all four values; "Mark important" stored critical and "Mark unimportant" stored low.
These tests pin that existing overrides keep their effective level, that nothing but the override changes, and that
vendors with several rows (paypal.com + paypal.de) are handled predictably."""

import sqlite3
from datetime import UTC, datetime

import pytest

from app.analysis.models import EmailKind, Finding
from app.analysis.models import EvidenceLevel as L
from app.db import init_db
from app.services.repository import Repository
from tests.conftest import make_app
from tests.test_api import H, fake_google
from tests.test_migration_assistant import acc, add, fnd, svc

LEVELS = ["low", "medium", "high", "critical"]


def build(settings, *findings):
    app, client = make_app(settings, fake_google)
    add(app.state.ctx.repo, *findings)
    return app, client


def patch(client, account, **body):
    return client.patch(f"/api/accounts/{account['id']}", headers=H, json=body)


def queue_domains(client):
    accounts = client.get("/api/accounts").json()["accounts"]
    return [a["domain"] for a in sorted((a for a in accounts if a["queue_position"]), key=lambda a: a["queue_position"])]


@pytest.mark.parametrize("level", LEVELS)
def test_each_of_the_four_levels_can_be_set_and_is_reported_as_a_user_decision(settings, level):
    _, client = build(settings, fnd("g0000001", "google.com", "Google"))  # automatically critical (registry)
    g = acc(client, "google.com")
    r = patch(client, g, importance=level).json()
    assert (r["importance"], r["importance_source"], r["importance_override"]) == (level, "user", level)
    assert r["importance_reason"] == f"You set this priority to {level}."
    again = acc(client, "google.com")  # persisted, not just echoed
    assert (again["importance"], again["importance_override"]) == (level, level)


def test_reset_to_automatic_restores_the_rule_based_priority_and_shows_it_while_overridden(settings):
    _, client = build(settings, fnd("g0000001", "google.com", "Google"), fnd("m0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    g = acc(client, "google.com")
    assert (g["automatic_importance"], g["importance_source"]) == ("critical", "registry")
    r = patch(client, g, importance="low").json()
    # while overridden, the response still says what "automatic" would be, so the editor can show it
    assert (r["importance"], r["automatic_importance"]) == ("low", "critical") and r["automatic_reason"]
    r = patch(client, g, importance="auto").json()
    assert (r["importance"], r["importance_override"], r["importance_source"]) == ("critical", None, "registry")
    m = acc(client, "mystery.example")
    assert (m["importance"], m["automatic_importance"]) == ("low", "low")  # automatic rules keep working for other accounts


def test_invalid_priority_values_are_rejected_by_the_server_and_nothing_changes(settings):
    _, client = build(settings, fnd("g0000001", "google.com", "Google"))
    g = acc(client, "google.com")
    patch(client, g, importance="medium")
    for bad in ["urgent", "Critical", "", "5", 3, ["high"], {"level": "high"}, "none"]:
        assert patch(client, g, importance=bad).status_code == 422, bad
    assert acc(client, "google.com")["importance_override"] == "medium"


def test_changing_priority_changes_nothing_else(settings):
    _, client = build(settings, fnd("g0000001", "google.com", "Google"))
    g = acc(client, "google.com")
    patch(client, g, migration_status="needs_update", notes="keep me", confirmed=True)
    client.put("/api/findings/g0000001/feedback", headers=H, json={"verdict": "relevant"})
    patch(client, g, importance="high")
    patch(client, g, importance="auto")
    a = acc(client, "google.com")
    assert (a["migration_status"], a["notes"], a["confirmed"]) == ("needs_update", "keep me", True)
    assert a["evidence"][0]["feedback"] == "relevant" and len(a["evidence"]) == 1


def test_existing_important_and_unimportant_overrides_keep_their_effective_level_through_upgrade_scans_and_reanalysis(tmp_path):
    path = tmp_path / "n.db"
    init_db(path)
    repo = Repository(path)
    add(repo, fnd("a0000001", "alpha.example", "Alpha"), fnd("b0000001", "beta.example", "Beta"))
    repo.update_service(svc(repo, "alpha.example")["id"], importance_override="critical")  # was "Mark important"
    repo.update_service(svc(repo, "beta.example")["id"], importance_override="low")  # was "Mark unimportant"
    init_db(path)  # an upgrade run: no schema change, nothing touched
    assert sqlite3.connect(path).execute("PRAGMA user_version").fetchone()[0] == 7
    add(repo, fnd("a0000002", "alpha.example", "Alpha"), fnd("b0000002", "beta.example", "Beta"))  # a later scan
    f = fnd("a0000001", "alpha.example", "Alpha", EmailKind.SECURITY, L.EXACT, "security_2fa", "exact_number_match")
    repo.replace_findings([f])  # a re-analysis
    assert [(s["domain"], s["importance_override"]) for s in repo.list_services()] == [("alpha.example", "critical"), ("beta.example", "low")]


def test_queue_order_follows_the_manual_level_and_reordering_keeps_every_decision(settings):
    _, client = build(settings, fnd("g0000001", "google.com", "Google"), fnd("s0000001", "sparkasse.de", "Sparkasse"),
                      fnd("n0000001", "netflix.com", "Netflix"), fnd("m0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))
    before = queue_domains(client)
    assert before[-1] == "mystery.example"
    mystery = acc(client, "mystery.example")
    patch(client, mystery, importance="critical")
    order = client.get("/api/accounts").json()
    positions = {a["domain"]: a["queue_position"] for a in order["accounts"]}
    assert positions["mystery.example"] <= 4 and positions["mystery.example"] < positions["netflix.com"]  # no longer last
    patch(client, mystery, importance="medium")
    q = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
    assert q["mystery.example"]["importance"] == "medium" and q["netflix.com"]["queue_position"] is not None
    summary = client.get("/api/accounts").json()["summary"]["queue"]
    assert summary["critical_remaining"] == sum(1 for a in q.values() if a["queue_position"] and a["importance"] == "critical")  # dashboard counts follow overrides


def test_the_priority_filter_data_reflects_overrides(settings):
    _, client = build(settings, fnd("g0000001", "google.com", "Google"))
    patch(client, acc(client, "google.com"), importance="medium")
    assert acc(client, "google.com")["importance"] == "medium"  # what the Accounts priority filter and sort read


# --- vendors with several rows ----------------------------------------------------------------------------------------------
def paypal(client):
    rows = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"] if a["domain"].startswith("paypal")}
    return rows["paypal.de"], rows["paypal.com"]


def two_paypals(settings):
    return build(settings, fnd("p0000001", "paypal.de", "PayPal"), fnd("p0000002", "paypal.com", "PayPal"), fnd("o0000001", "mystery.example", "Mystery", EmailKind.ACCOUNT_ACTIVITY, context="unknown"))


def test_group_members_report_their_own_priority(settings):
    _, client = two_paypals(settings)
    de, com = paypal(client)
    assert de["group_members"][0]["importance"] == "critical" and de["group_members"][0]["importance_source"] == "registry"


def test_apply_to_group_sets_the_vendor_priority_and_leaves_unrelated_accounts_alone(settings):
    _, client = two_paypals(settings)
    de, com = paypal(client)
    r = patch(client, de, importance="medium", apply_to_group=True).json()
    assert r["group_skipped"] == []
    de, com = paypal(client)
    assert (de["importance"], com["importance"]) == ("medium", "medium")
    assert de["importance_source"] == com["importance_source"] == "user"
    assert acc(client, "mystery.example")["importance_override"] is None  # nothing unrelated changed
    patch(client, de, importance="auto", apply_to_group=True)
    de, com = paypal(client)
    assert (de["importance_override"], com["importance_override"]) == (None, None)  # reset applies to the vendor too


def test_without_apply_to_group_only_this_row_changes_and_the_vendor_shows_its_more_important_row(settings):
    _, client = two_paypals(settings)
    de, com = paypal(client)
    patch(client, de, importance="low")
    de, com = paypal(client)
    assert (de["importance"], com["importance"]) == ("low", "critical")
    assert com["in_queue"] is True and de["in_queue"] is False  # the queue entry is the vendor's most important row


def test_a_sibling_you_decided_separately_is_not_overwritten_and_the_conflict_is_reported(settings):
    _, client = two_paypals(settings)
    de, com = paypal(client)
    patch(client, com, importance="high")  # your own decision on the .com row
    r = patch(client, de, importance="low", apply_to_group=True).json()
    assert r["group_skipped"] == [{"id": com["id"], "domain": "paypal.com", "importance": "high"}]
    de, com = paypal(client)
    assert (de["importance_override"], com["importance_override"]) == ("low", "high")  # predictable: nothing silently replaced


def test_no_op_group_apply_when_the_value_does_not_change(settings):
    _, client = two_paypals(settings)
    de, com = paypal(client)
    patch(client, de, importance="high")
    r = patch(client, de, importance="high", apply_to_group=True).json()  # same value again: siblings untouched
    assert r["group_skipped"] == []
    assert paypal(client)[1]["importance_override"] is None
