import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ChevronDown, CircleSlash, History, Loader2, Play, RotateCcw, Square, TriangleAlert, XCircle } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Alert, Badge, Button, Card, CardHeader, cx, EmptyState, PageHeader, Skeleton } from "../components/ui";
import { api, ApiError } from "../lib/api";
import { coverageText, describeError, duration, formatDateTime, MODE_LABEL, OUTCOME_LABEL, PERIOD_LABEL, RECONNECT_CODES, scanLabel, servicesLabel, warningText } from "../lib/format";
import { useDiagnostics, useGmailStatus, useInvalidateData, usePhone, useScans, useSettings, useStartScan } from "../lib/hooks";
import type { Scan, ScanMode, ScanPeriod } from "../lib/types";

const num = (v: number | null | undefined) => (v == null ? "—" : v.toLocaleString("en-US"));

const MODES: { key: ScanMode; title: string; text: string }[] = [
  { key: "quick", title: "Quick scan", text: "A small sample of recent matching emails. Fast, good for testing." },
  { key: "historical", title: "Historical scan", text: "Emails matching German and English account keywords, from a period you choose." },
  { key: "deep", title: "Deep scan", text: "Historical scan plus sender-based discovery (no-reply senders, account senders, Gmail's Updates tab)." },
];

function OutcomeBadge({ s }: { s: Scan }) {
  const label = OUTCOME_LABEL[s.outcome];
  switch (s.outcome) {
    case "running": return <Badge tone="info" icon={Loader2}>{label}</Badge>;
    case "completed": return <Badge tone="success" icon={CheckCircle2}>{label}</Badge>;
    case "completed_with_warnings": return <Badge tone="warning" icon={AlertTriangle}>{label}</Badge>;
    case "cancelled": return <Badge tone="neutral" icon={CircleSlash}>{label}</Badge>;
    default: return <Badge tone="danger" icon={XCircle}>{label}</Badge>;
  }
}

function Counter({ label, value, hint, tone }: { label: string; value: string; hint?: string; tone?: "warn" }) {
  return (
    <div className="rounded-lg bg-surface-2 px-3 py-2" title={hint}>
      <p className="text-xs text-muted">{label}</p>
      <p className={cx("text-lg font-semibold tabular-nums", tone === "warn" && "text-warning")}>{value}</p>
    </div>
  );
}

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-border/60 py-1.5 text-sm last:border-0">
      <dt className="text-muted">{label}{note && <span className="block text-xs">{note}</span>}</dt>
      <dd className="font-medium tabular-nums">{value}</dd>
    </div>
  );
}

function CoveragePanel() {
  const { data, isLoading } = useDiagnostics();
  return (
    <Card className="mb-6">
      <CardHeader title="Mailbox coverage" description="What NumberTrace knows about your mailbox right now. Different numbers mean different things." />
      <div className="grid gap-6 p-5 md:grid-cols-2">
        {isLoading || !data ? <Skeleton className="h-28 md:col-span-2" /> : (
          <>
            <dl>
              <Stat label="Messages in the mailbox" value={num(data.mailbox_total)} note="Gmail's own total, including Spam and Trash" />
              <Stat label="Already checked by NumberTrace" value={num(data.known_messages)} note="not account-related + account emails + headers-only" />
              <Stat label="…of which account emails read in full" value={num(data.cache.analysed_current)} />
              <Stat label="…of which judged from headers only" value={num(data.cache.metadata_only)} note="a comprehensive scan opens these" />
              <Stat label="…of which not account-related" value={num(data.cache.not_account_related)} />
            </dl>
            <dl>
              <Stat label="Waiting for re-analysis" value={num(data.cache.stale_pending_reprocessing)} note="stored under older matching rules; the next scan re-checks them" />
              <Stat label="Unreadable, will be retried" value={num(data.cache.failed_pending_retry)} note="retried automatically at the start of the next scan" />
              <Stat label="Estimated time for a comprehensive scan" value={data.estimated_minutes_comprehensive ? `about ${data.estimated_minutes_comprehensive} min` : "—"} note="rough guess, based on headers still to read" />
            </dl>
            <p className="text-xs text-muted md:col-span-2">
              {data.mailbox_total_error ? `The mailbox total could not be read (${describeError(data.mailbox_total_error)}). ` : ""}
              Keyword scans only look at emails that Gmail's searches return. Only a comprehensive scan reads the headers of every message.
              Evidence in emails is historical: it never proves a service's current settings.
            </p>
          </>
        )}
      </div>
    </Card>
  );
}

function RunningScan({ scan }: { scan: Scan }) {
  const invalidate = useInvalidateData();
  const cancel = useMutation({ mutationFn: () => api.cancelScan(scan.id), onSuccess: () => invalidate() });
  const quick = scan.mode === "quick";
  const listing = scan.phase === "listing" || scan.phase === "starting";
  const handled = scan.messages_examined + scan.messages_cached + scan.messages_failed + scan.skipped_limit;
  // The unique total only becomes final once listing is finished, so the bar is honest about being provisional.
  const pct = scan.discovered > 0 ? Math.min(100, Math.round((handled / scan.discovered) * 100)) : null;
  return (
    <Card className="mb-6 border-info/40">
      <CardHeader
        title={`${scanLabel(scan.mode, scan.period)}${scan.comprehensive ? " · comprehensive" : ""} scan in progress`}
        description={scan.phase === "analysing" ? "Reading account emails locally…" : scan.phase === "finishing" ? "Finishing…" : `Searching Gmail and checking sender and subject… (search ${Math.min(scan.queries_done + 1, scan.queries_total || 1)} of ${scan.queries_total || "…"})`}
        action={<Button variant="danger" icon={Square} loading={cancel.isPending} disabled={scan.cancel_requested} onClick={() => cancel.mutate()}>{scan.cancel_requested ? "Cancelling…" : "Cancel scan"}</Button>}
      />
      <div className="space-y-4 p-5">
        <div className="h-2 overflow-hidden rounded-full bg-surface-2" role="progressbar" aria-label="Scan progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? undefined}>
          <div className={cx("h-full rounded-full bg-info transition-all", pct === null && "w-1/3 animate-pulse")} style={pct === null ? undefined : { width: `${pct}%` }} />
        </div>
        {listing && !quick && <p className="text-xs text-muted">The total grows while Gmail is still being searched, so this bar is provisional until listing finishes.</p>}
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          <Counter label="Unique emails found" value={num(scan.discovered)} hint="Confirmed message ids, each counted once" />
          <Counter label="Search hits (with overlap)" value={num(scan.messages_listed)} hint="Overlapping searches count the same email more than once" />
          <Counter label="Gmail's rough estimate" value={scan.estimate_hits == null ? "—" : `~${num(scan.estimate_hits)}`} hint="Gmail's own guess; often far off. Not a count" />
          <Counter label="Headers checked" value={num(scan.messages_examined)} />
          <Counter label="Reused from earlier scans" value={num(scan.messages_cached)} />
          <Counter label="Opened in full" value={num(scan.full_fetched)} />
          <Counter label="Services (new / updated)" value={`${num(scan.new_services)} / ${num(scan.updated_services)}`} />
          <Counter label="Could not read" value={num(scan.messages_failed + scan.full_failed)} tone={scan.messages_failed + scan.full_failed > 0 ? "warn" : undefined} />
        </div>
        <p className="text-xs text-muted">You can leave this page: the scan continues in the background. If you cancel, results so far are kept and anything not fully analysed is picked up next time.</p>
      </div>
    </Card>
  );
}

function ScanDetail({ s, onResume, resuming }: { s: Scan; onResume: () => void; resuming: boolean }) {
  const unreadable = s.messages_failed + s.full_failed;
  const resumable = s.mode !== "quick" && ["cancelled", "failed", "completed_with_warnings"].includes(s.outcome);
  return (
    <div className="grid gap-6 bg-bg/40 px-5 py-4 md:grid-cols-2">
      <div className="space-y-3 text-sm">
        <p className="text-muted">{coverageText(s)}</p>
        {s.outcome === "failed" && <Alert tone="danger">{s.error_message ?? describeError(s.error_code ?? "")}{s.error_code && RECONNECT_CODES.includes(s.error_code) && <> <Link to="/gmail" className="underline">Reconnect Gmail</Link></>}</Alert>}
        {s.warnings.map((w) => <Alert key={w} tone="warning">{warningText(w, s)}</Alert>)}
        {s.outcome === "cancelled" && <Alert tone="info">Cancelled. Results found so far were kept. Account emails not yet opened are queued and picked up by the next scan.</Alert>}
        {s.outcome === "failed" && <p className="text-xs text-muted">Results found before the failure were kept.</p>}
        {resumable && <Button icon={RotateCcw} loading={resuming} onClick={onResume}>Resume with the same settings</Button>}
      </div>
      <dl>
        <Stat label="Unique emails found" value={num(s.discovered)} note="confirmed message ids" />
        <Stat label="Search hits (with overlap)" value={num(s.messages_listed)} note="the same email can match several searches" />
        <Stat label="Gmail's rough estimate" value={s.estimate_hits == null ? "—" : `~${num(s.estimate_hits)}`} note="not a count" />
        <Stat label="Mailbox total (Gmail)" value={num(s.mailbox_total)} note="includes Spam and Trash" />
        <Stat label="New emails examined" value={num(s.messages_examined)} note="headers read" />
        <Stat label="Reused from earlier scans" value={num(s.messages_cached)} note="not downloaded again" />
        <Stat label="Analysed in full text" value={num(s.full_fetched)} />
        <Stat label="Judged from headers only" value={num(s.metadata_only)} note="per-sender limit" />
        <Stat label="Skipped by the message cap" value={num(s.skipped_limit)} note="counted, not lost" />
        <Stat label="Could not read" value={num(unreadable)} note={unreadable ? `${num(s.messages_failed)} headers, ${num(s.full_failed)} full text` : undefined} />
        <Stat label="Waiting for retry (all scans)" value={num(s.pending_retry)} />
        <Stat label="New services" value={num(s.new_services)} />
        <Stat label="Existing services updated" value={num(s.updated_services)} />
        <Stat label="Total services after this scan" value={num(s.services_total)} />
      </dl>
    </div>
  );
}

function HistoryRow({ s }: { s: Scan }) {
  const [open, setOpen] = useState(false);
  const start = useStartScan();
  const resume = () => start.mutate({ mode: s.mode, period: s.period, comprehensive: !!s.comprehensive });
  return (
    <>
      <tr className="cursor-pointer hover:bg-surface-2/50" onClick={() => setOpen((o) => !o)}>
        <td className="px-4 py-3 tabular-nums text-muted">{s.id}</td>
        <td className="px-4 py-3">{scanLabel(s.mode, s.period)}{s.comprehensive ? <p className="text-xs text-accent">comprehensive</p> : null}{!s.matching_enabled && <p className="text-xs text-muted">no number matching</p>}</td>
        <td className="px-4 py-3">
          <OutcomeBadge s={s} />
          {s.warnings.length > 0 && s.outcome !== "running" && <p className="mt-1 text-xs text-warning">{s.warnings.length} note{s.warnings.length > 1 ? "s" : ""}: expand</p>}
        </td>
        <td className="px-4 py-3">{formatDateTime(s.started_at)}<p className="text-xs text-muted tabular-nums">{duration(s.started_at, s.finished_at)}</p></td>
        <td className="px-4 py-3 tabular-nums">
          {num(s.discovered)}
          <p className="text-xs text-muted">{num(s.messages_examined)} new · {num(s.messages_cached)} reused</p>
        </td>
        <td className="px-4 py-3 tabular-nums">{s.messages_failed + s.full_failed > 0 ? <span className="text-warning">{num(s.messages_failed + s.full_failed)}</span> : "0"}</td>
        <td className="px-4 py-3 tabular-nums" title="Services found in the emails processed by THIS scan. Reused (cached) emails are not re-counted.">
          {servicesLabel(s)}
          <p className="text-xs text-muted">{num(s.services_total)} total after</p>
        </td>
        <td className="px-2 py-3"><ChevronDown className={cx("size-4 text-muted transition", open && "rotate-180")} aria-hidden /></td>
      </tr>
      {open && <tr><td colSpan={8} className="p-0"><ScanDetail s={s} onResume={resume} resuming={start.isPending} /></td></tr>}
    </>
  );
}

export default function Scans() {
  const { data: scans, isLoading, isError } = useScans();
  const gmail = useGmailStatus();
  const phone = usePhone();
  const settings = useSettings();
  const diag = useDiagnostics();
  const start = useStartScan();
  const [mode, setMode] = useState<ScanMode>("historical");
  const [period, setPeriod] = useState<ScanPeriod>("all");
  const [comprehensive, setComprehensive] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const running = scans?.find((s) => s.outcome === "running");
  const connected = gmail.data?.connected;
  const needsConfirm = comprehensive && mode !== "quick";
  const minutes = diag.data?.estimated_minutes_comprehensive;

  return (
    <>
      <PageHeader title="Scans" description="Search your Gmail history for services that may use your old number. Everything is analysed locally." />

      {phone.data && !phone.data.configured && (
        <div className="mb-5"><Alert tone="warning" title="Old phone number not set">
          You can scan, but without your old number NumberTrace cannot tell matches from unrelated numbers. <Link to="/phone" className="text-accent underline">Set it up first</Link>.
        </Alert></div>
      )}
      {!connected && gmail.data && <div className="mb-5"><Alert tone="warning" title="Gmail is not connected"><Link to="/gmail" className="text-accent underline">Connect Gmail</Link> to start scanning.</Alert></div>}
      {running && <RunningScan scan={running} />}
      {isError && <Alert tone="danger" title="Could not load scans">Is the backend running?</Alert>}

      <CoveragePanel />

      <Card className="mb-6">
        <CardHeader title="Start a scan" />
        <div className="space-y-5 p-5">
          <div role="radiogroup" aria-label="Scan mode" className="grid gap-3 md:grid-cols-3">
            {MODES.map((m) => (
              <button key={m.key} role="radio" aria-checked={mode === m.key} onClick={() => { setMode(m.key); if (m.key === "quick") { setComprehensive(false); setConfirmed(false); } }}
                className={cx("rounded-xl border p-4 text-left transition", mode === m.key ? "border-accent bg-accent/10" : "border-border hover:border-muted/60")}>
                <p className="font-medium">{m.title}</p>
                <p className="mt-1 text-sm text-muted">{m.text}</p>
              </button>
            ))}
          </div>

          {mode !== "quick" && (
            <>
              <label className="block max-w-xs text-sm">
                <span className="mb-1 block font-medium">Time period</span>
                <select value={period} onChange={(e) => setPeriod(e.target.value as ScanPeriod)} className="w-full rounded-lg border border-border bg-surface-2 px-3 py-2">
                  {(Object.keys(PERIOD_LABEL) as ScanPeriod[]).map((p) => <option key={p} value={p}>{PERIOD_LABEL[p].replace(/^./, (c) => c.toUpperCase())}</option>)}
                </select>
              </label>

              <div className={cx("rounded-xl border p-4", comprehensive ? "border-warning/50 bg-warning/5" : "border-border")}>
                <label className="flex cursor-pointer items-start gap-3 text-sm">
                  <input type="checkbox" checked={comprehensive} onChange={(e) => { setComprehensive(e.target.checked); setConfirmed(false); }} className="mt-1 size-4 accent-[var(--accent)]" />
                  <span>
                    <span className="font-medium">Comprehensive: examine the whole mailbox</span>
                    <span className="mt-1 block text-muted">Reads the headers of <em>every</em> message (not only search hits), opens <em>every</em> account email in full with no per-sender or message cap, and re-opens emails that earlier scans only judged from headers. Slower; can be cancelled and resumed.</span>
                  </span>
                </label>
                {comprehensive && (
                  <div className="mt-3 space-y-2 pl-7 text-sm">
                    <p className="text-muted">
                      Your mailbox has {num(diag.data?.mailbox_total)} messages (Gmail's count, including Spam and Trash, which are skipped). Expect {minutes ? `about ${minutes} minute${minutes > 1 ? "s" : ""}` : "a while"} at Gmail's request limits.
                      Even so, mail Gmail does not expose (or that looks unrelated to accounts) cannot be guaranteed to surface.
                    </p>
                    <label className="flex cursor-pointer items-center gap-2">
                      <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} className="size-4 accent-[var(--accent)]" />
                      <span>I understand this reads my whole mailbox locally and may take a while.</span>
                    </label>
                  </div>
                )}
              </div>
            </>
          )}

          <div className="space-y-2 text-sm text-muted">
            <p>
              {mode === "quick" ? `Examines up to ${settings.data?.scan_sample_size ?? 25} emails.` : comprehensive ? "No message cap." : `Examines up to ${(settings.data?.message_limit ?? 20000).toLocaleString("en-US")} emails (change in Settings).`}
              {" "}Emails already analysed in earlier scans are not downloaded again.
            </p>
            {mode === "deep" && !comprehensive && <p className="flex gap-2 text-warning"><TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />A deep scan still only examines emails that Gmail's searches return, and opens at most 15 per sender. Use comprehensive for full coverage.</p>}
            {mode !== "quick" && <p>Covers {settings.data?.coverage.included.join(", ") ?? "…"}. Excludes {settings.data?.coverage.excluded.join(", ") ?? "…"}.</p>}
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <Button variant="primary" icon={Play} loading={start.isPending || !!running} disabled={!connected || (needsConfirm && !confirmed)}
              onClick={() => start.mutate({ mode, period: mode === "quick" ? null : period, comprehensive: needsConfirm })}>
              {running ? "Scan running…" : `Start ${comprehensive && mode !== "quick" ? "comprehensive " : ""}${MODE_LABEL[mode].toLowerCase()} scan`}
            </Button>
            {start.isError && <span role="alert" className="text-sm text-danger">{start.error instanceof ApiError ? start.error.message : "Could not start the scan."}</span>}
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader title="Scan history" description="Click a row to see exactly what happened and what the scan could and could not cover." />
        {isLoading ? (
          <div className="space-y-3 p-5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-12" />)}</div>
        ) : !scans?.length ? (
          <EmptyState icon={History} title="No scans yet" description="Your scans will be listed here." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[860px] text-left text-sm">
              <thead className="border-b border-border text-xs uppercase tracking-wide text-muted">
                <tr>
                  {["#", "Type", "Result", "Started", "Unique emails", "Unreadable", "Services in this scan", ""].map((h) => <th key={h} scope="col" className="px-4 py-3 font-medium">{h}</th>)}
                </tr>
              </thead>
              <tbody className="divide-y divide-border">{scans.map((s) => <HistoryRow key={s.id} s={s} />)}</tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  );
}
