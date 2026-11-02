import { QueryObserver, type QueryClient } from "@tanstack/react-query";
import { api } from "./api";
import type { ReanalysisJob, StaleReason } from "./types";

export const reanalysisInterval = (job: ReanalysisJob | null | undefined) => (job?.status === "running" ? 1000 : false);

export const reanalysisQuery = {
  queryKey: ["reanalysis", "current"] as const,
  queryFn: api.reanalysisCurrent,
  retry: false,
  refetchInterval: (q: { state: { data: ReanalysisJob | null | undefined } }) => reanalysisInterval(q.state.data),
};

/**
 * Watches the re-analysis job for the whole app. The moment a running job ends, accounts, summary and diagnostics
 * are refetched, so badges and explanations update without a browser refresh. Returns an unsubscribe function.
 */
export function watchReanalysis(client: QueryClient): () => void {
  // The id of the last job whose end has been handled. Keying on job ids (not on having *seen* the running state) means a
  // short job that starts and finishes between two polls still refreshes the page: the first time a finished job with a
  // new id shows up, accounts are refetched. The job already finished when the app loaded is recorded without refetching.
  let handled: number | null = null;
  let primed = false;
  const observer = new QueryObserver(client, reanalysisQuery as never);
  const sync = (job: ReanalysisJob | null | undefined) => {
    if (!job) return;
    if (job.status === "running") {
      primed = true;
      return;
    }
    if (!primed) {
      primed = true;
      handled = job.id;
      return;
    }
    if (handled !== job.id) {
      handled = job.id;
      void client.invalidateQueries({ queryKey: ["accounts"] });
      void client.invalidateQueries({ queryKey: ["summary"] });
      void client.invalidateQueries({ queryKey: ["diagnostics"] });
    }
  };
  sync(observer.getCurrentResult().data as ReanalysisJob | null | undefined);
  return observer.subscribe((r) => sync(r.data as ReanalysisJob | null | undefined));
}

export const STALE_REASON_TEXT: Record<StaleReason, string> = {
  unavailable: "The email is no longer in Gmail, so it cannot be re-read. The old finding was kept.",
  read_failed: "Gmail could not be read for this email (a temporary problem is most likely). Try again.",
  analysis_error: "The email was read but could not be analysed. The old finding was kept.",
  not_attempted: "The re-analysis was cancelled or stopped before it reached this email.",
  unexplained: "Still marked although nothing went wrong. This should not happen; please report it.",
};

/** Short, safe reason (a code or a class name, never email content). */
export function staleReasonText(reason: StaleReason | null | undefined, detail?: string | null): string | null {
  if (!reason) return null;
  const base = STALE_REASON_TEXT[reason];
  return detail && reason !== "not_attempted" ? `${base} (${detail})` : base;
}

/** Plain-language result. Always historical: never a check of the third-party account's current settings. */
export function reanalysisSummary(j: ReanalysisJob): string {
  const n = (v: number, one: string, many: string) => `${v.toLocaleString("en-US")} ${v === 1 ? one : many}`;
  const parts = [`${n(j.reanalysed, "finding was", "findings were")} re-read with the current rules`];
  if (j.unavailable) parts.push(`${n(j.unavailable, "email is", "emails are")} no longer in Gmail (the old finding was kept and is still marked)`);
  if (j.failed) parts.push(`${n(j.failed, "email", "emails")} could not be read or analysed (kept and still marked; try again)`);
  if (j.issues?.not_attempted) parts.push(`${n(j.issues.not_attempted, "email was", "emails were")} not reached`);
  if (j.issues?.unexplained) parts.push(`${n(j.issues.unexplained, "finding is", "findings are")} still marked for an unknown reason`);
  if (j.retried) parts.push(`${n(j.retried, "email was", "emails were")} recovered by one automatic retry`);
  return `${parts.join("; ")}. This is evidence from old emails, not a check of the account's current settings.`;
}
