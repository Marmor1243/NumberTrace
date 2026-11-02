import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronDown, ExternalLink, ListChecks, Mail, Plus, RefreshCw, RotateCcw, Search, Trash2, UserRoundSearch, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AccountControls } from "../components/AccountControls";
import { AttributionCheck } from "../components/AttributionCheck";
import { ContextBadge, EvidenceBadge, ImportanceBadge, MatchBadge, RelevanceBadge } from "../components/EvidenceBadge";
import { EvidenceList } from "../components/EvidenceList";
import { ScanButton } from "../components/ScanButton";
import { Alert, Badge, Button, Card, cx, EmptyState, PageHeader, Skeleton } from "../components/ui";
import { applyFilters, countByEvidence, countStale, DEFAULT_FILTERS, type FreshnessFilter, type EvidenceFilter, type Filters, type ImportanceFilter, type SortKey, type StatusFilter } from "../lib/accounts";
import { api, ApiError } from "../lib/api";
import { IMPORTANCE_LABEL, IMPORTANCE_ORDER } from "../lib/migration";
import { reanalysisSummary, staleReasonText } from "../lib/reanalysis";
import { groupEvidence, parseId } from "../lib/evidence";
import { describeError, formatDate, RELEVANCE_LABEL, STATUS_LABEL, STATUS_ORDER } from "../lib/format";
import { useSessionState } from "../lib/storage";
import { useAccounts, useGmailStatus, useInvalidateData, useReanalysis, useScans } from "../lib/hooks";
import type { Account, MigrationStatus, Relevance } from "../lib/types";

const EVIDENCE_TABS: { key: EvidenceFilter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "exact", label: "Exact" },
  { key: "partial", label: "Partial" },
  { key: "phone_related", label: "Phone-related" },
  { key: "discovered", label: "Discovered" },
  { key: "conflicting", label: "Different number" },
];
const SORTS: { key: SortKey; label: string }[] = [
  { key: "priority", label: "Migration priority" },
  { key: "relevant", label: "Most relevant to migration" },
  { key: "strongest", label: "Strongest evidence" },
  { key: "recent", label: "Most recent evidence" },
  { key: "alpha", label: "Alphabetical" },
];
const STATUS_TONE: Record<MigrationStatus, string> = {
  not_reviewed: "border-border",
  needs_update: "border-warning/50 text-warning",
  updated: "border-success/50 text-success",
  not_linked: "border-info/50 text-info",
  unable_to_verify: "border-border",
  no_longer_used: "border-border text-muted",
};
const selectCls = "rounded-lg border bg-surface-2 px-2.5 py-2 text-sm";

const RELEVANCE_ORDER: Relevance[] = ["high", "medium", "low", "none"];

/** Re-reads only this service's stale emails from Gmail (read-only, no scan) and re-classifies them with the current rules. */
function ReanalyzeService({ account }: { account: Account }) {
  const qc = useQueryClient();
  const gmail = useGmailStatus();
  const { data: job } = useReanalysis();
  const start = useMutation({
    mutationFn: () => api.startReanalysis(account.id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["reanalysis"] }),
  });
  const mine = job && job.service_id === account.id ? job : null;
  const busy = job?.status === "running";
  const result = mine && mine.status !== "running" ? mine : null;
  // Reasons come from the stored diagnostics of the last re-analysis, never from guessing.
  const counts = new Map<string, number>();
  for (const e of account.evidence) {
    const text = e.stale ? staleReasonText(e.stale_reason, e.stale_detail) : null;
    if (text) counts.set(text, (counts.get(text) ?? 0) + 1);
  }
  const reasons = [...counts.entries()];
  if (account.stale_count === 0 && !result) return null; // nothing to re-analyse and nothing to report
  return (
    <div className="space-y-2 rounded-lg border border-border bg-surface p-3 text-sm">
      {account.stale_count > 0 && (
        <div className="flex flex-wrap items-center gap-3">
          <Button icon={RefreshCw} loading={start.isPending || (busy && !!mine)} disabled={busy || !gmail.data?.connected || account.dismissed}
            onClick={() => start.mutate()}>
            {busy && mine ? `Re-analyzing… ${mine.done} of ${mine.total}` : "Re-analyze service"}
          </Button>
          <span className="text-muted">
            {account.stale_count} finding{account.stale_count === 1 ? " was" : "s were"} classified by older rules. This re-reads only
            {account.stale_count === 1 ? " that email" : " those emails"} from Gmail (read-only); it is not a mailbox scan.
            {busy && !mine && " Another re-analysis is running."}
            {!gmail.data?.connected && " Connect Gmail first."}
          </span>
        </div>
      )}
      {reasons.length > 0 && (
        <div className="text-xs text-muted">
          <p className="font-medium text-fg">Why some findings are still marked</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">{reasons.map(([text, n]) => <li key={text}>{n} × {text}</li>)}</ul>
        </div>
      )}
      {start.isError && <Alert tone="danger">{start.error instanceof ApiError ? start.error.message : "Could not start the re-analysis."}</Alert>}
      {result && (
        <Alert tone={result.status === "completed" ? "success" : result.status === "failed" ? "danger" : "warning"}
          title={result.status === "completed" ? "Re-analysis finished" : result.status === "failed" ? "Re-analysis failed" : result.status === "cancelled" ? "Re-analysis cancelled" : "Re-analysis finished with warnings"}>
          {result.status === "failed" ? (result.error_message ?? describeError(result.error_code ?? "")) : reanalysisSummary(result)}
          {result.status === "completed_with_warnings" && result.error_message && ` ${result.error_message}`}
        </Alert>
      )}
    </div>
  );
}

const EVIDENCE_LABEL = {
  confirmed: "Your account (confirmed)", manual: "Added by you", emails: "Account emails found", marketing_only: "Marketing only", none: "Discovered service",
} as const;

/** Secondary row: what the emails showed. Wraps freely; priority and status live in the primary row. */
function EvidenceBadges({ account }: { account: Account }) {
  return (
    <>
      <MatchBadge match={account.match} />
      <ContextBadge context={account.context} />
      <RelevanceBadge relevance={account.relevance} />
      <span title="Discovered services are only seen in your email. Confirm an account yourself to be sure it is yours."><Badge tone={account.account_evidence === "confirmed" ? "success" : "neutral"}>{EVIDENCE_LABEL[account.account_evidence]}</Badge></span>
      {account.group_members.length > 0 && (
        <span title="The same service under another sender address. They share one queue entry; nothing is merged."><Badge>{account.grouped_under ? "Counted with " : "Also "}{account.group_members.map((m) => m.domain).join(", ")}</Badge></span>
      )}
      {account.has_conflict && account.level !== "conflicting" && <EvidenceBadge level="conflicting" />}
      {account.needs_reanalysis && <span title="Classified by an older version without looking at the email's context. Run a scan to re-analyse."><Badge tone="warning">Needs re-analysis</Badge></span>}
      {account.source === "manual" && <Badge>Added manually</Badge>}
      {account.dismissed && <Badge tone="danger">Removed</Badge>}
    </>
  );
}

function AccountRow({ account, all, focused, fromId }: { account: Account; all: Account[]; focused: boolean; fromId: number | null }) {
  const invalidate = useInvalidateData();
  const [open, setOpen] = useState(focused);
  const [notes, setNotes] = useState(account.notes);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const ref = useRef<HTMLLIElement>(null);
  const panelId = `acc-${account.id}`;
  const evidence = useMemo(() => groupEvidence(account, all), [account, all]);
  const grouped = account.group_members.length > 0;

  // Arriving from a deep link: open the details and bring the row into view. The URL is never rewritten here, so there is no loop.
  useEffect(() => {
    if (!focused) return;
    setOpen(true);
    ref.current?.scrollIntoView?.({ block: "start" }); // an instant jump: a long smooth scroll is slow and disorienting
  }, [focused]);

  const patch = useMutation({ mutationFn: (p: { migration_status?: MigrationStatus; notes?: string }) => api.patchAccount(account.id, p), onSuccess: () => invalidate() });
  const remove = useMutation({ mutationFn: () => api.removeAccount(account.id), onSuccess: () => invalidate() });
  const restore = useMutation({ mutationFn: () => api.restoreAccount(account.id), onSuccess: () => invalidate() });

  return (
    <li ref={ref} id={`account-${account.id}`} data-testid="account-row" data-account-id={account.id} data-focused={focused}
      className={cx("scroll-mt-4 transition-colors", account.dismissed && "opacity-60", focused && "bg-accent/5 ring-2 ring-inset ring-accent/60")}>
      {/* Primary row: who, how important, where you stand. Wraps as a whole, so the name can never be squeezed to nothing. */}
      <div className="flex flex-wrap items-start gap-x-4 gap-y-3 px-4 pb-1 pt-3.5 sm:px-5">
        <button type="button" className="flex min-w-0 flex-[1_1_16rem] items-start gap-3 text-left" aria-expanded={open} aria-controls={panelId} onClick={() => setOpen((o) => !o)}>
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-2 text-sm font-semibold uppercase" aria-hidden>{account.service_name.slice(0, 1)}</span>
          <span className="min-w-0 flex-1">
            <span data-testid="account-name" title={account.service_name} className="line-clamp-2 block break-words font-medium [overflow-wrap:anywhere]">{account.service_name}</span>
            <span data-testid="account-domain" title={account.domain} className="block truncate text-xs text-muted">
              {account.domain} · {account.email_count} email{account.email_count === 1 ? "" : "s"}
              {account.last_seen && ` · latest ${formatDate(account.last_seen)}`}
            </span>
          </span>
        </button>
        <div className="flex w-full min-w-0 items-center gap-2 sm:w-auto sm:flex-none">
          <ImportanceBadge importance={account.importance} />
          <label className="min-w-0 flex-1 sm:flex-none">
            <span className="sr-only">Migration status for {account.service_name}</span>
            <select value={account.migration_status} disabled={patch.isPending || account.dismissed}
              onChange={(e) => patch.mutate({ migration_status: e.target.value as MigrationStatus })}
              className={cx(selectCls, "w-full sm:w-56", STATUS_TONE[account.migration_status])}>
              {STATUS_ORDER.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
            </select>
          </label>
          <button type="button" aria-label={`${open ? "Hide" : "Show"} details for ${account.service_name}`} aria-expanded={open} aria-controls={panelId}
            className="grid size-9 shrink-0 place-items-center rounded-lg text-muted hover:bg-surface-2 hover:text-fg" onClick={() => setOpen((o) => !o)}>
            <ChevronDown className={cx("size-4 transition", open && "rotate-180")} aria-hidden />
          </button>
        </div>
      </div>

      {/* Secondary row: what the emails showed. */}
      <div data-testid="account-badges" className="flex flex-wrap gap-1.5 px-4 pt-2 sm:px-5 sm:pl-[4.75rem]"><EvidenceBadges account={account} /></div>
      <p className="px-4 pb-3 pt-2 text-sm text-muted sm:px-5 sm:pl-[4.75rem]">{account.explanation}</p>

      {open && (
        <div id={panelId} className="space-y-4 border-t border-border bg-bg/40 px-4 py-4 sm:px-5">
          <div>
            <p className="text-xs font-medium uppercase tracking-wide text-muted">
              Analyzed emails{grouped ? ` for ${account.service_name} (${[account.domain, ...account.group_members.map((m) => m.domain)].join(" + ")})` : ""} · {evidence.length} stored
            </p>
            <p className="mb-2 mt-1 text-xs text-muted">
              Historical evidence from your own mailbox, read from what NumberTrace stored when it scanned. It does not confirm what the service has stored today,
              and opening this view does not contact Gmail.
              {grouped && " This vendor sends from several addresses; the rows stay separate and each email shows the domain it came from."}
            </p>
            <EvidenceList evidence={evidence} showDomain={grouped} />
          </div>

          {account.intermediary && <AttributionCheck account={account} />}
          <AccountControls account={account} />
          <ReanalyzeService account={account} />

          <label className="block text-sm">
            <span className="mb-1 block font-medium">Notes</span>
            <textarea value={notes} maxLength={2000} rows={2} onChange={(e) => setNotes(e.target.value)}
              onBlur={() => notes !== account.notes && patch.mutate({ notes })}
              placeholder="e.g. needs the app, confirm by SMS to the new number"
              className="w-full rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm placeholder:text-muted" />
          </label>

          <div className="flex flex-wrap items-center gap-2">
            {/* One contextual action: the way back belongs only to the account opened from Migration; every other account offers the wizard. */}
            {focused && fromId ? (
              <Link to={`/migration?account=${fromId}`}><Button variant="primary" icon={ArrowLeft}>Back to migration</Button></Link>
            ) : account.in_queue && (
              <Link to={`/migration?account=${account.id}`}><Button variant="primary" icon={ListChecks}>Open in migration wizard</Button></Link>
            )}
            {account.settings_url && (
              <a href={account.settings_url} target="_blank" rel="noopener noreferrer" title="Official account settings page">
                <Button icon={ExternalLink}>Open {account.service_name} account settings</Button>
              </a>
            )}
            {account.dismissed ? (
              <Button icon={RotateCcw} loading={restore.isPending} onClick={() => restore.mutate()}>Restore</Button>
            ) : !confirmRemove ? (
              <Button variant="ghost" icon={Trash2} onClick={() => setConfirmRemove(true)}>Remove from list</Button>
            ) : (
              <span className="flex flex-wrap items-center gap-2 rounded-lg border border-danger/30 bg-danger/10 px-3 py-1.5 text-sm">
                {account.source === "manual" ? "Delete this service?" : "Hide this service? Rescans won't bring it back."}
                <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>Remove</Button>
                <Button variant="ghost" onClick={() => setConfirmRemove(false)}>Cancel</Button>
              </span>
            )}
          </div>
          {(patch.isError || remove.isError) && <Alert tone="danger">Could not save the change. Is the backend running?</Alert>}
        </div>
      )}
    </li>
  );
}

function AddService({ onDone }: { onDone: () => void }) {
  const invalidate = useInvalidateData();
  const [domain, setDomain] = useState("");
  const [name, setName] = useState("");
  const add = useMutation({
    mutationFn: () => api.addAccount(domain.trim(), name.trim()),
    onSuccess: () => { void invalidate(); setDomain(""); setName(""); onDone(); },
  });
  return (
    <form className="flex flex-col gap-3 border-b border-border bg-surface-2/50 p-4 sm:flex-row sm:items-end" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
      <label className="flex-1 text-sm"><span className="mb-1 block font-medium">Website domain</span>
        <input value={domain} onChange={(e) => setDomain(e.target.value)} required placeholder="example.com" maxLength={253} className="w-full rounded-lg border border-border bg-surface px-3 py-2 text-sm" /></label>
      <label className="flex-1 text-sm"><span className="mb-1 block font-medium">Name <span className="font-normal text-muted">(optional)</span></span>
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} placeholder="Example" className="w-full rounded-lg border border-border bg-surface px-3 py-2 text-sm" /></label>
      <Button type="submit" variant="primary" icon={Plus} loading={add.isPending}>Add</Button>
      {add.isError && <p role="alert" className="text-sm text-danger sm:basis-full">{add.error instanceof ApiError ? add.error.message : "Could not add the service."}</p>}
    </form>
  );
}

export default function Accounts() {
  const [showRemoved, setShowRemoved] = useState(false);
  const { data, isLoading, isError } = useAccounts(showRemoved);
  const gmail = useGmailStatus();
  const scans = useScans();
  // Filters persist for this tab, so a trip to Migration and back (or a refresh) keeps them.
  const [filters, setFilters] = useSessionState<Filters>("nt-accounts-filters", DEFAULT_FILTERS, (raw) => ({ ...DEFAULT_FILTERS, ...(raw as Partial<Filters>) }));
  const [adding, setAdding] = useState(false);
  const [params, setParams] = useSearchParams();
  const focusId = parseId(params.get("account"));
  // `from` only means something together with `account`: a lone, stale `from` must not produce a misleading way back.
  const fromId = focusId ? parseId(params.get("from")) : null;
  const set = <K extends keyof Filters>(k: K, v: Filters[K]) => setFilters((f) => ({ ...f, [k]: v }));

  const live = useMemo(() => (data?.accounts ?? []).filter((a) => !a.dismissed), [data]);
  const removed = useMemo(() => (data?.accounts ?? []).filter((a) => a.dismissed), [data]);
  const filtered = useMemo(() => applyFilters(live, filters), [live, filters]);
  // The account opened from Migration is always shown, even if your filters would hide it; the filters still apply to the rest.
  const focused = focusId ? (data?.accounts.find((a) => a.id === focusId) ?? null) : null;
  const hiddenByFilters = !!focused && !focused.dismissed && !filtered.some((a) => a.id === focused.id);
  const rows = hiddenByFilters && focused ? [focused, ...filtered] : filtered;
  const missing = !!focusId && !!data && !focused;
  const filtersActive = JSON.stringify(filters) !== JSON.stringify(DEFAULT_FILTERS);
  const counts = useMemo(() => countByEvidence(live), [live]);
  const running = scans.data?.some((s) => s.status === "running");
  const stale = data?.summary.needs_reanalysis ?? 0;
  const staleServices = useMemo(() => countStale(data?.accounts.filter((a) => !a.dismissed) ?? []), [data]);
  const qc = useQueryClient();
  const reanalysis = useReanalysis();
  const startAll = useMutation({ mutationFn: () => api.startReanalysis(null), onSuccess: () => qc.invalidateQueries({ queryKey: ["reanalysis"] }) });
  const reanalysing = reanalysis.data?.status === "running";
  const [dismissedJob, setDismissedJob] = useState<number | null>(null);
  const bulk = reanalysis.data && reanalysis.data.service_id === null && reanalysis.data.status !== "running" ? reanalysis.data : null;
  // A deep link to a removed service: look among the removed ones before concluding it does not exist.
  useEffect(() => {
    if (focusId && data && !focused && !showRemoved && data.removed_count > 0) setShowRemoved(true);
  }, [focusId, data, focused, showRemoved]);
  const clearFocus = () => setParams({}, { replace: true });
  // Once re-analysis (or a scan) clears the last stale service, leave the stale filter instead of showing an empty list.
  useEffect(() => {
    if (data && staleServices === 0 && filters.freshness === "stale") setFilters((f) => ({ ...f, freshness: "all" }));
  }, [data, staleServices, filters.freshness]);

  return (
    <>
      <PageHeader
        title="Accounts"
        description="Services that sent account emails, and your progress updating their phone number."
        action={
          <div className="flex flex-wrap gap-2">
            <Button icon={Plus} onClick={() => setAdding((a) => !a)}>Add service</Button>
            {gmail.data?.connected && <ScanButton variant="secondary" label="Scan Gmail" />}
          </div>
        }
      />

      {(fromId || focusId) && (
        <div className="mb-5" data-testid="focus-banner">
          <Alert tone={missing ? "warning" : "info"} title={missing ? "That service could not be found" : focused ? `Showing analyzed emails for ${focused.service_name}` : undefined}>
            {missing
              ? "It may have been removed or the link is out of date. Nothing was changed."
              : hiddenByFilters ? "It is shown at the top even though your current filters would hide it." : "Its details are open below."}
            <span className="mt-2 flex flex-wrap items-center gap-2">
              {fromId && <Link to={`/migration?account=${fromId}`}><Button variant="primary" icon={ArrowLeft}>Back to migration</Button></Link>}
              {focusId && <Button variant="ghost" icon={X} onClick={clearFocus}>{missing ? "Dismiss" : "Show all accounts"}</Button>}
            </span>
          </Alert>
        </div>
      )}
      <div className="mb-5">
        <Alert tone="info" title="Evidence is historical and never proves a service's current settings">
          “Exact” and “Partial” come from what an old email showed. A masked ending can fit many numbers, and “Different number” is not a match and does not mean the account was updated. Always confirm in the service itself.
        </Alert>
      </div>
      {stale > 0 && (
        <div className="mb-5"><Alert tone="warning" title={`${stale} service${stale === 1 ? "" : "s"} classified by older rules`}>
          These findings were stored before NumberTrace looked at an email's context, so they are marked “Needs re-analysis” and capped in relevance until they are re-read. Nothing was re-classified silently, and your statuses, notes and feedback are untouched.
          <span className="mt-2 flex flex-wrap items-center gap-3">
            <Button icon={Search} onClick={() => set("freshness", "stale")}>Show these services</Button>
          </span>
          {gmail.data?.connected && (
            <span className="mt-2 flex flex-wrap items-center gap-3">
              <Button icon={RefreshCw} loading={startAll.isPending || reanalysing} disabled={reanalysing} onClick={() => startAll.mutate()}>Re-analyze all stale findings</Button>
              <span className="text-xs">Re-reads only those emails from Gmail (read-only), not the mailbox. Progress and Cancel are in the bar at the top. You can also re-analyze one service from its details.</span>
              {startAll.isError && <span role="alert" className="text-danger">{startAll.error instanceof ApiError ? startAll.error.message : "Could not start."}</span>}
            </span>
          )}
        </Alert></div>
      )}
      {bulk && bulk.id !== dismissedJob && (
        <div className="mb-5">
          <Alert tone={bulk.status === "completed" ? "success" : bulk.status === "failed" ? "danger" : "warning"}
            title={bulk.status === "completed" ? "Re-analysis of all stale findings finished" : bulk.status === "failed" ? "Re-analysis failed" : bulk.status === "cancelled" ? "Re-analysis cancelled" : "Re-analysis finished, but some findings are still marked"}>
            {bulk.status === "failed" ? (bulk.error_message ?? describeError(bulk.error_code ?? "")) : reanalysisSummary(bulk)}
            {(bulk.remaining_stale ?? 0) > 0 && " Expand a service marked “Needs re-analysis” to see exactly why, and re-analyze it again."}
            <span className="mt-2 block"><button className="underline" onClick={() => setDismissedJob(bulk.id)}>Dismiss</button></span>
          </Alert>
        </div>
      )}
      {running && <div className="mb-5"><Alert tone="info">A scan is running. New services appear here as they are found.</Alert></div>}

      {isError ? (
        <Alert tone="danger" title="Could not load accounts">Is the backend running?</Alert>
      ) : (
        <Card>
          {adding && <AddService onDone={() => setAdding(false)} />}
          <div className="space-y-3 border-b border-border p-4">
            <div role="tablist" aria-label="Filter by evidence" className="flex flex-wrap gap-1.5">
              {EVIDENCE_TABS.map((t) => (
                <button key={t.key} role="tab" aria-selected={filters.evidence === t.key} onClick={() => set("evidence", t.key)}
                  className={cx("rounded-lg px-3 py-1.5 text-sm transition", filters.evidence === t.key ? "bg-accent/15 font-medium text-accent" : "text-muted hover:bg-surface-2")}>
                  {t.label} <span className="tabular-nums opacity-70">{counts[t.key]}</span>
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label className="relative block min-w-[14rem] flex-[1_1_20rem]">
                <span className="sr-only">Search services</span>
                <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted" aria-hidden />
                <input data-testid="search" value={filters.query} onChange={(e) => set("query", e.target.value)} placeholder="Search services…" maxLength={100}
                  className="w-full rounded-lg border border-border bg-surface-2 py-2 pl-9 pr-3 text-sm placeholder:text-muted" />
              </label>
              {filtersActive && <Button variant="ghost" icon={X} onClick={() => setFilters(DEFAULT_FILTERS)}>Clear filters</Button>}
            </div>
            {/* Auto-fit grid: every control keeps a readable minimum width and the grid wraps onto more rows instead of overflowing. */}
            <div data-testid="filters" className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(12rem,1fr))]">
              <label><span className="sr-only">Priority filter</span>
                <select value={filters.importance} onChange={(e) => set("importance", e.target.value as ImportanceFilter)} className={cx(selectCls, "w-full border-border")}>
                  <option value="all">All priorities</option>
                  {IMPORTANCE_ORDER.map((i) => <option key={i} value={i}>{IMPORTANCE_LABEL[i]} priority</option>)}
                </select></label>
              <label><span className="sr-only">Relevance filter</span>
                <select value={filters.relevance} onChange={(e) => set("relevance", e.target.value as Filters["relevance"])} className={cx(selectCls, "w-full border-border")}>
                  <option value="all">All relevance</option>
                  {RELEVANCE_ORDER.map((r) => <option key={r} value={r}>{RELEVANCE_LABEL[r]}</option>)}
                </select></label>
              <label><span className="sr-only">Findings state filter</span>
                <select value={filters.freshness} onChange={(e) => set("freshness", e.target.value as FreshnessFilter)} className={cx(selectCls, "w-full border-border")}>
                  <option value="all">All findings</option>
                  <option value="stale">Needs re-analysis ({staleServices})</option>
                  <option value="current">Up to date</option>
                </select></label>
              <label><span className="sr-only">Migration status filter</span>
                <select value={filters.status} onChange={(e) => set("status", e.target.value as StatusFilter)} className={cx(selectCls, "w-full border-border")}>
                  <option value="all">All statuses</option>
                  <option value="open">Still open</option>
                  {STATUS_ORDER.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
                </select></label>
              <label><span className="sr-only">Sort by</span>
                <select value={filters.sort} onChange={(e) => set("sort", e.target.value as SortKey)} className={cx(selectCls, "w-full border-border")}>
                  {SORTS.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
                </select></label>
            </div>
          </div>

          {isLoading ? (
            <div className="space-y-3 p-5">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-16" />)}</div>
          ) : live.length === 0 ? (
            <EmptyState icon={UserRoundSearch} title="No services yet"
              description={gmail.data?.connected ? "Run a scan to discover services, or add one manually." : "Connect Gmail and run a scan, or add services manually."}
              action={gmail.data?.connected ? <ScanButton /> : <Link to="/gmail"><Button variant="primary" icon={Mail}>Connect Gmail</Button></Link>} />
          ) : rows.length === 0 ? (
            <EmptyState icon={Search} title="No matches" description="No services match the current filters." action={<Button onClick={() => setFilters(DEFAULT_FILTERS)}>Clear filters</Button>} />
          ) : (
            <ul className="divide-y divide-border">{rows.map((a) => <AccountRow key={a.id} account={a} all={data?.accounts ?? []} focused={a.id === focusId} fromId={fromId} />)}</ul>
          )}

          {(data?.removed_count ?? 0) > 0 && (
            <div className="border-t border-border px-4 py-3 text-sm">
              <button className="text-accent hover:underline" onClick={() => setShowRemoved((v) => !v)}>
                {showRemoved ? "Hide" : "Show"} removed services ({data?.removed_count})
              </button>
              {showRemoved && removed.length > 0 && <ul className="mt-3 divide-y divide-border rounded-lg border border-border">{removed.map((a) => <AccountRow key={a.id} account={a} all={data?.accounts ?? []} focused={a.id === focusId} fromId={fromId} />)}</ul>}
            </div>
          )}
        </Card>
      )}
    </>
  );
}
