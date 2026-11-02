import math
import threading
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from app.context import AppContext, get_ctx
from app.gmail.client import GmailApiError
from app.gmail.session import ReauthRequired
from app.services.scan_service import ScanPlan, run_scan

router = APIRouter(prefix="/api", tags=["scans"])
SAMPLE_SIZE_KEY = "scan_sample_size"
MESSAGE_LIMIT_KEY = "scan_message_limit"
DEFAULT_MESSAGE_LIMIT = 20_000
HEARTBEAT_SECONDS = 5
_HEADERS_PER_SECOND = 20  # conservative real-world throughput of the rate-limited metadata pass


class StartScan(BaseModel):
    mode: Literal["quick", "historical", "deep"] = "quick"
    period: Literal["12m", "3y", "all"] | None = None
    comprehensive: bool = False  # explicit opt-in: whole mailbox, every account email read in full


def sample_size(ctx: AppContext) -> int:
    stored = ctx.repo.get_setting(SAMPLE_SIZE_KEY)
    return min(max(int(stored) if stored else ctx.settings.scan_default_messages, 5), ctx.settings.scan_max_messages)


def message_limit(ctx: AppContext) -> int:
    stored = ctx.repo.get_setting(MESSAGE_LIMIT_KEY)
    return min(max(int(stored) if stored else DEFAULT_MESSAGE_LIMIT, 100), 200_000)


def scan_view(scan: dict | None, cancel_requested: bool = False) -> dict | None:
    """Adds `outcome`: running | failed | cancelled | completed | completed_with_warnings."""
    if scan is None:
        return None
    outcome = scan["status"]
    if outcome == "completed" and scan.get("warnings"):
        outcome = "completed_with_warnings"
    return {**scan, "outcome": outcome, "cancel_requested": cancel_requested and outcome == "running"}


def _views(ctx: AppContext, scans: list[dict]) -> list[dict]:
    return [scan_view(s, ctx.scan_controls.get(s["id"]) is not None and ctx.scan_controls[s["id"]].is_set()) for s in scans]


def _heartbeat(repo, scan_id: int, stop: threading.Event) -> None:
    """Proves a worker exists. If the process dies this stops, and the scan is later declared interrupted."""
    while not stop.wait(HEARTBEAT_SECONDS):
        try:
            repo.heartbeat(scan_id)
        except Exception:  # noqa: BLE001 - a busy database must not kill the scan
            pass


def _run(ctx: AppContext, scan_id: int, plan: ScanPlan, cancel: threading.Event) -> None:
    """The scan job. It lives in a backend worker thread and knows nothing about browser tabs or pages."""
    stop = threading.Event()
    threading.Thread(target=_heartbeat, args=(ctx.repo, scan_id, stop), daemon=True, name=f"scan-{scan_id}-heartbeat").start()
    try:
        run_scan(scan_id, ctx.scan_provider(), ctx.repo, ctx.phone.load().old_number(), plan, cancel)
    except Exception as exc:  # run_scan finalises on its own; this is the last line of defence against a stuck "running"
        ctx.repo.finish_scan(scan_id, "failed", "internal_error",
                             f"NumberTrace hit an internal error ({type(exc).__name__}). Results found so far were kept.")
    finally:
        stop.set()
        ctx.scan_controls.pop(scan_id, None)


@router.get("/scans/diagnostics")
def diagnostics(ctx: AppContext = Depends(get_ctx)):
    """Coverage context for the Scans page. `mailbox_total` is Gmail's own message count (all mail, including
    Spam/Trash) obtained with one profile call; it is not the number of scannable or candidate messages."""
    mailbox_total, error = None, None
    creds = ctx.tokens.load()
    if creds is not None and not creds.needs_reauth:
        try:
            mailbox_total = ctx.gmail_client().profile().get("messagesTotal")
        except (GmailApiError, ReauthRequired) as exc:
            error = getattr(exc, "code", "reauth_required")
    cache = ctx.repo.cache_stats()
    known = cache["analysed_current"] + cache["metadata_only"] + cache["not_account_related"]
    minutes = None
    if mailbox_total is not None:
        minutes = max(1, math.ceil(max(mailbox_total - known, 0) / _HEADERS_PER_SECOND / 60))
    return {"mailbox_total": mailbox_total, "mailbox_total_error": error, "cache": cache,
            "known_messages": known, "estimated_minutes_comprehensive": minutes}


@router.post("/scans", status_code=202)
def start_scan(background: BackgroundTasks, body: StartScan | None = None, ctx: AppContext = Depends(get_ctx)):
    body = body or StartScan()
    if body.comprehensive and body.mode == "quick":
        raise HTTPException(422, {"code": "comprehensive_needs_history", "message": "Comprehensive scans cover your history; choose Historical or Deep."})
    creds = ctx.tokens.load()
    if creds is None or creds.needs_reauth:
        raise HTTPException(409, {"code": "not_connected", "message": "Connect Gmail before scanning."})
    ctx.reconcile_scans()  # a scan left "running" by a dead process must not block a new one
    if ctx.repo.running_scan_id() is not None:
        raise HTTPException(409, {"code": "scan_running", "message": "A scan is already running."})
    period = None if body.mode == "quick" else (body.period or "all")
    plan = ScanPlan(
        mode=body.mode,
        period=period,
        sample_size=sample_size(ctx),
        message_limit=message_limit(ctx),
        per_domain_full_cap=15 if body.mode == "deep" else 10,
        comprehensive=body.comprehensive,
    )
    matching = ctx.phone.load().old_e164 is not None
    shown_limit = plan.sample_size if plan.mode == "quick" else (0 if plan.comprehensive else plan.message_limit)
    scan_id = ctx.repo.create_scan(plan.mode, period, shown_limit, matching, plan.comprehensive)
    cancel = threading.Event()
    ctx.scan_controls[scan_id] = cancel
    background.add_task(_run, ctx, scan_id, plan, cancel)
    return _views(ctx, [ctx.repo.get_scan(scan_id)])[0]


@router.post("/scans/{scan_id}/cancel")
def cancel_scan(scan_id: int, ctx: AppContext = Depends(get_ctx)):
    event = ctx.scan_controls.get(scan_id)
    if event is None:
        raise HTTPException(409, {"code": "not_running", "message": "That scan is not running."})
    event.set()
    return _views(ctx, [ctx.repo.get_scan(scan_id)])[0]


@router.get("/scans")
def list_scans(ctx: AppContext = Depends(get_ctx)):
    ctx.reconcile_scans()
    return _views(ctx, ctx.repo.list_scans())


@router.get("/scans/active")
def active_scan(ctx: AppContext = Depends(get_ctx)):
    """The running scan (or null). Cheap enough to poll from every page; the scan itself never depends on being polled."""
    ctx.reconcile_scans()
    running_id = ctx.repo.running_scan_id()
    return _views(ctx, [ctx.repo.get_scan(running_id)])[0] if running_id is not None else None


@router.get("/scans/{scan_id}")
def get_scan(scan_id: int, ctx: AppContext = Depends(get_ctx)):
    ctx.reconcile_scans()
    scan = ctx.repo.get_scan(scan_id)
    if scan is None:
        raise HTTPException(404, {"code": "not_found", "message": "Scan not found."})
    return _views(ctx, [scan])[0]
