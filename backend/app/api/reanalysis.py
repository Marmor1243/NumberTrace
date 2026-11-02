from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from app.context import AppContext, get_ctx
from app.services.reanalysis import Busy, Job, run_job

router = APIRouter(prefix="/api", tags=["reanalysis"])


class StartReanalysis(BaseModel):
    service_id: int | None = None  # omitted/null = every service that has stale findings


def _run(ctx: AppContext, job: Job) -> None:
    try:
        run_job(job, ctx.scan_provider(), ctx.repo, ctx.phone.load().old_number(), retry_pause=ctx.reanalysis_retry_pause)
    finally:
        if job.status == "running":  # defensive: a job never stays "running" once its worker is gone
            job.status, job.error_code = "failed", "internal_error"


@router.post("/reanalysis", status_code=202)
def start_reanalysis(background: BackgroundTasks, body: StartReanalysis | None = None, ctx: AppContext = Depends(get_ctx)):
    """Re-reads only the Gmail messages behind stale findings (no mailbox scan) and re-classifies them in place."""
    body = body or StartReanalysis()
    creds = ctx.tokens.load()
    if creds is None or creds.needs_reauth:
        raise HTTPException(409, {"code": "not_connected", "message": "Connect Gmail before re-analysing."})
    if body.service_id is not None and ctx.repo.get_service(body.service_id) is None:
        raise HTTPException(404, {"code": "not_found", "message": "Account not found."})
    ctx.reconcile_scans()
    if ctx.repo.running_scan_id() is not None:
        raise HTTPException(409, {"code": "scan_running", "message": "Wait for the running scan to finish first."})
    if not ctx.repo.stale_findings(body.service_id):
        raise HTTPException(409, {"code": "nothing_to_reanalyse", "message": "Nothing needs re-analysis."})
    try:
        job = ctx.reanalysis.start(body.service_id)
    except Busy:
        raise HTTPException(409, {"code": "reanalysis_running", "message": "A re-analysis is already running."}) from None
    background.add_task(_run, ctx, job)
    return job.view()


@router.get("/reanalysis/current")
def current_reanalysis(ctx: AppContext = Depends(get_ctx)):
    job = ctx.reanalysis.current()
    return job.view() if job else None


@router.post("/reanalysis/{job_id}/cancel")
def cancel_reanalysis(job_id: int, ctx: AppContext = Depends(get_ctx)):
    job = ctx.reanalysis.get(job_id)
    if job is None or job.status != "running":
        raise HTTPException(409, {"code": "not_running", "message": "That re-analysis is not running."})
    job.cancel.set()
    return job.view()
