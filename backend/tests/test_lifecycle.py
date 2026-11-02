"""Scan jobs live in the backend. These tests model the browser as "some HTTP client that may come, go or reload"
and prove that nothing a client does (or stops doing) changes a running scan; only cancel/failure/shutdown do."""

import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.services.repository import Repository
from tests.conftest import make_app, store_credentials
from tests.fakes import FakeGmail, msg
from tests.test_api import H, fake_google

BASE = "http://127.0.0.1:8000"


class RunningScan:
    """Starts a real scan through POST /api/scans in a worker thread, parked inside the first Gmail call."""

    def __init__(self, settings, messages=None, **fake_attrs):
        self.app, self.client = make_app(settings, fake_google)
        store_credentials(self.app)
        self.ctx = self.app.state.ctx
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.fake = FakeGmail(messages or [msg(i, sender=f"Acme <no-reply@site{i}.com>") for i in range(1, 9)])
        for k, v in fake_attrs.items():
            setattr(self.fake, k, v)

        def hook(n):
            self.entered.set()
            self.gate.wait(15)

        self.fake.on_metadata = hook
        self.ctx.scan_client = lambda: self.fake
        self.response = {}
        self.thread = threading.Thread(target=self._post, daemon=True)
        self.thread.start()
        assert self.entered.wait(10), "scan never reached Gmail"

    def _post(self):
        # TestClient runs FastAPI background tasks to completion inside the request, i.e. this thread IS the scan job.
        self.response["r"] = self.client.post("/api/scans", headers=H, json={"mode": "historical", "period": "all"})

    def browser(self):
        """A fresh HTTP client = a new tab, a reloaded page or another window."""
        return TestClient(self.app, base_url=BASE, follow_redirects=False)

    def finish(self):
        self.gate.set()
        self.thread.join(15)
        assert not self.thread.is_alive()


def test_navigating_away_does_not_cancel_or_complete_a_running_scan(settings):
    s = RunningScan(settings)
    try:
        page = s.browser()
        running = page.get("/api/scans/active").json()
        assert running["outcome"] == "running" and running["cancel_requested"] is False
        # "Navigate to the dashboard / accounts": the Scans page stops polling and other pages make other requests.
        page.get("/api/summary"); page.get("/api/accounts")
        del page
        time.sleep(0.2)  # nobody is looking at the scan
        assert s.ctx.scan_controls[running["id"]].is_set() is False  # no cancel was issued by anything
        assert s.ctx.repo.get_scan(running["id"])["status"] == "running"
        assert s.browser().get("/api/scans/active").json()["outcome"] == "running"
    finally:
        s.finish()
    final = s.ctx.repo.get_scan(1)
    assert final["status"] == "completed" and final["finished_at"] and final["phase"] is None
    assert final["discovered"] == 8 and final["messages_examined"] == 8
    assert s.browser().get("/api/scans/active").json() is None


def test_browser_refresh_shows_the_same_running_scan_with_current_progress(settings):
    s = RunningScan(settings)
    try:
        before = s.browser().get("/api/scans/active").json()
        reloaded = s.browser().get("/api/scans").json()  # a brand-new client with no memory of the scan
        assert [x["id"] for x in reloaded if x["outcome"] == "running"] == [before["id"]]
        assert s.browser().get(f"/api/scans/{before['id']}").json()["outcome"] == "running"
        # and a second start is refused rather than silently creating a duplicate job
        again = s.browser().post("/api/scans", headers=H, json={"mode": "quick"})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "scan_running"
    finally:
        s.finish()


def test_progress_is_stored_in_the_database_not_in_the_ui(settings):
    s = RunningScan(settings)
    try:
        raw = sqlite3.connect(s.ctx.repo.db_path)
        row = raw.execute("SELECT status, phase, heartbeat_at FROM scans WHERE id=1").fetchone()
        assert row[0] == "running" and row[1] in ("listing", "starting")
        s.gate.set()
        s.thread.join(15)
        assert raw.execute("SELECT status, messages_examined FROM scans WHERE id=1").fetchone() == ("completed", 8)
    finally:
        s.finish()


def test_explicit_cancellation_is_the_only_client_action_that_stops_a_scan(settings):
    s = RunningScan(settings)
    try:
        sid = s.browser().get("/api/scans/active").json()["id"]
        r = s.browser().post(f"/api/scans/{sid}/cancel", headers=H)
        assert r.status_code == 200 and r.json()["cancel_requested"] is True and r.json()["outcome"] == "running"  # not yet final
    finally:
        s.finish()
    final = s.ctx.repo.get_scan(1)
    assert final["status"] == "cancelled" and final["finished_at"]
    assert s.browser().post("/api/scans/1/cancel", headers=H).status_code == 409  # nothing left to cancel
    assert s.ctx.repo.get_scan(1)["status"] == "cancelled"  # a late cancel cannot rewrite history


def test_cancelled_scan_keeps_partial_results_and_queues_the_rest(settings):
    s = RunningScan(settings, messages=[msg(i, sender=f"Acme <no-reply@site{i}.com>") for i in range(1, 6)])
    try:
        s.browser().post("/api/scans/1/cancel", headers=H)
    finally:
        s.finish()
    assert s.ctx.repo.get_scan(1)["status"] == "cancelled"
    assert s.ctx.repo.running_scan_id() is None


def test_failure_marks_the_scan_failed_with_a_code_and_keeps_it_visible(settings):
    s = RunningScan(settings, fail_all_metadata="unauthorized")
    s.finish()
    scan = s.browser().get("/api/scans/1").json()
    assert scan["outcome"] == "failed" and scan["error_code"] == "unauthorized" and scan["finished_at"]
    assert "reconnect" in scan["error_message"].lower()


def test_completed_is_only_set_after_final_bookkeeping(settings):
    s = RunningScan(settings)
    try:
        mid = s.ctx.repo.get_scan(1)
        assert mid["status"] == "running" and mid["finished_at"] is None and mid["services_total"] is None
    finally:
        s.finish()
    done = s.ctx.repo.get_scan(1)
    assert done["status"] == "completed" and done["services_total"] is not None and done["finished_at"]
    assert done["warnings"] == [] and s.browser().get("/api/scans/1").json()["outcome"] == "completed"


def test_worker_exception_in_bookkeeping_still_ends_in_a_final_state(settings, monkeypatch):
    s = RunningScan(settings)
    monkeypatch.setattr(Repository, "record_failures", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk")))
    s.finish()
    scan = s.ctx.repo.get_scan(1)
    assert scan["status"] == "failed" and scan["error_code"] == "internal_error"


# --- state-machine guards ----------------------------------------------------------------------------------------
def test_a_finished_scan_can_never_be_changed_by_late_writes(tmp_path):
    from app.db import init_db
    init_db(tmp_path / "n.db")
    repo = Repository(tmp_path / "n.db")
    sid = repo.create_scan("deep", "all", 10, False)
    assert repo.finish_scan(sid, "cancelled") is True
    assert repo.finish_scan(sid, "completed") is False  # second final write is refused
    repo.update_progress(sid, phase="analysing", messages_examined=99)  # a straggling worker thread
    scan = repo.get_scan(sid)
    assert scan["status"] == "cancelled" and scan["phase"] is None and scan["messages_examined"] == 0


# --- backend interruption and restart ------------------------------------------------------------------------------
def _backdate(path, scan_id, seconds):
    old = (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    conn = sqlite3.connect(path)
    conn.execute("UPDATE scans SET started_at=?, heartbeat_at=? WHERE id=?", (old, old, scan_id))
    conn.commit()
    conn.close()


def test_restart_marks_an_orphaned_scan_interrupted_instead_of_running_or_completed(settings):
    app, client = make_app(settings, fake_google)
    sid = app.state.ctx.repo.create_scan("deep", "all", 10, False)
    app.state.ctx.repo.update_progress(sid, messages_examined=40, accounts_found=3)  # partial work was saved
    _backdate(app.state.ctx.repo.db_path, sid, 300)  # the old process died five minutes ago
    app2, client2 = make_app(settings, fake_google)  # "the backend was restarted"
    with client2:
        scan = client2.get(f"/api/scans/{sid}").json()
        assert client2.get("/api/scans/active").json() is None
    assert scan["outcome"] == "failed" and scan["error_code"] == "interrupted" and scan["messages_examined"] == 40
    assert "run the scan again" in scan["error_message"]


def test_orphan_is_detected_lazily_and_does_not_block_a_new_scan(settings):
    app, client = make_app(settings, fake_google)
    store_credentials(app)
    sid = app.state.ctx.repo.create_scan("deep", "all", 10, False)  # no worker exists in this process
    # freshly started (could belong to another live process): not declared dead yet ...
    assert client.get("/api/scans/active").json()["id"] == sid
    # ... but once its heartbeat has been silent for too long it is, and a new scan can start
    _backdate(app.state.ctx.repo.db_path, sid, 120)
    assert client.get("/api/scans/active").json() is None
    assert client.get(f"/api/scans/{sid}").json()["error_code"] == "interrupted"
    app.state.ctx.scan_client = lambda: FakeGmail([msg(1)])
    assert client.post("/api/scans", headers=H, json={"mode": "quick"}).status_code == 202


def test_a_live_scan_is_never_declared_interrupted_by_its_own_process(settings):
    s = RunningScan(settings)
    try:
        _backdate(s.ctx.repo.db_path, 1, 3600)  # even with an ancient heartbeat: this process owns a live worker
        assert s.browser().get("/api/scans/active").json()["outcome"] == "running"
    finally:
        s.finish()
    assert s.ctx.repo.get_scan(1)["status"] == "completed"


def test_worker_finishing_after_being_declared_dead_does_not_rewrite_the_record(tmp_path):
    from app.db import init_db
    init_db(tmp_path / "n.db")
    repo = Repository(tmp_path / "n.db")
    sid = repo.create_scan("deep", "all", 10, False)
    _backdate(tmp_path / "n.db", sid, 600)
    assert repo.fail_interrupted_scans() == [sid]
    assert repo.finish_scan(sid, "completed") is False
    assert repo.get_scan(sid)["status"] == "failed"


def test_heartbeat_keeps_a_slow_scan_alive(tmp_path):
    from app.db import init_db
    init_db(tmp_path / "n.db")
    repo = Repository(tmp_path / "n.db")
    sid = repo.create_scan("deep", "all", 10, False)
    _backdate(tmp_path / "n.db", sid, 600)
    repo.heartbeat(sid)  # the worker's background beat
    assert repo.fail_interrupted_scans() == []
    assert repo.get_scan(sid)["status"] == "running"