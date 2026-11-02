"""Gmail scan engine: quick sample, historical, deep, and comprehensive scans.

Pipeline (messages are streamed page by page, never loaded all at once):
  1. LIST      paginated Gmail searches -> message ids. Ids are deduplicated; ids analysed in earlier scans are
               skipped. Listing always runs to the last page so that every discovered id is accounted for.
  2. METADATA  cheap headers+snippet fetch -> "does this look like an account email?" (newsletters excluded)
  3. ANALYSE   full body fetched only for account-like mail, analysed in memory, then discarded. Normal scans cap
               this per sender domain; comprehensive scans do not. Findings are saved after every domain.
  4. RETRY     messages that could not be read get one more, gentler attempt; anything still failing goes on a
               ledger and is retried by the next scan. Failed or partly processed messages are never "done".

What the numbers mean (see ScanCoverage in the UI):
  discovered   = unique message ids Gmail returned (confirmed). Always: discovered = cached + examined + failed
                 + skipped_limit, so nothing is silently dropped.
  search_hits  = raw sum over all searches; overlapping searches count a message once per search.
  estimate     = sum of Gmail's own resultSizeEstimate: a rough guess, never used as a count.

Included mail: everything Gmail searches by default - inbox and archived ("All Mail") messages, any label.
Excluded: Spam, Trash, Drafts, Chats and messages you sent yourself.
"""

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import zip_longest

from app.analysis.classifier import account_signal, analyze_email, finding_from_metadata
from app.analysis.domains import parse_sender
from app.analysis.models import EmailKind, EmailRecord
from app.mail import ErrorCode, MailProvider, MessageRef, ProviderError
from app.mail.gmail_provider import ensure_provider, error_from_gmail_code, gmail_code, is_reauth_required
from app.phone.numbers import OldNumber
from app.services.repository import Repository

log = logging.getLogger(__name__)

SCOPE = "-in:chats -in:drafts -from:me"

_SUBJ_VERIFY = '"verification code" OR "security code" OR "one-time" OR "verify your" OR "verify account" OR Bestätigungscode OR Verifizierungscode OR Einmalcode OR Sicherheitscode'
_SUBJ_REGISTER = 'welcome OR Willkommen OR "confirm your" OR "activate your" OR "account created" OR "your new account" OR Registrierung OR "Bestätige deine" OR "Bestätigen Sie"'
_SUBJ_SECURITY = '"security alert" OR Sicherheitswarnung OR "new sign-in" OR "new login" OR "neue Anmeldung" OR "password reset" OR "reset your password" OR "Passwort zurücksetzen" OR "Passwort geändert" OR "two-step" OR "two-factor" OR Zwei-Faktor OR 2FA'
_SUBJ_RECOVERY = '"account recovery" OR "recover your account" OR "Konto wiederherstellen" OR Kontowiederherstellung'
_BODY_PHONE = '("phone number" OR "mobile number" OR SMS OR Telefonnummer OR Handynummer OR Rufnummer OR "text message") (verify OR verification OR security OR account OR code OR Konto OR Bestätigung OR Sicherheit)'

TARGETED_QUERIES = [
    f"subject:({_SUBJ_VERIFY})",
    f"subject:({_SUBJ_REGISTER})",
    f"subject:({_SUBJ_SECURITY})",
    f"subject:({_SUBJ_RECOVERY})",
    _BODY_PHONE,
]
# Deep scan adds sender-based discovery, so services that use unpredictable subjects are still found.
DISCOVERY_QUERIES = [
    "from:(noreply OR no-reply OR donotreply OR do-not-reply OR no_reply) -category:promotions -category:social",
    "from:(accounts OR account OR security OR login OR auth OR verify OR identity OR members OR membership)",
    "category:updates -category:promotions",
]
_PERIOD_DAYS = {"12m": 365, "3y": 3 * 365}
_KIND_RANK = {EmailKind.SECURITY: 0, EmailKind.VERIFICATION: 1, EmailKind.REGISTRATION: 2, EmailKind.ACCOUNT_ACTIVITY: 3}
_FATAL = {"unauthorized", "forbidden", "gmail_api_disabled", "insufficient_permissions"}
_MAX_FAIL_STREAK = 25

USER_MESSAGES = {
    # expired / revoked credentials
    "reauth_required": "Gmail access expired or was revoked. Go to the Gmail page and reconnect.",
    "unauthorized": "Gmail rejected the stored credentials. Go to the Gmail page and reconnect.",
    # permissions / configuration
    "insufficient_permissions": "The Gmail read-only permission is missing. Reconnect Gmail and tick the permission on Google's consent screen.",
    "forbidden": "Gmail denied this request. Reconnect Gmail; if it persists, check the OAuth consent screen and test-user settings.",
    "gmail_api_disabled": "The Gmail API is not enabled for your Google Cloud project. Enable it, wait a minute, then retry.",
    # quota / availability / network
    "rate_limited": "Gmail kept rate-limiting requests. Results found so far were kept; try again in a few minutes.",
    "gmail_unavailable": "Gmail was temporarily unavailable. Results found so far were kept; try again later.",
    "network_error": "Could not reach Gmail. Check your internet connection. Results found so far were kept.",
    # our own request was rejected
    "invalid_request": "Gmail rejected one of NumberTrace's search requests (a bug in NumberTrace, not your account). Please report it.",
}

# Warning codes stored on a finished scan (the UI turns them into explanations).
W_UNREADABLE = "unreadable"  # some messages could not be read and wait for a retry
W_LIMIT = "limit_reached"  # the configured message cap stopped fetching; skipped ids were counted, not lost
W_CAPPED = "capped_per_domain"  # some account emails were judged from headers alone (per-domain full-text cap)


def describe_failure(code: str, status: int | None = None, reason: str | None = None) -> str:
    """Sanitized, actionable message. Only a code, an HTTP status number and Google's reason code are ever included."""
    base = USER_MESSAGES.get(code)
    if base is None:
        base = "Gmail returned an unexpected response" + (f" (HTTP {status})" if status else "") + ". Please report it."
    if code == "invalid_request" and status:
        base += f" [HTTP {status}{', ' + reason if reason else ''}]"
    return base


@dataclass(frozen=True)
class ScanPlan:
    mode: str  # quick | historical | deep
    period: str | None = None  # 12m | 3y | all  (historical/deep)
    sample_size: int = 25  # quick: total messages examined
    message_limit: int = 20_000  # historical/deep: safety cap on messages examined
    per_domain_full_cap: int | None = 10  # full-body fetches per sender domain; None = unlimited
    comprehensive: bool = False  # list the WHOLE mailbox, no caps, reprocess metadata-only cache entries
    page_size: int = 500
    workers: int = 4
    chunk: int = 100
    retry_pause: float = 5.0  # seconds before the in-scan retry round

    @property
    def full_cap(self) -> int | None:
        return None if self.comprehensive else self.per_domain_full_cap

    @property
    def limit(self) -> float:
        if self.mode == "quick":
            return self.sample_size
        return float("inf") if self.comprehensive else self.message_limit


class ScanAborted(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def build_queries(plan: ScanPlan, today: date | None = None) -> list[str]:
    if plan.comprehensive:
        queries = [""]  # no keyword filter: every message inside the scope below
    else:
        queries = list(TARGETED_QUERIES) + (DISCOVERY_QUERIES if plan.mode == "deep" else [])
    suffix = f" {SCOPE}"
    if plan.mode != "quick" and plan.period in _PERIOD_DAYS:
        since = (today or date.today()) - timedelta(days=_PERIOD_DAYS[plan.period])
        suffix += f" after:{since:%Y/%m/%d}"
    return [f"{q}{suffix}".strip() for q in queries]


@dataclass
class _State:
    """Everything a running scan counts. discovered = cached + examined + failed_meta + skipped_limit."""

    scan_id: int = 0
    search_hits: int = 0
    discovered: int = 0
    cached: int = 0
    examined: int = 0  # messages whose headers were read successfully
    attempted: int = 0  # header fetches tried (counts against the limit)
    full: int = 0
    metadata_only: int = 0
    skipped_limit: int = 0
    queries_total: int = 0
    queries_done: int = 0
    mailbox_total: int | None = None
    estimates: dict[int, int] = field(default_factory=dict)
    fail_streak: int = 0
    last_failure: str = ""
    failed_meta: dict[str, str] = field(default_factory=dict)  # message id -> code
    failed_full: dict[str, tuple[EmailRecord, str]] = field(default_factory=dict)
    pending: dict[str, list[EmailRecord]] = field(default_factory=lambda: defaultdict(list))
    services: set[str] = field(default_factory=set)
    new_services: set[str] = field(default_factory=set)
    resolved: list[str] = field(default_factory=list)  # ids that were on the failure ledger and now succeeded

    @property
    def failed(self) -> int:
        return len(self.failed_meta) + len(self.failed_full)


def _safe(fn, *args):
    """Run a fetch in a worker thread; never let one bad message kill the scan. No content is logged."""
    try:
        return ("ok", fn(*args))
    except ProviderError as exc:
        if exc.code is ErrorCode.NOT_FOUND:
            return ("gone", None)
        # The scan engine keeps passing failure codes around as the short text it always used (stored on the ledger, shown
        # in messages), so the provider's own code is used here, not the neutral category.
        return ("fatal", "reauth_required") if is_reauth_required(exc) else ("err", gmail_code(exc))
    except Exception as exc:
        log.warning("Message fetch failed with an internal error: %s", type(exc).__name__)
        return ("err", "internal_error")


def _fetch_metadata(provider: MailProvider, message_id: str) -> EmailRecord:
    return provider.fetch_headers(MessageRef(provider.mailbox, message_id)).record


def _fetch_full(provider: MailProvider, message_id: str) -> EmailRecord:
    return provider.fetch_full(MessageRef(provider.mailbox, message_id)).record


def _outcome(status: str, payload, n: _State) -> tuple[EmailRecord | None, str | None]:
    """(record, failure_code). Raises on conditions that must stop the whole scan."""
    if status == "ok":
        n.fail_streak = 0
        return payload, None
    if status == "gone":  # deleted since it was listed: nothing to read, nothing to retry
        n.fail_streak = 0
        return None, None
    if status == "fatal":
        raise error_from_gmail_code("reauth_required")
    n.fail_streak += 1
    n.last_failure = payload
    if payload in _FATAL:
        raise error_from_gmail_code(payload)
    return None, payload


def _check_abort(n: _State) -> None:
    """Called AFTER a failure has been recorded, so the message that tripped the limit is not lost."""
    if n.fail_streak >= _MAX_FAIL_STREAK:
        raise ScanAborted(n.last_failure)


def _progress(repo: Repository, scan_id: int, phase: str, n: _State) -> None:
    repo.update_progress(
        scan_id, phase=phase, messages_listed=n.search_hits, discovered=n.discovered,
        estimate_hits=sum(n.estimates.values()) if n.estimates else None, mailbox_total=n.mailbox_total,
        messages_examined=n.examined, messages_cached=n.cached, messages_failed=len(n.failed_meta),
        full_failed=len(n.failed_full), pending_retry=n.failed,
        full_fetched=n.full, metadata_only=n.metadata_only, skipped_limit=n.skipped_limit,
        accounts_found=len(n.services), new_services=len(n.new_services),
        updated_services=len(n.services - n.new_services), queries_total=n.queries_total, queries_done=n.queries_done,
    )


def _iter_pages(provider: MailProvider, plan: ScanPlan, cancel: threading.Event, n: _State, retry_ids: list[str]) -> Iterator[list[str]]:
    """Yields lists of ids. Always pages to the end of every search (unless cancelled)."""
    queries = build_queries(plan)
    n.queries_total = len(queries)
    if retry_ids:
        yield retry_ids  # messages that failed in an earlier scan are retried first, whatever the mode
    if plan.mode == "quick":
        # One page per query, interleaved so every category is represented in a small sample.
        pages = []
        for i, q in enumerate(queries):
            page = provider.list(q, None, plan.sample_size)
            ids = [ref.native_id for ref in page.refs]
            if page.estimate is not None:
                n.estimates[i] = page.estimate
            n.queries_done += 1
            n.search_hits += len(ids)
            pages.append(ids)
        yield [i for batch in zip_longest(*pages) for i in batch if i]
        return
    for qi, query in enumerate(queries):
        token = None
        while True:
            if cancel.is_set():
                return
            page = provider.list(query, token, plan.page_size)
            ids = [ref.native_id for ref in page.refs]
            if page.estimate is not None:
                n.estimates[qi] = page.estimate  # keeps changing as pages are read; only ever shown as "about"
            n.search_hits += len(ids)
            yield ids
            token = page.next_cursor
            if not token:
                break
        n.queries_done += 1


def _save_findings(repo: Repository, scan_id: int, findings: list, n: _State) -> None:
    res = repo.save_findings(scan_id, findings)
    n.services.update(res.domains)
    n.new_services.update(res.created)


def _flush_pending_headers_only(repo: Repository, scan_id: int, n: _State) -> None:
    """Cancelled/aborted: keep what was discovered from headers, but mark those messages as NOT fully analysed
    (failure ledger, code 'interrupted') so the next scan opens them."""
    recs = [r for group in n.pending.values() for r in group]
    findings = [f for r in recs if (f := finding_from_metadata(r))]
    _save_findings(repo, scan_id, findings, n)
    repo.record_failures(scan_id, [(r.message_id, "full", "interrupted") for r in recs])
    n.metadata_only += len(findings)
    n.pending.clear()


def _classify(rec: EmailRecord, n: _State) -> bool:
    """File an examined message under its sender domain if it looks like account mail. Returns True if kept."""
    sender = parse_sender(rec.from_header)
    if sender and not sender.is_personal and account_signal(rec):
        n.pending[sender.domain].append(rec)
        return True
    return False


def _analyse_domain(domain, recs, plan, old, provider, repo, scan_id, n, pool, ledger: set[str]) -> None:
    recs.sort(key=lambda r: (_KIND_RANK[account_signal(r)], -(r.sent_at.timestamp() if r.sent_at else 0)))
    cap = plan.full_cap
    top, rest = (recs, []) if cap is None else (recs[:cap], recs[cap:])
    findings, no_finding = [], []
    mapper = pool.map if pool else map
    for rec, (status, payload) in zip(top, mapper(lambda r: _safe(_fetch_full, provider, r.message_id), top)):
        full, failure = _outcome(status, payload, n)
        if failure:  # keep the service (headers say it exists) but do NOT treat the message as analysed
            n.failed_full[rec.message_id] = (rec, failure)
            if (f := finding_from_metadata(rec)):
                findings.append(f)
            _check_abort(n)
            continue
        if full is None:
            continue
        n.full += 1
        n.failed_full.pop(rec.message_id, None)
        if rec.message_id in ledger:
            n.resolved.append(rec.message_id)
        finding = analyze_email(full, old)
        (findings if finding else no_finding).append(finding or rec.message_id)
    skipped = [f for r in rest if (f := finding_from_metadata(r))]
    n.metadata_only += len(skipped)
    repo.mark_seen(no_finding)
    _save_findings(repo, scan_id, findings + skipped, n)


def _stage1(provider, repo, plan, cancel, n, known, retry_ids, pool, ledger) -> bool:
    """List + metadata. Returns False if cancelled."""
    this_scan: set[str] = set()
    limit = plan.limit
    for page in _iter_pages(provider, plan, cancel, n, retry_ids):
        fresh = []
        for mid in page:
            if mid in this_scan:
                continue
            this_scan.add(mid)
            n.discovered += 1
            if mid in known:
                n.cached += 1
            else:
                fresh.append(mid)
        room = int(max(min(limit - n.attempted, len(fresh)), 0))
        take, skipped = fresh[:room], fresh[room:]
        n.skipped_limit += len(skipped)  # counted, never discarded silently

        for start in range(0, len(take), plan.chunk):
            if cancel.is_set():
                return False
            batch = take[start : start + plan.chunk]
            n.attempted += len(batch)
            ignored = []
            for mid, (status, payload) in zip(batch, pool.map(lambda i: _safe(_fetch_metadata, provider, i), batch)):
                rec, failure = _outcome(status, payload, n)
                if failure:
                    n.failed_meta[mid] = failure
                    _check_abort(n)
                    continue
                n.examined += 1
                if mid in ledger:
                    n.resolved.append(mid)
                if not (rec and _classify(rec, n)):
                    ignored.append(mid)
            repo.mark_seen(ignored)
            _progress(repo, n.scan_id, "listing", n)
        _progress(repo, n.scan_id, "listing", n)
        if cancel.is_set():
            return False
    return True


def _retry_round(provider, repo, plan, old, cancel, n, ledger, sleep) -> None:
    """One more, gentler (sequential) attempt for every message that failed. Anything still failing stays failed."""
    if cancel.is_set() or not (n.failed_meta or n.failed_full):
        return
    sleep(plan.retry_pause)
    n.fail_streak = 0
    for mid in list(n.failed_meta):
        if cancel.is_set():
            return
        status, payload = _safe(_fetch_metadata, provider, mid)
        if status == "gone":
            del n.failed_meta[mid]
        elif status == "ok":
            del n.failed_meta[mid]
            n.examined += 1
            if mid in ledger:
                n.resolved.append(mid)
            if not _classify(payload, n):
                repo.mark_seen([mid])
        elif status == "err":
            n.failed_meta[mid] = payload  # keep the latest code
    retry_domains = dict(n.pending)
    n.pending.clear()
    for domain, recs in retry_domains.items():
        _analyse_domain(domain, recs, plan, old, provider, repo, n.scan_id, n, None, ledger)
    for mid, (rec, _old_code) in list(n.failed_full.items()):
        if cancel.is_set():
            return
        status, payload = _safe(_fetch_full, provider, mid)
        if status == "ok":
            del n.failed_full[mid]
            n.full += 1
            if mid in ledger:
                n.resolved.append(mid)
            finding = analyze_email(payload, old)
            if finding:
                _save_findings(repo, n.scan_id, [finding], n)
            else:
                repo.mark_seen([mid])
        elif status == "gone":
            del n.failed_full[mid]
        elif status == "err":
            n.failed_full[mid] = (rec, payload)


def _run(scan_id, provider, repo, old, plan, cancel, n: _State, sleep) -> bool:
    """True if every stage ran to its end (not stopped by a cancel request)."""
    n.scan_id = scan_id
    ledger = set(repo.failure_ids())
    known = repo.seen_ids(reprocess_metadata_only=plan.comprehensive)
    try:
        stats = provider.stats()  # the one mailbox-statistics request of the whole scan
        n.mailbox_total = stats.messages_total if stats else None
    except ProviderError as exc:
        if exc.fatal:  # lost authorization or permission would fail every request that follows: stop now
            raise
    except AttributeError:
        pass
    _progress(repo, scan_id, "listing", n)

    with ThreadPoolExecutor(max_workers=plan.workers) as pool:
        finished_listing = _stage1(provider, repo, plan, cancel, n, known, sorted(ledger), pool, ledger)
        if not finished_listing:
            return False
        _progress(repo, scan_id, "analysing", n)
        for domain, recs in sorted(n.pending.items(), key=lambda kv: -len(kv[1])):
            if cancel.is_set():
                return False
            del n.pending[domain]
            _analyse_domain(domain, recs, plan, old, provider, repo, scan_id, n, pool, ledger)
            _progress(repo, scan_id, "analysing", n)
    _retry_round(provider, repo, plan, old, cancel, n, ledger, sleep)
    return not cancel.is_set()


def run_scan(
    scan_id: int,
    client,  # a MailProvider; a bare Gmail client (or test double) is wrapped, so existing callers keep working
    repo: Repository,
    old: OldNumber | None,
    plan: ScanPlan,
    cancel: threading.Event,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    n = _State()
    status, code, message = "completed", None, None
    try:
        finished = _run(scan_id, ensure_provider(client), repo, old, plan, cancel, n, sleep)
        if cancel.is_set() and not finished:
            status = "cancelled"  # only when the stop request really cut work short
    except ProviderError as exc:
        # The provider's own code is what has always been recorded and shown (e.g. "gmail_unavailable"), with its HTTP
        # status and reason: nothing the user sees changes.
        code = gmail_code(exc)
        if is_reauth_required(exc):
            status, message = "failed", describe_failure("reauth_required")
        else:
            log.warning("Scan %s failed: code=%s status=%s", scan_id, code, exc.status)
            status, message = "failed", describe_failure(code, exc.status, exc.reason)
    except ScanAborted as exc:
        log.warning("Scan %s failed: code=%s status=%s", scan_id, exc.code, None)
        status, code = "failed", exc.code
        message = describe_failure(exc.code, None, None)
    except Exception as exc:
        # Deliberately only the exception *class*: its text/traceback could contain message content.
        log.error("Scan %s failed with an internal error: %s", scan_id, type(exc).__name__)
        status, code = "failed", "internal_error"
        message = ("NumberTrace hit an internal error while scanning. Results found so far were kept. "
                   "Check the backend console for the error code.")

    # Whatever happened: keep partial work, queue unfinished messages for the next scan, store final numbers.
    try:
        if n.pending:
            _flush_pending_headers_only(repo, scan_id, n)
        repo.record_failures(scan_id, [(m, "metadata", c) for m, c in n.failed_meta.items()]
                             + [(m, "full", c) for m, (_r, c) in n.failed_full.items()])
        unresolved = set(n.failed_meta) | set(n.failed_full)
        repo.clear_failures([m for m in n.resolved if m not in unresolved])
        _progress(repo, scan_id, "finishing", n)
        warnings = []
        if n.failed:  # this scan's own unresolved messages (older ledger entries don't taint it)
            warnings.append(W_UNREADABLE)
        if plan.mode != "quick" and n.skipped_limit:
            warnings.append(W_LIMIT)
        if plan.mode != "quick" and not plan.comprehensive and n.metadata_only:
            warnings.append(W_CAPPED)
        repo.update_progress(scan_id, pending_retry=repo.failure_count())
        if not repo.finish_scan(scan_id, status, code, message, warnings):
            log.warning("Scan %s was already finished by someone else; its final state was left untouched", scan_id)
    except Exception as exc:  # the bookkeeping itself must never leave a scan stuck as "running"
        log.error("Scan %s bookkeeping failed: %s", scan_id, type(exc).__name__)
        repo.finish_scan(scan_id, "failed", "internal_error", "NumberTrace could not save the scan summary.")
