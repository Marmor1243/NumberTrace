"""v0.3.2: per-service re-analysis of stale findings. Synthetic data only; Gmail is a test double."""

import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from app.analysis.models import EmailKind, EvidenceLevel, Finding
from app.services.repository import Repository
from tests.conftest import make_app, store_credentials
from tests.fakes import FakeGmail, msg
from tests.test_api import H, fake_google
from tests.test_context import AMAZON, GASTRO, GASTRO_BODY, SHOP_BODY

OLD = "0176 12345678"  # synthetic
TITLES = ["Geliefert", "In Zustellung", "Versendet", "Bestellt"]


class GatedFake(FakeGmail):
    """Full-message reads wait on a gate so a re-analysis can be observed (and cancelled) while it runs."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()

    def get_message(self, mid):
        self.entered.set()
        self.gate.wait(15)
        return super().get_message(mid)


def build(settings, extra_amazon=0, fake_cls=FakeGmail):
    """4 Amazon delivery mails (+extra) and 1 Gastronovi reservation, stored the way v0.3 stored them: stale."""
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    ctx = app.state.ctx
    client.put("/api/phone", headers=H, json={"old_number": OLD, "region": "DE"})
    messages = [msg(i + 1, AMAZON, f'{TITLES[i % 4]}: "RISEOFLE 180cm Handy Stativ..."', SHOP_BODY) for i in range(4 + extra_amazon)]
    n = len(messages)
    messages.append(msg(n + 1, GASTRO, "Ihre Reservierung bei Zur Linde", GASTRO_BODY))
    messages.append(msg(n + 2, "Bank <security@bank.de>", "Security alert", "Code by SMS to your phone number ending in 5678. Two-step verification."))
    fake = fake_cls(messages)
    ctx.scan_client = lambda: fake
    ctx.reanalysis_retry_pause = 0  # no waiting before the single retry round in tests
    sid = ctx.repo.create_scan("deep", "all", 10, True)
    ctx.repo.finish_scan(sid, "completed")
    conn = sqlite3.connect(ctx.repo.db_path)
    now = "2026-10-31T10:00:00+00:00"
    for svc_id, (dom, name) in enumerate([("amazon.de", "Amazon"), ("gastronovi.com", "Gastronovi"), ("bank.de", "Bank")], start=1):
        conn.execute("INSERT INTO services (id,domain,service_name,source,created_at,updated_at) VALUES (?,?,?,?,?,?)", (svc_id, dom, name, "scan", now, now))
    for i in range(4 + extra_amazon):
        conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (messages[i]["id"], 1, sid, 3, "account_activity", "phone_related", "phone_mentioned_in_account_email", messages[i]["subject"], "2026-05-01"))
    conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 (messages[n]["id"], 2, sid, 3, "security", "exact", "exact_number_match", "Reservierung", "2026-05-02"))
    conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 (messages[n + 1]["id"], 3, sid, 3, "security", "partial", "partial_number_match", "Security alert", "2026-05-03"))
    conn.commit()
    conn.close()
    return app, client, ctx, fake, messages


def account(client, domain):
    return next(a for a in client.get("/api/accounts").json()["accounts"] if a["domain"] == domain)


def reanalyse(client, service_id=None):
    return client.post("/api/reanalysis", headers=H, json={"service_id": service_id})


def test_before_state_is_what_the_user_sees_today(settings):
    _, client, *_ = build(settings)
    a, g = account(client, "amazon.de"), account(client, "gastronovi.com")
    assert a["needs_reanalysis"] and a["stale_count"] == 4 and a["relevance"] == "low"
    assert g["needs_reanalysis"] and g["context"] == "unknown"


def test_amazon_delivery_notifications_with_handy_are_reclassified_as_ordinary_mail(settings):
    _, client, ctx, fake, _m = build(settings)
    r = reanalyse(client, 1)
    assert r.status_code == 202
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed" and job["total"] == 4 and job["reanalysed"] == 4 and job["failed"] == 0
    a = account(client, "amazon.de")
    assert a["level"] == "discovered" and a["relevance"] == "none" and a["context"] == "transaction"
    assert a["needs_reanalysis"] is False and a["stale_count"] == 0  # label removed: every required message was re-read
    assert {e["context"] for e in a["evidence"]} == {"transaction"} and not any(e["stale"] for e in a["evidence"])
    assert "re-read with the current rules" in a["evidence"][0]["explanation"]


def test_gastronovi_reservation_becomes_exact_match_in_a_transaction_context_with_low_relevance(settings):
    _, client, *_ = build(settings)
    reanalyse(client, 2)
    g = account(client, "gastronovi.com")
    assert (g["match"], g["context"], g["relevance"]) == ("exact", "transaction", "low")
    assert g["needs_reanalysis"] is False and "usually one-off" in g["evidence"][0]["explanation"]


def test_only_the_chosen_services_messages_are_read_and_no_mailbox_scan_happens(settings):
    _, client, ctx, fake, messages = build(settings)
    reanalyse(client, 2)
    assert fake.full_calls == [messages[4]["id"]]  # just the Gastronovi message
    assert fake.list_calls == 0 and fake.metadata_calls == [] and fake.seen_queries == []
    assert account(client, "amazon.de")["needs_reanalysis"] is True  # other services untouched
    assert len(ctx.repo.list_scans()) == 1  # no scan record was created


def test_migration_status_notes_and_feedback_survive(settings):
    _, client, ctx, fake, messages = build(settings)
    client.patch("/api/accounts/2", headers=H, json={"migration_status": "needs_update", "notes": "keep me"})
    client.put(f"/api/findings/{messages[4]['id']}/feedback", headers=H, json={"verdict": "relevant"})
    reanalyse(client, 2)
    g = account(client, "gastronovi.com")
    assert (g["migration_status"], g["notes"]) == ("needs_update", "keep me")
    assert g["evidence"][0]["feedback"] == "relevant" and g["relevance"] == "high"  # the user's verdict still decides ranking
    assert g["needs_reanalysis"] is False


def test_message_no_longer_in_gmail_keeps_the_old_finding_and_the_flag(settings):
    _, client, ctx, fake, messages = build(settings)
    fake.fail_full[messages[0]["id"]] = "not_found"  # deleted since
    reanalyse(client, 1)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed_with_warnings" and job["unavailable"] == 1 and job["reanalysed"] == 3 and job["failed"] == 0
    a = account(client, "amazon.de")
    assert a["stale_count"] == 1  # one old finding remains, still flagged
    kept = next(e for e in a["evidence"] if e["stale"])
    assert kept["level"] == "phone_related"  # nothing was erased because Gmail no longer has the mail
    assert len(a["evidence"]) == 4


def test_partial_failure_updates_what_it_could_and_reports_an_actionable_error(settings):
    _, client, ctx, fake, messages = build(settings)
    fake.fail_full[messages[1]["id"]] = "gmail_unavailable"
    reanalyse(client, 1)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "completed_with_warnings" and job["failed"] == 1 and job["reanalysed"] == 3
    assert "try again" in job["error_message"].lower()
    a = account(client, "amazon.de")
    assert a["stale_count"] == 1  # only the failed message is still flagged
    # a second attempt succeeds and clears the flag
    del fake.fail_full[messages[1]["id"]]
    assert reanalyse(client, 1).status_code == 202
    assert account(client, "amazon.de")["stale_count"] == 0


def test_fatal_auth_error_fails_the_job_and_erases_nothing(settings):
    _, client, ctx, fake, messages = build(settings)
    for m in messages[:4]:
        fake.fail_full[m["id"]] = "unauthorized"
    reanalyse(client, 1)
    job = client.get("/api/reanalysis/current").json()
    assert job["status"] == "failed" and job["error_code"] == "unauthorized" and "reconnect" in job["error_message"].lower()
    a = account(client, "amazon.de")
    assert a["stale_count"] == 4 and len(a["evidence"]) == 4


def test_duplicate_and_conflicting_requests_are_refused(settings):
    app, client, ctx, fake, _m = build(settings, fake_cls=GatedFake)
    fake.gate.clear()
    first = threading.Thread(target=lambda: reanalyse(client, 1), daemon=True)
    first.start()
    assert fake.entered.wait(10)
    try:
        other = TestClient(app, base_url="http://127.0.0.1:8000")
        running = other.get("/api/reanalysis/current").json()
        assert running["status"] == "running" and running["total"] == 4
        again = other.post("/api/reanalysis", headers=H, json={"service_id": 1})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "reanalysis_running"
        assert other.post("/api/reanalysis", headers=H, json={"service_id": 2}).status_code == 409  # any second job
    finally:
        fake.gate.set()
        first.join(15)
    assert client.get("/api/reanalysis/current").json()["status"] == "completed"
    nothing = reanalyse(client, 1)
    assert nothing.status_code == 409 and nothing.json()["detail"]["code"] == "nothing_to_reanalyse"


def test_requests_are_validated_and_guarded(settings):
    app, client, ctx, fake, _m = build(settings)
    assert reanalyse(client, 999).status_code == 404
    assert client.post("/api/reanalysis", json={"service_id": 1}).status_code == 403  # CSRF header required
    ctx.repo.create_scan("deep", "all", 10, False)  # a scan is running
    r = reanalyse(client, 1)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "scan_running"


def test_not_connected_is_reported(settings):
    app, client = make_app(settings, fake_google)
    r = reanalyse(client)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_connected"


def test_cancelling_keeps_finished_chunks_and_leaves_the_rest_flagged(settings):
    app, client, ctx, fake, _m = build(settings, extra_amazon=24, fake_cls=GatedFake)  # 28 amazon -> two chunks
    fake.gate.clear()
    t = threading.Thread(target=lambda: reanalyse(client, 1), daemon=True)
    t.start()
    assert fake.entered.wait(10)
    job = client.get("/api/reanalysis/current").json()
    r = client.post(f"/api/reanalysis/{job['id']}/cancel", headers=H)
    assert r.status_code == 200 and r.json()["cancel_requested"] is True and r.json()["status"] == "running"
    fake.gate.set()
    t.join(15)
    done = client.get("/api/reanalysis/current").json()
    assert done["status"] == "cancelled" and 0 < done["reanalysed"] < 28
    a = account(client, "amazon.de")
    assert 0 < a["stale_count"] < 28 and len(a["evidence"]) == 28
    assert client.post(f"/api/reanalysis/{job['id']}/cancel", headers=H).status_code == 409


def test_all_stale_findings_job_covers_every_service(settings):
    _, client, ctx, fake, _m = build(settings)
    assert reanalyse(client, None).status_code == 202
    job = client.get("/api/reanalysis/current").json()
    assert job["total"] == 6 and job["reanalysed"] == 6 and job["service_id"] is None
    assert client.get("/api/accounts").json()["summary"]["needs_reanalysis"] == 0
    bank = account(client, "bank.de")
    assert bank["relevance"] == "high" and bank["context"] == "security_2fa"


def test_updates_are_all_or_nothing(tmp_path):
    from app.db import init_db
    init_db(tmp_path / "n.db")
    repo = Repository(tmp_path / "n.db")
    conn = sqlite3.connect(tmp_path / "n.db")
    conn.execute("INSERT INTO services (id,domain,service_name,source,created_at,updated_at) VALUES (1,'a.com','A','scan','x','x')")
    for i in ("m0000001", "m0000002"):
        conn.execute("INSERT INTO findings (message_id,service_id,version,kind,level,rule,subject) VALUES (?,1,3,'security','exact','r','s')", (i,))
    conn.commit()
    good = Finding("m0000001", "a.com", "A", EmailKind.ACCOUNT_ACTIVITY, EvidenceLevel.DISCOVERED, "x", None, None, "s", None, "transaction")
    bad = Finding("m0000002", "a.com", "A", None, EvidenceLevel.DISCOVERED, "x", None, None, "s", None)  # type: ignore[arg-type]
    with pytest.raises(AttributeError):
        repo.replace_findings([good, bad])
    assert sqlite3.connect(tmp_path / "n.db").execute("SELECT COUNT(*) FROM findings WHERE version=3").fetchone()[0] == 2  # rolled back


def test_no_message_body_is_stored(settings):
    _, client, ctx, fake, messages = build(settings)
    reanalyse(client, 2)
    raw = sqlite3.connect(ctx.repo.db_path).execute("SELECT * FROM findings WHERE service_id=2").fetchone()
    assert not any(isinstance(v, str) and "Vielen Dank" in v for v in raw)  # the body text is never persisted
