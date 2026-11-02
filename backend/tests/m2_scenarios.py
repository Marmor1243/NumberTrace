"""Deterministic, synthetic scenarios that exercise the Gmail pipeline end to end and reduce every run to plain data:
what a user (or the API) could observe, plus the exact requests made to Gmail.

M2 safety net. `tests/golden/m2_baseline.json` was produced by running these scenarios against the code BEFORE the scan
engine, re-analysis and re-attribution were routed through `MailProvider`. `test_m2_equivalence.py` replays them and demands
identical results, so the refactor is checked against the old behaviour rather than against itself.

    python -m tests.m2_scenarios --write      # regenerate the baseline (only ever do this on purpose)

Synthetic data only: made-up senders, a made-up old number, a temporary database per scenario, Gmail replaced by test doubles
or a mock HTTP transport. Nothing here can reach the network or the real data folder.
"""

import json
import sqlite3
import sys
import tempfile
import threading
from collections import Counter
from pathlib import Path

import httpx

from app.config import Settings
from app.db import init_db
from app.gmail.client import GmailApiError
from app.gmail.oauth import OAuthError
from app.gmail.session import ReauthRequired
from app.phone.numbers import OldNumber
from app.services import reattribution
from app.services.reanalysis import Job, run_job
from app.services.repository import Repository
from app.services.scan_service import ScanPlan, run_scan
from tests.conftest import CLIENT_SECRET, gmail_resource, make_app, store_credentials
from tests.fakes import FakeGmail, msg
from tests.test_api import H, fake_google
from tests.test_context import AMAZON, GASTRO, GASTRO_BODY, SHOP_BODY
from tests.test_relay_attribution import BODY as VINTED_BODY
from tests.test_relay_attribution import SUBJECT as VINTED_SUBJECT
from tests.test_relay_attribution import VINTED_RELAY

GOLDEN = Path(__file__).parent / "golden" / "m2_baseline.json"
TARGET = 7  # the schema every scenario database is created at; test_m2_equivalence also replays everything at 8 (opt-in, disposable)
OLD = OldNumber("+4917612345678")  # synthetic
OLD99 = OldNumber("+4917612345699")  # synthetic, for the relay/attribution fixtures
_TIME_KEYS = {"created_at", "updated_at", "connected_at", "heartbeat_at", "started_at", "finished_at"}


# --- reducing a run to comparable data -----------------------------------------------------------------------------------
def scrub(value):
    """Drops timestamps recursively (they differ on every run) and keeps everything else."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if k not in _TIME_KEYS}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


class Logged(FakeGmail):
    """FakeGmail that also records how the engine talked to it (profile calls and the exact list arguments)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.profile_calls = 0
        self.list_args: list[tuple] = []

    def profile(self):
        self.profile_calls += 1
        return super().profile()

    def list_page(self, query, page_token=None, max_results=500):
        self.list_args.append((query, page_token, max_results))
        return super().list_page(query, page_token, max_results)


def calls_of(fake) -> dict:
    return {
        "list_calls": fake.list_calls,
        "queries": fake.seen_queries,
        "list_args": [list(a) for a in getattr(fake, "list_args", [])],
        "profile_calls": getattr(fake, "profile_calls", None),
        "metadata": sorted(Counter(fake.metadata_calls).items()),
        "full": sorted(Counter(fake.full_calls).items()),
    }


_SCAN_FIELDS = ["status", "mode", "period", "phase", "messages_listed", "discovered", "messages_examined", "messages_cached",
                "messages_failed", "full_failed", "pending_retry", "full_fetched", "metadata_only", "skipped_limit",
                "accounts_found", "new_services", "updated_services", "queries_total", "queries_done", "estimate_hits",
                "mailbox_total", "error_code", "error_message", "warnings", "comprehensive", "services_total"]


def db_state(db: Path, scan_id: int | None = None) -> dict:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        out = {
            "services": [dict(r) for r in conn.execute("SELECT domain, service_name, source, migration_status, notes, dismissed, "
                                                       "importance_override, confirmed FROM services ORDER BY domain")],
            "findings": [dict(r) for r in conn.execute(
                "SELECT f.message_id, s.domain, f.kind, f.level, f.rule, f.hint, f.detail, f.subject, f.sent_at, f.version, f.context, f.meta "
                "FROM findings f JOIN services s ON s.id = f.service_id ORDER BY f.message_id")],
            "failures": [dict(r) for r in conn.execute("SELECT message_id, stage, code, attempts FROM message_failures ORDER BY message_id")],
            "seen": [dict(r) for r in conn.execute("SELECT message_id, version FROM seen_messages ORDER BY message_id")],
            "issues": [dict(r) for r in conn.execute("SELECT message_id, code, detail FROM reanalysis_issues ORDER BY message_id")],
            "feedback": [dict(r) for r in conn.execute("SELECT message_id, verdict FROM finding_feedback ORDER BY message_id")],
        }
        if scan_id is not None:
            row = conn.execute("SELECT * FROM scans WHERE id=?", (scan_id,)).fetchone()
            out["scan"] = {k: row[k] for k in _SCAN_FIELDS}
        return out
    finally:
        conn.close()


def new_repo(tmp: str) -> Repository:
    path = Path(tmp) / "scenario.db"
    init_db(path, target_version=TARGET)
    return Repository(path)


def engine_scan(fake, plan: ScanPlan | None = None, old: OldNumber | None = OLD, cancel=None, scans: int = 1) -> dict:
    """Runs scans through `run_scan` exactly as the production worker thread does, on a throw-away database."""
    plan = plan or ScanPlan("historical", "all", chunk=50, page_size=500)
    with tempfile.TemporaryDirectory() as tmp:
        repo = new_repo(tmp)
        runs = []
        for _ in range(scans):
            sid = repo.create_scan(plan.mode, plan.period, plan.sample_size, old is not None, plan.comprehensive)
            run_scan(sid, fake, repo, old, plan, cancel or threading.Event(), sleep=lambda s: None)
            runs.append({"state": db_state(repo.db_path, sid), "calls": calls_of(fake)})
        return {"runs": runs}


# --- engine scenarios ---------------------------------------------------------------------------------------------------
def mixed_mailbox() -> list[dict]:
    return [
        msg(1, AMAZON, "Geliefert: Handy Stativ", SHOP_BODY),
        msg(2, GASTRO, "Ihre Reservierung bei Zur Linde", GASTRO_BODY),
        msg(3, "Google <no-reply@accounts.google.com>", "Security alert", "Code by SMS to your phone number ending in 5678. Two-step verification."),
        msg(4, "Sparkasse <noreply@sparkasse.de>", "Ihr Bestätigungscode", "Ihr Code lautet 123456. Gesendet an 0176 12345678."),
        msg(5, "PayPal <service@paypal.de>", "Willkommen bei PayPal", "Danke für die Registrierung."),
        msg(6, "PayPal <service@paypal.com>", "Security alert", "New sign-in detected."),
        msg(7, "Shop <deals@shop.de>", "Summer sale 50% off", "buy now"),
        msg(8, "News <hi@news.com>", "Welcome to our newsletter", "x", extra_headers=[{"name": "List-Unsubscribe", "value": "<mailto:u@news.com>"}]),
        msg(9, "Friend <friend@gmail.com>", "Hello", "Lunch tomorrow?"),
        msg(10, VINTED_RELAY, VINTED_SUBJECT, VINTED_BODY),
        msg(11, "Svc <no-reply@svc.com>", "Welcome to Svc", "Thanks for joining."),
        msg(12, "Svc <no-reply@svc.com>", "Your verification code", "Code 999999. Phone 0176 12345678 is verified."),
    ]


def many(n, domains=1, **kw):
    return [msg(i, sender=f"Svc <no-reply@svc{i % domains}.com>", subject=f"Welcome to Svc{i % domains}", **kw) for i in range(n)]


class ReauthInList(Logged):
    def list_page(self, *a, **k):
        raise ReauthRequired()


class ReauthInFetch(Logged):
    def get_message_metadata(self, mid):
        raise ReauthRequired()


class StatusInList(Logged):
    def __init__(self, code, status, reason, *a, **k):
        super().__init__(*a, **k)
        self.err = (code, status, reason)

    def list_page(self, *a, **k):
        raise GmailApiError(*self.err)


class OAuthInList(Logged):
    def list_page(self, *a, **k):
        raise OAuthError("token_request_failed")


class BugInList(Logged):
    def list_page(self, *a, **k):
        raise RuntimeError("programming error with message text that must never be shown")


class BugInFetch(Logged):
    def get_message_metadata(self, mid):
        if mid == f"{3:08x}":
            raise KeyError("programming error")
        return super().get_message_metadata(mid)


class FailingProfile(Logged):
    def __init__(self, error, *a, **k):
        super().__init__(*a, **k)
        self.error = error

    def profile(self):
        self.profile_calls += 1
        raise self.error


class NoProfile(FakeGmail):
    """A client without any `profile` method (older test doubles)."""

    @property
    def profile(self):
        raise AttributeError("this client has no profile")


class CancelAt(Logged):
    def __init__(self, cancel, at, *a, **k):
        super().__init__(*a, **k)
        self.cancel, self.at = cancel, at
        self.on_metadata = lambda n: cancel.set() if n >= at else None


def scenario_engine() -> dict:
    out = {}
    deep = ScanPlan("deep", "all", chunk=50, page_size=500, per_domain_full_cap=15)
    out["discovery_mixed_historical"] = engine_scan(Logged(mixed_mailbox()))
    out["discovery_mixed_deep"] = engine_scan(Logged(mixed_mailbox()), deep)
    out["discovery_comprehensive"] = engine_scan(Logged(mixed_mailbox()), ScanPlan("deep", "all", comprehensive=True, chunk=50))
    out["discovery_without_old_number"] = engine_scan(Logged(mixed_mailbox()), old=None)
    out["quick_sample"] = engine_scan(Logged(many(200, domains=10)), ScanPlan("quick", sample_size=25))
    out["pagination_and_dedupe"] = engine_scan(Logged(many(650, domains=20)), ScanPlan("historical", "all", chunk=50, page_size=100))
    out["overlapping_searches"] = engine_scan(Logged(many(60, domains=6), queries=[list(range(0, 40)), list(range(20, 60)), [], list(range(55, 60)), list(range(0, 60, 2))]),
                                              ScanPlan("historical", "all", chunk=20, page_size=25))
    out["estimates_and_totals"] = engine_scan(Logged(many(30, domains=3), mailbox_total=9000, estimate=lambda i, t: t * 7 + 1))
    out["message_limit"] = engine_scan(Logged(many(300, domains=10)), ScanPlan("historical", "all", message_limit=120, chunk=50))
    out["per_domain_cap"] = engine_scan(Logged(many(30) + [msg(100 + i, sender="Shop <deals@shop.de>", subject="Summer sale 50% off", body="buy") for i in range(20)]),
                                        ScanPlan("historical", "all", per_domain_full_cap=10))
    out["second_scan_uses_cache"] = engine_scan(Logged(mixed_mailbox()), scans=2)

    # failures and their accounting
    f = Logged(many(40, domains=5))
    f.fail_metadata_times = {f"{i:08x}": 1 for i in range(5, 15)}  # transient: recovered by the retry round
    f.fail_full_times = {f"{i:08x}": 1 for i in range(20, 25)}
    f.fail_metadata = {f"{30:08x}": "gmail_unavailable", f"{31:08x}": "invalid_request"}  # permanent, per message
    f.fail_full = {f"{2:08x}": "rate_limited"}
    f.gone = {f"{35:08x}", f"{36:08x}"}  # deleted since listing
    out["failures_transient_permanent_and_gone"] = engine_scan(f, scans=2)

    out["fatal_unauthorized_in_fetch"] = engine_scan(_with(Logged(many(40, domains=4)), fail_metadata={f"{7:08x}": "unauthorized"}))
    out["fatal_forbidden_in_fetch"] = engine_scan(_with(Logged(many(40, domains=4)), fail_metadata={f"{7:08x}": "forbidden"}))
    out["fatal_api_disabled_in_fetch"] = engine_scan(_with(Logged(many(40, domains=4)), fail_metadata={f"{7:08x}": "gmail_api_disabled"}))
    out["fatal_permission_in_full_fetch"] = engine_scan(_with(Logged(many(40, domains=4)), fail_full={f"{3:08x}": "insufficient_permissions"}))
    out["abort_after_failure_streak"] = engine_scan(_with(Logged(many(120, domains=4)), fail_all_metadata="rate_limited"), ScanPlan("historical", "all", chunk=10, workers=1))
    out["abort_unavailable_streak"] = engine_scan(_with(Logged(many(120, domains=4)), fail_all_metadata="gmail_unavailable"), ScanPlan("historical", "all", chunk=10, workers=1))
    for code, status in [("invalid_request", 400), ("insufficient_permissions", 403), ("unauthorized", 401), ("gmail_api_disabled", 403),
                         ("rate_limited", 429), ("gmail_unavailable", 503), ("network_error", None), ("gmail_api_error", 418), ("not_found", 404)]:
        out[f"list_error_{code}"] = engine_scan(StatusInList(code, status, "someReason", many(5)))
    out["reauth_in_list"] = engine_scan(ReauthInList(many(5)))
    out["reauth_in_fetch"] = engine_scan(ReauthInFetch(many(5)))
    out["oauth_error_in_list_is_internal_error"] = engine_scan(OAuthInList(many(5)))
    out["programming_error_in_list_is_internal_error"] = engine_scan(BugInList(many(5)))
    out["programming_error_in_fetch_is_recorded_per_message"] = engine_scan(BugInFetch(many(10)))

    # profile variants (mailbox total)
    out["profile_transient_error_is_ignored"] = engine_scan(FailingProfile(GmailApiError("gmail_unavailable", 503), many(8)))
    out["profile_fatal_error_stops_the_scan"] = engine_scan(FailingProfile(GmailApiError("forbidden", 403), many(8)))
    out["profile_reauth_stops_the_scan"] = engine_scan(FailingProfile(ReauthRequired(), many(8)))
    out["profile_missing_method"] = engine_scan(NoProfile(many(8)))
    out["profile_asked_once"] = engine_scan(Logged(many(8), mailbox_total=1234))

    cancel = threading.Event()
    out["cancel_mid_scan"] = engine_scan(CancelAt(cancel, 10, many(60, domains=6)), ScanPlan("historical", "all", chunk=5, workers=1), cancel=cancel)
    pre = threading.Event()
    pre.set()
    out["cancel_before_start"] = engine_scan(Logged(many(20)), cancel=pre)
    return out


def _with(fake, **attrs):
    for k, v in attrs.items():
        setattr(fake, k, v)
    return fake


# --- re-analysis ----------------------------------------------------------------------------------------------------------
def stale_fixture(repo: Repository) -> list[dict]:
    """3 services whose findings were stored under older rules (version 3 = stale), like a database from v0.3."""
    messages = [msg(i + 1, AMAZON, f"Geliefert Nr {i}", SHOP_BODY) for i in range(6)]
    messages += [msg(7, GASTRO, "Ihre Reservierung bei Zur Linde", GASTRO_BODY),
                 msg(8, "Bank <security@bank.de>", "Security alert", "Code by SMS to your phone number ending in 5678. Two-step verification."),
                 msg(9, "Bank <security@bank.de>", "Weekly statement", "Nothing about phones here.")]
    sid = repo.create_scan("deep", "all", 10, True)
    repo.finish_scan(sid, "completed")
    conn = sqlite3.connect(repo.db_path)
    now = "2026-10-31T10:00:00+00:00"
    for svc_id, (dom, name) in enumerate([("amazon.de", "Amazon"), ("gastronovi.com", "Gastronovi"), ("bank.de", "Bank")], start=1):
        conn.execute("INSERT INTO services (id,domain,service_name,source,created_at,updated_at,migration_status,notes) VALUES (?,?,?,?,?,?,?,?)",
                     (svc_id, dom, name, "scan", now, now, "needs_update" if svc_id == 1 else "not_reviewed", "my note" if svc_id == 1 else ""))
    owner = {**{m["id"]: 1 for m in messages[:6]}, messages[6]["id"]: 2, messages[7]["id"]: 3, messages[8]["id"]: 3}
    for m in messages:
        conn.execute("INSERT INTO findings (message_id,service_id,scan_id,version,kind,level,rule,subject,sent_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (m["id"], owner[m["id"]], sid, 3, "account_activity", "phone_related", "phone_mentioned_in_account_email", m["subject"], "2026-05-01"))
    conn.execute("INSERT INTO finding_feedback (message_id, verdict, updated_at) VALUES (?,?,?)", (messages[0]["id"], "relevant", now))
    conn.commit()
    conn.close()
    return messages


def reanalysis(variant) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        repo = new_repo(tmp)
        messages = stale_fixture(repo)
        fake = variant(messages)
        job = Job(1, None)
        cancel_after = getattr(fake, "cancel_job_at", None)
        if cancel_after:
            fake.job = job
        run_job(job, fake, repo, OLD, retry_pause=0, sleep=lambda s: None)
        view = {k: v for k, v in job.view().items() if k not in _TIME_KEYS}
        return {"job": view, "state": db_state(repo.db_path), "calls": calls_of(fake)}


class CancelJob(Logged):
    cancel_job_at = 8

    def get_message(self, mid):
        if len(self.full_calls) + 1 >= self.cancel_job_at and getattr(self, "job", None):
            self.job.cancel.set()
        return super().get_message(mid)


class BugInFull(Logged):
    def get_message(self, mid):
        if mid == f"{2:08x}":
            self.full_calls.append(mid)
            raise KeyError("programming error")
        return super().get_message(mid)


class ReauthInFull(Logged):
    def get_message(self, mid):
        self.full_calls.append(mid)
        raise ReauthRequired()


def scenario_reanalysis() -> dict:
    out = {"all_readable": reanalysis(Logged)}

    def mixed(msgs):
        f = Logged(msgs)
        f.gone = set()
        f.fail_full = {f"{3:08x}": "gmail_unavailable"}
        f.fail_full_times = {f"{4:08x}": 1, f"{5:08x}": 1}  # transient, recovered by the single retry round
        return f

    def gone(msgs):
        f = mixed(msgs)
        orig = f.get_message

        def get(mid):
            if mid == f"{1:08x}":
                f.full_calls.append(mid)
                raise GmailApiError("not_found")
            return orig(mid)

        f.get_message = get  # type: ignore[method-assign]
        return f

    def fatal(msgs):
        f = Logged(msgs)
        f.fail_full = {f"{2:08x}": "unauthorized"}
        return f

    def forbidden(msgs):
        f = Logged(msgs)
        f.fail_full = {f"{2:08x}": "gmail_api_disabled"}
        return f

    def streak(msgs):
        f = Logged(msgs)
        f.fail_full = {m["id"]: "gmail_unavailable" for m in msgs}
        return f

    out["transient_and_permanent_failures"] = reanalysis(mixed)
    out["missing_messages_are_unavailable"] = reanalysis(gone)
    out["fatal_unauthorized"] = reanalysis(fatal)
    out["fatal_api_disabled"] = reanalysis(forbidden)
    out["failure_streak_aborts"] = reanalysis(streak)
    out["reauth_required"] = reanalysis(ReauthInFull)
    out["programming_error_is_read_failed_internal_error"] = reanalysis(BugInFull)
    out["cancel"] = reanalysis(CancelJob)
    return out


# --- re-attribution --------------------------------------------------------------------------------------------------------
M_RELAY, M_DIRECT, M_GONE, M_BROKEN = f"{1:08x}", f"{2:08x}", f"{3:08x}", f"{4:08x}"


def attribution(variant, confirm=False, expect=None, decide=True) -> dict:
    from app.analysis.models import EmailKind, EvidenceLevel, Finding
    from datetime import UTC, datetime

    with tempfile.TemporaryDirectory() as tmp:
        repo = new_repo(tmp)
        sid = repo.create_scan("deep", "all", 10, True)
        repo.finish_scan(sid, "completed")
        for mid, domain, name in [(M_RELAY, "appleid.com", "Appleid"), (M_DIRECT, "vinted.de", "Vinted"), (M_GONE, "appleid.com", "Appleid"), (M_BROKEN, "appleid.com", "Appleid")]:
            repo.save_findings(sid, [Finding(mid, domain, name, EmailKind.ACCOUNT_ACTIVITY, EvidenceLevel.DISCOVERED, "reanalysed_no_signal", None, None,
                                              VINTED_SUBJECT, datetime(2026, 7, 31, tzinfo=UTC), "security_2fa")])
        conn = sqlite3.connect(repo.db_path)
        conn.execute("UPDATE findings SET version = 5")
        conn.commit()
        conn.close()
        vinted = next(s for s in repo.list_services() if s["domain"] == "vinted.de")
        if decide:
            repo.update_service(vinted["id"], "needs_update", "mein Konto")
            repo.set_feedback(M_RELAY, "relevant")
        fake = variant()
        appleid = next(s for s in repo.list_services() if s["domain"] == "appleid.com")
        try:
            result = reattribution.run(repo, fake, OLD99, appleid["id"], confirm, expect)
        except reattribution.PlanChanged:
            result = {"error": "plan_changed"}
        return {"result": result, "state": db_state(repo.db_path), "calls": calls_of(fake)}


def scenario_attribution() -> dict:
    def plain():
        return Logged([msg(1, VINTED_RELAY, VINTED_SUBJECT, VINTED_BODY), msg(2, "Vinted <info@vinted.de>", VINTED_SUBJECT, VINTED_BODY)])

    class MissingGone(Logged):
        def get_message(self, mid):
            if mid == M_GONE:
                self.full_calls.append(mid)
                raise GmailApiError("not_found")
            return super().get_message(mid)

    def with_gone():
        f = MissingGone([msg(1, VINTED_RELAY, VINTED_SUBJECT, VINTED_BODY), msg(2, "Vinted <info@vinted.de>", VINTED_SUBJECT, VINTED_BODY),
                         msg(3, VINTED_RELAY, VINTED_SUBJECT, VINTED_BODY), msg(4, VINTED_RELAY, VINTED_SUBJECT, VINTED_BODY)])
        f.fail_full = {M_BROKEN: "rate_limited"}
        return f

    return {
        "dry_run": attribution(plain),
        "dry_run_with_gone_and_failing_messages": attribution(with_gone),
        "confirmed": attribution(plain, True, 2),
        "confirmed_with_unreadable_messages": attribution(with_gone, True, 2),
        "plan_changed": attribution(plain, True, 9),
        "no_user_decisions": attribution(plain, True, 2, decide=False),
    }


# --- API level (real GmailClient behind a mock HTTP transport, real routes) ---------------------------------------------------
class GmailHttpService:
    """Speaks the Gmail REST shapes over httpx's mock transport and records every request."""

    def __init__(self, messages: list[dict]) -> None:
        self.messages = {m["id"]: m for m in messages}
        self.requests: list[tuple] = []
        self.lock = threading.Lock()
        self.flaky = {"list": 1, f"get:{3:08x}": 1}  # one 429 on the first list, one 503 on one message

    def handle(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/gmail/v1/users/me/")
        params = dict(req.url.params) | {"metadataHeaders": ",".join(req.url.params.get_list("metadataHeaders"))}
        kind = "profile" if path == "profile" else "list" if path == "messages" else "get"
        with self.lock:
            self.requests.append((req.method, kind, params.get("q"), params.get("format"), params.get("maxResults"), params.get("pageToken"),
                                  params.get("fields"), params.get("metadataHeaders") or None, params.get("includeSpamTrash")))
            key = "list" if kind == "list" else f"get:{path.split('/')[-1]}"
            if self.flaky.get(key):
                self.flaky[key] -= 1
                return httpx.Response(429 if kind == "list" else 503, json={"error": {"errors": [{"reason": "rateLimitExceeded"}]}})
        if path == "profile":
            return httpx.Response(200, json={"emailAddress": "me@example.org", "messagesTotal": len(self.messages)})
        if path == "messages":
            ids = list(self.messages)
            return httpx.Response(200, json={"messages": [{"id": i} for i in ids], "resultSizeEstimate": len(ids)})
        m = self.messages[path.split("/")[-1]]
        res = gmail_resource(m["id"], m["sender"], m["subject"], m["body"], snippet=m["body"][:100])
        if params.get("format") == "metadata":
            res["payload"].pop("parts")
        return httpx.Response(200, json=res)


def api_settings(tmp: str) -> Settings:
    secret = Path(tmp) / "client_secret.json"
    secret.write_text(json.dumps(CLIENT_SECRET))
    settings = Settings(_env_file=None, data_dir=Path(tmp) / "data", google_client_secrets_file=secret, frontend_url="http://localhost:5173")
    if TARGET != 7:
        init_db(settings.db_path, target_version=TARGET)  # the app then finds a database that is already at that schema
    return settings


def scenario_api() -> dict:
    out = {}
    # (1) a full scan through the real routes, the real GmailClient and the real rate limiter, over mock HTTP
    with tempfile.TemporaryDirectory() as tmp:
        service = GmailHttpService(mixed_mailbox())
        app, client = make_app(api_settings(tmp), service.handle)
        store_credentials(app)
        client.put("/api/phone", headers=H, json={"old_number": "0176 12345678", "region": "DE"})
        started = client.post("/api/scans", headers=H, json={"mode": "deep", "period": "all"})
        sid = started.json()["id"]
        out["http_scan"] = {
            "start_status": started.status_code,
            "scan": scrub(client.get(f"/api/scans/{sid}").json()),
            "accounts": scrub(client.get("/api/accounts").json()),
            "active": client.get("/api/scans/active").json(),
            "requests": sorted(Counter(service.requests).items(), key=lambda kv: repr(kv[0])),
            "diagnostics_keys": sorted(client.get("/api/scans/diagnostics").json()),
        }
        out["http_scan"]["requests"] = [[list(k), v] for k, v in out["http_scan"]["requests"]]

    # (2) quick-review style user decisions must be untouched by a rescan, and the dry-run/confirm API of re-attribution
    with tempfile.TemporaryDirectory() as tmp:
        fake = Logged(mixed_mailbox())
        app, client = make_app(api_settings(tmp), fake_google)
        store_credentials(app)
        ctx = app.state.ctx
        ctx.scan_client = lambda: fake
        client.put("/api/phone", headers=H, json={"old_number": "0176 12345678", "region": "DE"})
        client.post("/api/scans", headers=H, json={"mode": "deep", "period": "all"})
        accounts = {a["domain"]: a for a in client.get("/api/accounts").json()["accounts"]}
        client.patch(f"/api/accounts/{accounts['sparkasse.de']['id']}", headers=H, json={"migration_status": "not_linked", "notes": "decided", "importance": "high"})
        client.patch(f"/api/accounts/{accounts['paypal.de']['id']}", headers=H, json={"migration_status": "needs_update", "apply_to_group": True})
        before = scrub(client.get("/api/accounts").json())
        client.post("/api/scans", headers=H, json={"mode": "deep", "period": "all"})
        after = scrub(client.get("/api/accounts").json())
        out["rescan_keeps_decisions"] = {
            "decisions": [[a["domain"], a["migration_status"], a["notes"], a["importance"], a["importance_source"]] for a in after["accounts"]],
            "accounts_unchanged": before == after, "calls": calls_of(fake),
        }

        # re-analysis through its routes: make findings stale, run the job, read the result
        conn = sqlite3.connect(ctx.repo.db_path)
        conn.execute("UPDATE findings SET version = 3")
        conn.commit()
        conn.close()
        ctx.reanalysis_retry_pause = 0
        job = client.post("/api/reanalysis", headers=H, json={})
        out["reanalysis_api"] = {"start": scrub(job.json()), "status": job.status_code,
                                 "current": scrub(client.get("/api/reanalysis/current").json()),
                                 "accounts": scrub(client.get("/api/accounts").json())}
        out["reanalysis_api"]["start"].pop("id", None)

    # (3) re-attribution route (dry run, then confirmed), and its refusals
    with tempfile.TemporaryDirectory() as tmp:
        fake = Logged([msg(1, VINTED_RELAY, VINTED_SUBJECT, VINTED_BODY), msg(2, "Vinted <info@vinted.de>", VINTED_SUBJECT, VINTED_BODY)])
        app, client = make_app(api_settings(tmp), fake_google)
        store_credentials(app)
        ctx = app.state.ctx
        ctx.scan_client = lambda: fake
        client.put("/api/phone", headers=H, json={"old_number": "0176 12345699", "region": "DE"})
        sid = ctx.repo.create_scan("deep", "all", 10, True)
        ctx.repo.finish_scan(sid, "completed")
        from app.analysis.models import EmailKind, EvidenceLevel, Finding
        from datetime import UTC, datetime
        for mid, domain, name in [(M_RELAY, "appleid.com", "Appleid"), (M_DIRECT, "vinted.de", "Vinted")]:
            ctx.repo.save_findings(sid, [Finding(mid, domain, name, EmailKind.ACCOUNT_ACTIVITY, EvidenceLevel.DISCOVERED, "reanalysed_no_signal", None, None,
                                                  VINTED_SUBJECT, datetime(2026, 7, 31, tzinfo=UTC), "security_2fa")])
        conn = sqlite3.connect(ctx.repo.db_path)
        conn.execute("UPDATE findings SET version = 5")
        conn.commit()
        conn.close()
        appleid = next(s for s in ctx.repo.list_services() if s["domain"] == "appleid.com")
        dry = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={})
        stale_plan = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={"confirm": True, "expect_moves": 5})
        done = client.post(f"/api/accounts/{appleid['id']}/attribution", headers=H, json={"confirm": True, "expect_moves": 1})
        out["attribution_api"] = {"dry": [dry.status_code, scrub(dry.json())], "stale_plan": [stale_plan.status_code, scrub(stale_plan.json())],
                                  "confirmed": [done.status_code, scrub(done.json())], "state": db_state(ctx.repo.db_path), "calls": calls_of(fake)}
    return out


# --- everything --------------------------------------------------------------------------------------------------------------
def run_all() -> dict:
    return {"engine": scenario_engine(), "reanalysis": scenario_reanalysis(), "attribution": scenario_attribution(), "api": scenario_api()}


def normalised(data) -> dict:
    """What gets written and compared: plain JSON (tuples become lists, keys sorted)."""
    return json.loads(json.dumps(data, sort_keys=True, default=str))


if __name__ == "__main__":
    if "--write" in sys.argv:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(normalised(run_all()), indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {GOLDEN} ({GOLDEN.stat().st_size} bytes)")
    else:
        print("use --write to regenerate the baseline")
