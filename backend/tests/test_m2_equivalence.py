"""M2: routing the scan engine, re-analysis and re-attribution through `MailProvider` must not change behaviour.

`tests/golden/m2_baseline.json` was recorded from the code as it was BEFORE the refactor (see `tests/m2_scenarios.py`). Every
scenario below replays the same synthetic mailbox and compares what the user or API can observe (scan results, services,
findings, failure accounting, error codes and messages, re-analysis and re-attribution outcomes, API responses) together
with the exact requests made to Gmail. Synthetic data only; nothing touches the network or the real data folder."""

import json

import pytest

from tests import m2_scenarios as m2

GOLDEN = json.loads(m2.GOLDEN.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def now():
    return m2.normalised(m2.run_all())


def _ids():
    return [(group, name) for group, scenarios in GOLDEN.items() for name in scenarios]


def first_difference(old, new, path="") -> str | None:
    if type(old) is not type(new):
        return f"{path}: {old!r} != {new!r}"
    if isinstance(old, dict):
        for k in sorted(set(old) | set(new)):
            if k not in old or k not in new:
                return f"{path}/{k}: present in only one of old/new"
            if (d := first_difference(old[k], new[k], f"{path}/{k}")):
                return d
        return None
    if isinstance(old, list):
        if len(old) != len(new):
            return f"{path}: length {len(old)} != {len(new)}"
        for i, (a, b) in enumerate(zip(old, new)):
            if (d := first_difference(a, b, f"{path}[{i}]")):
                return d
        return None
    return None if old == new else f"{path}: {old!r} != {new!r}"


@pytest.mark.parametrize("group,name", _ids(), ids=[f"{g}.{n}" for g, n in _ids()])
def test_behaviour_is_identical_to_the_pre_refactor_baseline(now, group, name):
    assert first_difference(GOLDEN[group][name], now[group][name], f"{group}.{name}") is None


def test_no_scenario_was_dropped_or_added_silently(now):
    assert {g: sorted(s) for g, s in GOLDEN.items()} == {g: sorted(s) for g, s in now.items()}


# --- properties that must hold regardless of the baseline ---------------------------------------------------------------------
def _runs(now):
    return [(name, run) for name, s in now["engine"].items() for run in s["runs"]]


def test_the_mailbox_profile_is_asked_at_most_once_per_scan(now):
    for name, scenario in now["engine"].items():
        assert scenario["runs"][-1]["calls"]["profile_calls"] in (0, len(scenario["runs"]), None), name  # the log is cumulative


def test_every_failed_scan_reports_a_known_code_and_never_leaks_exception_text(now):
    for name, run in _runs(now):
        scan = run["state"]["scan"]
        if scan["status"] == "failed":
            assert scan["error_code"] and scan["error_message"], name
            assert "programming error" not in scan["error_message"] and "KeyError" not in scan["error_message"], name


def test_programming_errors_are_internal_errors_never_disguised_as_provider_conditions(now):
    scan = now["engine"]["programming_error_in_list_is_internal_error"]["runs"][0]["state"]["scan"]
    assert (scan["status"], scan["error_code"]) == ("failed", "internal_error")
    scan = now["engine"]["oauth_error_in_list_is_internal_error"]["runs"][0]["state"]["scan"]
    assert (scan["status"], scan["error_code"]) == ("failed", "internal_error")
    per_message = now["engine"]["programming_error_in_fetch_is_recorded_per_message"]["runs"][0]["state"]
    assert [f["code"] for f in per_message["failures"]] == ["internal_error"] and per_message["scan"]["status"] == "completed"
    job = now["reanalysis"]["programming_error_is_read_failed_internal_error"]["job"]
    assert job["status"] == "completed_with_warnings" and job["issues"].get("read_failed") == 1


def test_fatal_conditions_stop_the_scan_and_transient_ones_do_not(now):
    status = lambda n: now["engine"][n]["runs"][0]["state"]["scan"]  # noqa: E731
    for fatal in ("fatal_unauthorized_in_fetch", "fatal_forbidden_in_fetch", "fatal_api_disabled_in_fetch", "fatal_permission_in_full_fetch",
                  "reauth_in_fetch", "reauth_in_list", "profile_fatal_error_stops_the_scan", "profile_reauth_stops_the_scan"):
        assert status(fatal)["status"] == "failed", fatal
    for transient in ("profile_transient_error_is_ignored", "profile_missing_method"):
        assert status(transient)["status"] == "completed", transient
    assert status("abort_after_failure_streak")["error_code"] == "rate_limited"
    assert status("abort_unavailable_streak")["error_code"] == "gmail_unavailable"


def test_the_http_scan_makes_only_read_requests_with_the_expected_shapes(now):
    requests = now["api"]["http_scan"]["requests"]
    keys = [(key, count) for key, count in requests]  # key = [method, kind, q, format, maxResults, pageToken, fields, metadataHeaders, includeSpamTrash]
    assert all(key[0] == "GET" for key, _c in keys)
    assert sum(c for key, c in keys if key[1] == "profile") == 1  # exactly one profile request for the whole scan
    assert {key[3] for key, _c in keys if key[1] == "get"} == {"metadata", "full"}
    assert all(key[8] == "false" for key, _c in keys if key[1] == "list")  # spam and trash stay excluded


def test_user_decisions_survive_a_rescan_unchanged(now):
    rescan = now["api"]["rescan_keeps_decisions"]
    decisions = {d[0]: d[1:] for d in rescan["decisions"]}
    assert decisions["sparkasse.de"] == ["not_linked", "decided", "high", "user"]
    assert decisions["paypal.de"][0] == "needs_update"
    assert rescan["accounts_unchanged"] is True


# --- the workflows now depend on the provider interface, not on Gmail ------------------------------------------------------
import re  # noqa: E402
import threading  # noqa: E402
from pathlib import Path  # noqa: E402

from app.gmail.messages import parse_message  # noqa: E402
from app.mail import ErrorCode, MailboxRef, MessagePage, MessageRef, NormalizedMessage, ProviderCapabilities, ProviderError  # noqa: E402
from app.mail.types import MailboxIdentity, MailboxStats  # noqa: E402
from app.services.reanalysis import Job, run_job  # noqa: E402
from app.services.scan_service import ScanPlan, run_scan  # noqa: E402
from tests.fakes import FakeGmail  # noqa: E402

APP = Path(m2.__file__).parents[1] / "app"


@pytest.mark.parametrize("module", ["services/scan_service.py", "services/reanalysis.py", "services/reattribution.py"])
def test_the_core_workflows_no_longer_import_the_gmail_client(module):
    source = (APP / module).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+app\.gmail", source, re.M), module
    assert "GmailClient" not in source and "GmailApiError" not in source and "parse_message" not in source


class PlainProvider:
    """A MailProvider written straight against the protocol: no Gmail client, no adapter, errors raised as ProviderError.
    It serves the same synthetic mailbox as FakeGmail, so results can be compared with the Gmail-adapter path."""

    id = "plain"
    capabilities = ProviderCapabilities(True, True, True, True, True, 500)

    def __init__(self, messages, fail=None, fail_list=None):
        self.mailbox = MailboxRef("plain", "box-1")
        self._fake = FakeGmail(messages)
        self.fail, self.fail_list = fail or {}, fail_list
        self.requests: list[str] = []

    def identity(self):
        return MailboxIdentity(self.mailbox, None)

    def stats(self):
        self.requests.append("stats")
        return MailboxStats(self._fake.mailbox_total)

    def list(self, query, cursor=None, limit=500):
        self.requests.append("list")
        if self.fail_list:
            raise self.fail_list
        page = self._fake.list_page(query, cursor, limit)
        return MessagePage(tuple(MessageRef(self.mailbox, i) for i in page.ids), page.next_token, page.estimate)

    def _get(self, ref, level, getter):
        self.requests.append(f"{level}:{ref.native_id}")
        if ref.native_id in self.fail:
            raise self.fail[ref.native_id]
        return NormalizedMessage(ref, parse_message(getter(ref.native_id)), level)

    def fetch_headers(self, ref):
        return self._get(ref, "headers", self._fake.get_message_metadata)

    def fetch_full(self, ref):
        return self._get(ref, "full", self._fake.get_message)


def _engine(provider, plan=None):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        repo = m2.new_repo(tmp)
        plan = plan or ScanPlan("historical", "all", chunk=50, page_size=500)
        sid = repo.create_scan(plan.mode, plan.period, plan.sample_size, True, plan.comprehensive)
        run_scan(sid, provider, repo, m2.OLD, plan, threading.Event(), sleep=lambda s: None)
        return m2.db_state(repo.db_path, sid)


def test_a_provider_that_has_nothing_to_do_with_gmail_gives_identical_scan_results():
    via_gmail_adapter = _engine(m2.Logged(m2.mixed_mailbox()))
    via_plain_provider = _engine(PlainProvider(m2.mixed_mailbox()))
    assert via_plain_provider == via_gmail_adapter
    assert via_plain_provider["scan"]["accounts_found"] >= 5


def test_provider_errors_raised_directly_by_a_provider_produce_the_same_scan_outcomes():
    box = m2.many(20, domains=2)
    ids = [f"{i:08x}" for i in range(20)]
    cases = [
        (ProviderError(ErrorCode.AUTH_REQUIRED, "unauthorized"), "unauthorized"),
        (ProviderError(ErrorCode.AUTH_REQUIRED, "reauth_required"), "reauth_required"),
        (ProviderError(ErrorCode.INSUFFICIENT_PERMISSIONS, "insufficient_permissions", 403), "insufficient_permissions"),
        (ProviderError(ErrorCode.FORBIDDEN, "gmail_api_disabled", 403), "gmail_api_disabled"),
    ]
    for error, expected in cases:
        in_fetch = _engine(PlainProvider(box, fail={ids[3]: error}))["scan"]
        in_list = _engine(PlainProvider(box, fail_list=error))["scan"]
        assert (in_fetch["status"], in_fetch["error_code"]) == ("failed", expected), expected
        assert (in_list["status"], in_list["error_code"]) == ("failed", expected), expected
    gone = _engine(PlainProvider(box, fail={ids[3]: ProviderError(ErrorCode.NOT_FOUND, "not_found", 404)}))
    assert gone["scan"]["status"] == "completed" and gone["failures"] == []  # a deleted message is not a failure
    flaky = _engine(PlainProvider(box, fail={ids[3]: ProviderError(ErrorCode.UNAVAILABLE, "gmail_unavailable", 503)}))
    assert flaky["scan"]["status"] == "completed" and [f["code"] for f in flaky["failures"]] == ["gmail_unavailable"]


def test_the_scan_asks_the_provider_for_statistics_exactly_once_and_never_for_unlisted_messages():
    provider = PlainProvider(m2.many(30, domains=3))
    _engine(provider)
    fetched = [r.split(":")[1] for r in provider.requests if ":" in r]
    assert provider.requests.count("stats") == 1
    assert set(fetched) <= {f"{i:08x}" for i in range(30)}


def test_reanalysis_and_reattribution_work_with_a_plain_provider():
    import tempfile
    from app.services import reattribution
    with tempfile.TemporaryDirectory() as tmp:
        repo = m2.new_repo(tmp)
        messages = m2.stale_fixture(repo)
        job = Job(1, None)
        provider = PlainProvider(messages, fail={f"{2:08x}": ProviderError(ErrorCode.NOT_FOUND, "not_found", 404)})
        run_job(job, provider, repo, m2.OLD, retry_pause=0, sleep=lambda s: None)
        assert job.status == "completed_with_warnings" and job.issues == {"unavailable": 1} and job.reanalysed == 8
        assert not [r for r in provider.requests if r.startswith("headers")]  # re-analysis reads full messages only
    out = m2.attribution(lambda: m2.Logged([]), False)  # unreadable messages are reported, not guessed
    assert out["result"]["unreadable"] == 3 and out["result"]["moves"] == 0 and out["result"]["requires_confirmation"] is False


# --- the same Gmail behaviour on a schema-8 (mailbox-aware) database ---------------------------------------------------------------
@pytest.fixture(scope="module")
def now_schema8():
    """Every scenario replayed on disposable databases created at schema 8 (explicit opt-in; temporary folders only)."""
    from app.db import SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(SCHEMA8_GATE_ENV, SCHEMA8_GATE_VALUE)
        mp.setattr(m2, "TARGET", 8)
        yield m2.normalised(m2.run_all())


@pytest.mark.parametrize("group,name", _ids(), ids=[f"{g}.{n}" for g, n in _ids()])
def test_schema8_produces_the_identical_gmail_results_as_the_pre_refactor_baseline(now_schema8, group, name):
    assert first_difference(GOLDEN[group][name], now_schema8[group][name], f"{group}.{name}@schema8") is None
