import { useMutation } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Link } from "react-router-dom";
import { MODE_LABEL, scanProgress } from "../lib/format";
import { api } from "../lib/api";
import { useActiveScan, useGlobalScanRefresh, useReanalysis, useReanalysisWatcher } from "../lib/hooks";

/**
 * Global scan indicator, shown on every page. It only reads the backend's job state; the scan keeps running
 * whether or not this component (or any page) is mounted.
 */
function ReanalysisActivity() {
  useReanalysisWatcher();
  const { data: job } = useReanalysis();
  const cancel = useMutation({ mutationFn: (id: number) => api.cancelReanalysis(id) });
  if (job?.status !== "running") return null;
  const pct = job.total ? Math.round((job.done / job.total) * 100) : null;
  return (
    <div role="status" aria-live="polite" className="sticky top-0 z-30 border-b border-info/40 bg-surface/95 backdrop-blur">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2 text-sm sm:px-8">
        <span className="flex items-center gap-2 font-medium"><Loader2 className="size-4 animate-spin text-info" aria-hidden />Re-analysing stored findings</span>
        <span className="text-muted">{job.cancel_requested ? "Cancelling…" : `${job.done} of ${job.total} emails re-read from Gmail`}</span>
        <div className="h-1.5 w-32 overflow-hidden rounded-full bg-surface-2" role="progressbar" aria-label="Re-analysis progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? undefined}>
          <div className="h-full rounded-full bg-info transition-all" style={{ width: `${pct ?? 0}%` }} />
        </div>
        <button className="ml-auto text-accent hover:underline disabled:opacity-50" disabled={job.cancel_requested || cancel.isPending} onClick={() => cancel.mutate(job.id)}>Cancel</button>
      </div>
    </div>
  );
}

export function ScanActivity() {
  useGlobalScanRefresh();
  const { data: scan } = useActiveScan();
  if (!scan) return <ReanalysisActivity />;
  const { pct, text } = scanProgress(scan);
  const kind = `${MODE_LABEL[scan.mode]}${scan.comprehensive ? " comprehensive" : ""} scan`;
  return (
    <>
    <ReanalysisActivity />
    <div role="status" aria-live="polite" className="sticky top-0 z-30 border-b border-info/40 bg-surface/95 backdrop-blur">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2 text-sm sm:px-8">
        <span className="flex items-center gap-2 font-medium"><Loader2 className="size-4 animate-spin text-info" aria-hidden />{kind} running</span>
        <span className="text-muted">{text}</span>
        <div className="h-1.5 w-32 overflow-hidden rounded-full bg-surface-2" role="progressbar" aria-label="Scan progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? undefined}>
          <div className={pct === null ? "h-full w-1/3 animate-pulse rounded-full bg-info" : "h-full rounded-full bg-info transition-all"} style={pct === null ? undefined : { width: `${pct}%` }} />
        </div>
        <Link to="/scans" className="ml-auto text-accent hover:underline">View scan</Link>
      </div>
    </div>
    </>
  );
}
