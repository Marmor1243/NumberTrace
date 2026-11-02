"""Re-analysis of stored findings with the current classifier, without a mailbox scan.

Only the Gmail messages behind *stale* findings are fetched again (by their stored ids), read-only, analysed in
memory and discarded. A finding is re-classified in place only after its message was read AND analysed successfully:
deleted or unreadable messages keep their old finding and its "needs re-analysis" flag, so one failed request never
erases evidence. Writes are transactional per chunk. The result is historical email evidence, never a check of the
third-party account's current settings.

Diagnostics (v0.4): every finding that is still stale when a job ends is recorded with the reason, so "why is this
still marked?" always has an answer. Codes (never message content):
  unavailable      the message is no longer in Gmail
  read_failed      Gmail could not be read (detail = Gmail error code, e.g. rate_limited)
  analysis_error   the message was read but the classifier raised on it (detail = exception class)
  not_attempted    the job was cancelled or aborted before reaching it
  unexplained      still stale although nothing went wrong: would indicate a bug, reported instead of hidden
A job is only "completed" if nothing is left stale; otherwise it is "completed_with_warnings" with the counts.
"""

import logging
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.analysis.association import classify_association
from app.analysis.classifier import _clean_subject, analyze_email
from app.analysis.models import EmailKind, EvidenceLevel, Finding
from app.mail import ErrorCode, MessageRef, ProviderError
from app.mail.gmail_provider import ensure_provider, error_from_gmail_code, gmail_code, is_reauth_required
from app.phone.numbers import OldNumber
from app.services.repository import Repository
from app.services.scan_service import _FATAL, describe_failure

log = logging.getLogger(__name__)
CHUNK = 20
MAX_FAIL_STREAK = 10
RETRY_PAUSE = 3.0  # seconds before the single retry round for transient read failures
_TRANSIENT_NEVER = {"unavailable", "analysis_error"}


class Busy(Exception):
    pass


@dataclass
class Job:
    id: int
    service_id: int | None  # None = every service with stale findings
    total: int = 0
    done: int = 0  # messages handled (re-read, unavailable or failed)
    reanalysed: int = 0
    unavailable: int = 0  # no longer in Gmail: old finding kept, still flagged
    failed: int = 0  # could not be read or analysed: old finding kept, still flagged
    retried: int = 0  # transient failures recovered by the single retry round
    remaining_stale: int | None = None  # stale findings left in scope when the job ended
    issues: dict = field(default_factory=dict)  # reason code -> count, for the findings that are still stale
    status: str = "running"  # running | completed | completed_with_warnings | cancelled | failed
    error_code: str | None = None
    error_message: str | None = None
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    finished_at: str | None = None
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def view(self) -> dict:
        return {
            "id": self.id, "service_id": self.service_id, "status": self.status, "total": self.total, "done": self.done,
            "reanalysed": self.reanalysed, "unavailable": self.unavailable, "failed": self.failed, "retried": self.retried,
            "remaining_stale": self.remaining_stale, "issues": dict(self.issues),
            "error_code": self.error_code, "error_message": self.error_message, "started_at": self.started_at,
            "finished_at": self.finished_at, "cancel_requested": self.cancel.is_set() and self.status == "running",
        }


class ReanalysisJobs:
    """In-memory registry: one job at a time. Results live in the database; a job lost to a shutdown just stops
    (finished chunks are already committed) and can be started again."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next = 1
        self._jobs: dict[int, Job] = {}

    def start(self, service_id: int | None) -> Job:
        with self._lock:
            if any(j.status == "running" for j in self._jobs.values()):
                raise Busy()
            job = Job(self._next, service_id)
            self._next += 1
            self._jobs[job.id] = job
            for old in sorted(self._jobs)[:-5]:  # keep the last few for display
                del self._jobs[old]
            return job

    def get(self, job_id: int) -> Job | None:
        return self._jobs.get(job_id)

    def current(self) -> Job | None:
        """The running job, else the most recent finished one."""
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.id)
            running = [j for j in jobs if j.status == "running"]
            return (running or jobs[-1:] or [None])[0]


def _fallback(rec, domain: str, name: str) -> Finding:
    """The email was read and, under the current rules, has no account/phone signal. The old finding is replaced by a
    plain 'discovered' record so the service is not left with misleading phone evidence (or with none at all)."""
    context = classify_association(rec.subject, rec.snippet, rec.text, None, rec.list_unsubscribe or rec.bulk).context.value
    kind = EmailKind.MARKETING if context == "marketing" else EmailKind.ACCOUNT_ACTIVITY
    return Finding(rec.message_id, domain, name, kind, EvidenceLevel.DISCOVERED, "reanalysed_no_signal",
                   None, None, _clean_subject(rec.subject), rec.sent_at, context)


def _read(source, message_id: str):
    """Reads one stored message in full through the mail provider (a bare Gmail client is wrapped). Shared with
    re-attribution. Returns ("ok", EmailRecord) | ("gone", None) | ("err", code); never raises for a provider condition."""
    try:
        provider = ensure_provider(source)
        return "ok", provider.fetch_full(MessageRef(provider.mailbox, message_id)).record
    except ProviderError as exc:
        return ("gone", None) if exc.code is ErrorCode.NOT_FOUND else ("err", gmail_code(exc))
    except Exception as exc:  # noqa: BLE001 - never let one message end the job; log only the class
        log.warning("Re-analysis fetch failed with an internal error: %s", type(exc).__name__)
        return "err", "internal_error"


def _analyse(payload, old, domain: str, name: str) -> tuple[Finding | None, str | None]:
    """(finding, error_class). An exception on one message must not abort the whole job."""
    try:
        return analyze_email(payload, old) or _fallback(payload, domain, name), None
    except Exception as exc:  # noqa: BLE001 - class name only: the text could contain message content
        log.warning("Re-analysis could not analyse a message: %s", type(exc).__name__)
        return None, type(exc).__name__


def run_job(job: Job, client, repo: Repository, old: OldNumber | None, retry_pause: float = RETRY_PAUSE,
            sleep=time.sleep) -> None:
    streak = 0
    issues: dict[str, tuple[int, str, str | None]] = {}  # message_id -> (service_id, code, detail)
    targets: list[tuple[int, str]] = []
    try:
        targets = repo.stale_findings(job.service_id)
        job.total = len(targets)
        names = {s["id"]: (s["domain"], s["service_name"]) for s in repo.list_services(include_dismissed=True)}

        def process(chunk, results) -> None:
            nonlocal streak
            updates = []
            for (service_id, message_id), (status, payload) in zip(chunk, results):
                domain, name = names.get(service_id, ("", ""))
                if status == "ok":
                    streak = 0
                    finding, error = _analyse(payload, old, domain, name)
                    if finding is None:
                        issues[message_id] = (service_id, "analysis_error", error)
                    elif finding.message_id != message_id:
                        issues[message_id] = (service_id, "unexplained", "id_mismatch")
                    else:
                        updates.append(finding)
                        issues.pop(message_id, None)
                elif status == "gone":
                    streak = 0
                    issues[message_id] = (service_id, "unavailable", None)
                else:
                    streak += 1
                    issues[message_id] = (service_id, "read_failed", payload)
                    job.error_code = payload
                    if payload in _FATAL or payload == "reauth_required":
                        raise error_from_gmail_code(payload)
            repo.replace_findings(updates)  # one transaction per chunk: all or nothing

        reached = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            for start in range(0, len(targets), CHUNK):
                if job.cancel.is_set():
                    break
                chunk = targets[start : start + CHUNK]
                reached = start + len(chunk)
                results = list(pool.map(lambda t: _read(client, t[1]), chunk))
                job.done += len(chunk)
                try:
                    process(chunk, results)
                finally:
                    job.unavailable = sum(1 for v in issues.values() if v[1] == "unavailable")
                    job.failed = sum(1 for v in issues.values() if v[1] in ("read_failed", "analysis_error"))
                    job.reanalysed = job.done - len(issues)
                if streak >= MAX_FAIL_STREAK:
                    raise error_from_gmail_code(job.error_code or "gmail_unavailable")

        # One bounded retry round (never a loop) for failures that may be transient: rate limits, network, 5xx.
        retryable = [t for t in targets if issues.get(t[1], (0, "", None))[1] == "read_failed"]
        if retryable and not job.cancel.is_set():
            sleep(retry_pause)
            streak = 0
            for start in range(0, len(retryable), CHUNK):
                if job.cancel.is_set():
                    break
                chunk = retryable[start : start + CHUNK]
                results = [_read(client, m) for _s, m in chunk]
                before = len(issues)
                process(chunk, results)
                job.retried += sum(1 for _s, m in chunk if m not in issues)
            job.unavailable = sum(1 for v in issues.values() if v[1] == "unavailable")
            job.failed = sum(1 for v in issues.values() if v[1] in ("read_failed", "analysis_error"))
            job.reanalysed = job.total - len(issues) - sum(1 for t in targets[reached:] if t[1] not in issues)

        for service_id, message_id in targets[reached:]:  # cancelled or aborted before reaching these
            issues.setdefault(message_id, (service_id, "not_attempted", "cancelled" if job.cancel.is_set() else None))

        job.status = "cancelled" if job.cancel.is_set() and job.done < job.total else "completed"
    except ProviderError as exc:
        code = gmail_code(exc)
        job.status, job.error_code = "failed", code
        job.error_message = describe_failure("reauth_required") if is_reauth_required(exc) else describe_failure(code, exc.status, exc.reason)
    except Exception as exc:  # noqa: BLE001 - class only: the text could contain message content
        log.error("Re-analysis failed with an internal error: %s", type(exc).__name__)
        job.status, job.error_code = "failed", "internal_error"
        job.error_message = "NumberTrace hit an internal error while re-analysing. Findings already updated were kept."
    finally:
        try:
            _finish(job, repo, targets, issues)
        except Exception as exc:  # noqa: BLE001
            log.error("Re-analysis bookkeeping failed: %s", type(exc).__name__)
            if job.status in ("running", "completed"):
                job.status, job.error_code = "failed", "internal_error"
        job.finished_at = datetime.now(UTC).isoformat(timespec="seconds")


def _finish(job: Job, repo: Repository, targets: list[tuple[int, str]], issues: dict) -> None:
    """Final reconciliation against the database: what is *actually* still stale decides the outcome."""
    still = {m: s for s, m in repo.stale_findings(job.service_id)}
    scoped = {m for _s, m in targets}
    final: dict[str, tuple[int, str, str | None]] = {}
    for message_id, service_id in still.items():
        if message_id in scoped:  # findings that appeared after the job started are not this job's business
            final[message_id] = issues.get(message_id, (service_id, "unexplained", None))
    rows = [(s, m, code, detail) for m, (s, code, detail) in final.items()]
    repo.save_reanalysis_issues(job.id, rows)
    job.remaining_stale = len(final)
    job.issues = dict(Counter(code for _s, code, _d in final.values()))
    job.reanalysed = len(scoped) - len(final)
    job.unavailable = job.issues.get("unavailable", 0)
    job.failed = job.issues.get("read_failed", 0) + job.issues.get("analysis_error", 0)
    if job.status == "completed" and final:
        job.status = "completed_with_warnings"
        if job.issues.get("read_failed") and not job.error_message:
            job.error_message = describe_failure(job.error_code or "gmail_unavailable")
    if job.status == "completed" and job.error_code:
        job.error_code = None
