import { useMutation } from "@tanstack/react-query";
import { ArrowRight, BadgeCheck, Check, CheckCircle2, ExternalLink, HelpCircle, Info, ListChecks, Lock, Mail, Minus, SkipForward, Undo2, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AccountControls } from "../components/AccountControls";
import { ContextBadge, ImportanceBadge, MatchBadge } from "../components/EvidenceBadge";
import { EvidenceList } from "../components/EvidenceList";
import { Alert, Badge, Button, Card, CardHeader, cx, EmptyState, PageHeader, Skeleton } from "../components/ui";
import { api, ApiError } from "../lib/api";
import { evidenceLink, groupEvidence } from "../lib/evidence";
import { STATUS_LABEL } from "../lib/format";
import { useAccounts, useGuides, useInvalidateData, usePhone, useSetStatus } from "../lib/hooks";
import { finished, guideFor, isUnresolved, neighbour, nextAfter, progressOf, safeHttpsUrl, splitQueue, WIZARD_STEPS } from "../lib/migration";
import { useQuickReview } from "../lib/quickReview";
import { useSessionState } from "../lib/storage";
import type { Account, Guide, MigrationStatus } from "../lib/types";
import { answerOf, canMarkUpdated, confirmationFor, saveErrorText, STEP2_OPTIONS, stepStates, type StepState } from "../lib/wizard";

const STATUS_TONE: Partial<Record<MigrationStatus, "success" | "warning" | "info" | "neutral">> = {
  needs_update: "warning", updated: "success", not_linked: "info", unable_to_verify: "neutral",
};

function QueueRow({ a, selected, onSelect, onQuick, quickDisabled }: {
  a: Account; selected: boolean; onSelect: () => void; onQuick?: () => void; quickDisabled?: boolean;
}) {
  const also = a.group_members.map((m) => m.domain);
  const row = useRef<HTMLLIElement>(null);
  const first = useRef(true);
  // Keep a keyboard-selected row visible without jumping: "nearest" does nothing when it is already on screen.
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    if (selected) row.current?.scrollIntoView?.({ block: "nearest" });
  }, [selected]);
  return (
    <li ref={row} className={cx("flex items-center transition hover:bg-surface-2/60", selected && "bg-accent/10")}>
      <button onClick={onSelect} aria-current={selected} data-testid={`queue-${a.service_name}`}
        className="flex min-w-0 flex-1 items-center gap-3 py-3 pl-4 pr-2 text-left">
        <span className="w-6 shrink-0 text-right text-xs tabular-nums text-muted">{a.queue_position ?? "✓"}</span>
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium">{a.service_name}</span>
          <span className="block truncate text-xs text-muted">{STATUS_LABEL[a.migration_status]} · {[a.domain, ...also].join(" + ")}</span>
        </span>
        <ImportanceBadge importance={a.importance} />
      </button>
      {onQuick && (
        <button type="button" onClick={onQuick} disabled={quickDisabled} data-testid={`quick-${a.service_name}`}
          aria-label={`Mark ${a.service_name} as old number not linked`} title="Old number is not linked: mark as done"
          className="mr-3 inline-flex h-8 shrink-0 items-center gap-1 rounded-lg border border-border bg-surface-2 px-2 text-xs font-medium transition hover:border-accent hover:text-accent disabled:opacity-50">
          <Check className="size-3.5" aria-hidden />Not linked
        </button>
      )}
    </li>
  );
}

const typingTarget = (t: EventTarget | null) => {
  const el = t as HTMLElement | null;
  if (!el || !el.tagName) return false;
  return ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || el.isContentEditable || !!el.closest?.("[contenteditable='true'],[role='slider'],[role='textbox'],[role='combobox']");
};

function QuickBar({ q, canUndo }: { q: ReturnType<typeof useQuickReview>; canUndo: boolean }) {
  if (!q.problem && !(q.last && canUndo) && !q.info) return null;
  const tone = q.problem ? "border-danger/40 bg-danger/10 text-danger" : "border-success/30 bg-success/10";
  return (
    <div className={cx("sticky top-2 z-30 mb-4 flex flex-wrap items-center gap-3 rounded-lg border px-4 py-2 text-sm shadow", tone)}
      role={q.problem ? "alert" : "status"} data-testid={q.problem ? "quick-error" : "quick-toast"}>
      <span className="min-w-0 flex-1">
        {q.problem ? q.problem.text : q.last && canUndo ? <><strong>{q.last.name}</strong> marked as not linked</> : q.info}
      </span>
      {q.problem && <Button variant="danger" onClick={q.problem.retry} disabled={q.busy}>Try again</Button>}
      {!q.problem && q.last && canUndo && <Button variant="secondary" icon={Undo2} onClick={() => void q.undo()} disabled={q.busy} data-testid="quick-undo">Undo</Button>}
      {(q.problem || q.info) && <button className="text-xs underline" onClick={q.dismiss}>Dismiss</button>}
    </div>
  );
}

function GuidePanel({ account, guide, verificationNote }: { account: Account; guide: Guide | undefined; verificationNote: string }) {
  if (!guide) return <Skeleton className="h-24" />;
  const settings = safeHttpsUrl(account.settings_url) ?? safeHttpsUrl(guide.settings_url);
  const help = safeHttpsUrl(guide.help_url);
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {guide.verified ? (
          <Badge tone="success" icon={BadgeCheck}>Checked against official help{guide.verified_on ? ` · ${guide.verified_on}` : ""}</Badge>
        ) : (
          <Badge tone="warning" icon={HelpCircle}>Unverified general guidance</Badge>
        )}
        <span className="text-xs text-muted">{guide.name}</span>
      </div>
      <p><span className="font-medium">Where:</span> <span className="text-muted">{guide.where}</span></p>
      <ol className="list-decimal space-y-1.5 pl-5 text-muted">{guide.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
      {guide.security && guide.security.length > 0 && (
        <div className="rounded-lg border border-warning/30 bg-warning/5 p-3">
          <p className="mb-1 flex items-center gap-1.5 font-medium"><TriangleAlert className="size-4 text-warning" aria-hidden />Before you change anything</p>
          <ul className="list-disc space-y-1 pl-5 text-muted">{guide.security.map((s, i) => <li key={i}>{s}</li>)}</ul>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        {settings && <a href={settings} target="_blank" rel="noopener noreferrer"><Button icon={ExternalLink}>Open {guide.name} account settings</Button></a>}
        {help && <a href={help} target="_blank" rel="noopener noreferrer"><Button variant="ghost" icon={ExternalLink}>Official help article</Button></a>}
      </div>
      {!guide.verified && <p className="text-xs text-muted">No verified link is available, so none is shown. Open the service yourself ({account.domain}) by typing the address or using your own bookmark.</p>}
      <p className="text-xs text-muted">{verificationNote}</p>
    </div>
  );
}

function StepMarker({ n, state }: { n: number; state: StepState }) {
  const cls = {
    current: "bg-accent text-accent-fg", done: "bg-success/20 text-success", upcoming: "bg-surface-2 text-muted", skipped: "bg-surface-2 text-muted",
  }[state];
  return (
    <span data-state={state} className={cx("mt-0.5 grid size-6 shrink-0 place-items-center rounded-full text-xs font-semibold", cls)}>
      {state === "done" ? <Check className="size-3.5" aria-label="done" /> : state === "skipped" ? <Minus className="size-3.5" aria-label="not needed" /> : n}
    </span>
  );
}

function Wizard({ account, all, queue, onSelect, works, setWorks, quick }: {
  account: Account; all: Account[]; queue: Account[]; onSelect: (id: number) => void; works: boolean; setWorks: (v: boolean) => void;
  quick: ReturnType<typeof useQuickReview>;
}) {
  const invalidate = useInvalidateData();
  const guides = useGuides();
  const guide = guideFor(account, guides.data?.guides);
  const [notes, setNotes] = useState(account.notes);
  const [preview, setPreview] = useState(false);
  useEffect(() => setNotes(account.notes), [account.notes]);
  const evidence = useMemo(() => groupEvidence(account, all), [account, all]);
  const set = useSetStatus(account);
  const saveNotes = useMutation({ mutationFn: (n: string) => api.patchAccount(account.id, { notes: n }), onSuccess: () => invalidate() });

  const status = account.migration_status;
  const answer = answerOf(status);
  const states = stepStates(status, works);
  const confirmation = confirmationFor(status);
  const quickHere = quick.pendingId === account.id;
  const saving = set.isPending || quick.busy;
  const pendingTo = set.isPending ? set.variables : quickHere ? "not_linked" : null;
  const err = set.isError ? saveErrorText(set.error instanceof ApiError ? set.error.code : undefined, set.error?.message) : null;
  const inQueue = queue.some((a) => a.id === account.id);
  const upcoming = inQueue ? (queue.length > 1 ? nextAfter(queue, account.id) : null) : queue[0] ?? null; // just finished: the best remaining account
  const goNext = () => upcoming && onSelect(upcoming.id);
  // "Old number is not linked" from a pending account is the quick path: save, then continue with the next account.
  const choose = (to: MigrationStatus) => {
    if (saving) return;
    if (to === "not_linked" && isUnresolved(account)) void quick.run(account);
    else set.mutate(to);
  };

  const errorBox = err && (
    <div role="alert" data-testid="save-error" className="flex flex-wrap items-center gap-3 rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-danger">
      <span className="min-w-0 flex-1">{err}</span>
      {set.variables && <Button variant="danger" onClick={() => choose(set.variables as MigrationStatus)}>Try again</Button>}
    </div>
  );

  return (
    <Card>
      <CardHeader
        title={account.service_name}
        description={`${[account.domain, ...account.group_members.map((m) => m.domain)].join(" + ")}${account.category_label ? ` · ${account.category_label}` : ""}`}
        action={<span data-testid="status-badge"><Badge tone={STATUS_TONE[status] ?? "neutral"}>{STATUS_LABEL[status]}</Badge></span>}
      />
      <div className="space-y-6 p-5">
        {/* The saved decision is always visible at the top, so no click can look like it did nothing. */}
        {confirmation && (
          <div data-testid="decision" role="status" className={cx("flex flex-wrap items-start gap-3 rounded-lg border px-4 py-3 text-sm",
            confirmation.tone === "success" ? "border-success/30 bg-success/10" : confirmation.tone === "warning" ? "border-warning/30 bg-warning/10" : "border-info/30 bg-info/10")}>
            <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="font-medium">{confirmation.title}</p>
              <p className="text-muted">{confirmation.text}</p>
              {confirmation.finished && upcoming && <button className="mt-1 underline" onClick={goNext}>Next: {upcoming.service_name}</button>}
            </div>
            {confirmation.undoTo && (
              <Button variant="ghost" icon={Undo2} disabled={set.isPending} onClick={() => choose(confirmation.undoTo as MigrationStatus)}>
                Undo{confirmation.undoTo === "not_reviewed" ? "" : " (back to " + STATUS_LABEL[confirmation.undoTo] + ")"}
              </Button>
            )}
          </div>
        )}

        <div className="space-y-2">
          <p className="text-xs font-medium uppercase tracking-wide text-muted">Why this account</p>
          <div className="flex flex-wrap gap-1.5">
            <ImportanceBadge importance={account.importance} />
            <MatchBadge match={account.match} />
            <ContextBadge context={account.context} />
          </div>
          <p className="text-sm">{account.importance_reason}</p>
          <p className="text-sm text-muted"><span className="font-medium text-fg">Phone evidence:</span> {account.explanation}</p>
          <div className="flex flex-wrap items-center gap-2 pt-1">
            {/* Opens the account's analysed emails on the Accounts page. The selection here is kept in this page's own URL. */}
            <Link to={evidenceLink(account.id, account.id)}><Button icon={Mail} data-testid="view-emails">View analyzed emails ({evidence.length})</Button></Link>
            {evidence.length > 0 && <Button variant="ghost" aria-expanded={preview} onClick={() => setPreview((v) => !v)}>{preview ? "Hide" : "Show"} latest findings</Button>}
          </div>
          {preview && (
            <div data-testid="evidence-preview" className="space-y-2 rounded-lg border border-border bg-bg/40 p-3">
              <p className="text-xs text-muted">Most relevant stored findings. Historical evidence from your mailbox, not a live check of the service. Nothing is fetched from Gmail to show this.</p>
              <EvidenceList evidence={evidence} showDomain={account.group_members.length > 0} compact limit={4} />
              {evidence.length > 4 && <Link to={evidenceLink(account.id, account.id)} className="inline-block text-sm text-accent underline">View all {evidence.length} analyzed emails</Link>}
            </div>
          )}
          {account.group_members.length > 0 && (
            <p className="text-sm text-muted" data-testid="group-note">
              Also the same service under {account.group_members.map((m) => m.domain).join(", ")} (another sender address). Your decision here also applies to
              those rows unless you decided on them separately. Nothing is merged or deleted.
            </p>
          )}
        </div>

        <ol className="space-y-5">
          {WIZARD_STEPS.map((title, i) => (
            <li key={title} className="flex gap-3" data-testid={`step-${i + 1}`} data-state={states[i]}>
              <StepMarker n={i + 1} state={states[i]} />
              <div className="min-w-0 flex-1 space-y-2">
                <p className={cx("font-medium", states[i] === "skipped" && "text-muted line-through decoration-muted/40")}>{title}
                  {states[i] === "skipped" && <span className="ml-2 text-xs font-normal no-underline text-muted">not needed</span>}</p>
                {i === 0 && (
                  <p className="text-sm text-muted">
                    Open the service yourself, in your own browser or app. NumberTrace never signs in for you.
                    {!safeHttpsUrl(account.settings_url) && !safeHttpsUrl(guide?.settings_url) && " There is no verified settings link for this service, so none is shown."}
                  </p>
                )}
                {i === 1 && (
                  <div className="space-y-2">
                    <div role="radiogroup" aria-label="Is your old number set on this service?" className="flex flex-wrap gap-2">
                      {STEP2_OPTIONS.map((o) => {
                        const selected = answer === o.key && status !== "updated";
                        return (
                          <Button key={o.key} role="radio" aria-checked={selected} data-selected={selected} loading={pendingTo === o.status} disabled={saving}
                            variant={selected ? "primary" : o.key === "unable" ? "ghost" : "secondary"} icon={selected ? Check : undefined}
                            onClick={() => choose(o.status)}>
                            {o.label}
                          </Button>
                        );
                      })}
                    </div>
                    {saving && <p className="text-xs text-muted" role="status">Saving…</p>}
                    {errorBox}
                    {status === "not_reviewed" && !err && <p className="text-xs text-muted">Pick the answer that matches what you see in the service. You can change it later.</p>}
                  </div>
                )}
                {i === 2 && <GuidePanel account={account} guide={guide} verificationNote={guides.data?.verification_note ?? ""} />}
                {i === 3 && (
                  <label className="flex cursor-pointer items-start gap-2 text-sm">
                    <input type="checkbox" checked={works} onChange={(e) => setWorks(e.target.checked)} disabled={status === "updated"} className="mt-0.5 size-4 accent-[var(--accent)]" />
                    <span>I replaced the number and confirmed it works (for example, the service accepted the code it sent to my new number).<span className="block text-xs text-muted">Never type codes or passwords into NumberTrace; it does not need them.</span></span>
                  </label>
                )}
                {i === 4 && (
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Button variant="primary" icon={CheckCircle2} disabled={!canMarkUpdated(works) || status === "updated" || saving} loading={pendingTo === "updated"} onClick={() => choose("updated")}>
                        {status === "updated" ? "Marked as updated" : "Mark as updated"}
                      </Button>
                      <Button variant="ghost" disabled={saving || status === "no_longer_used"} loading={pendingTo === "no_longer_used"} onClick={() => choose("no_longer_used")}>I no longer use this account</Button>
                    </div>
                    {!works && status !== "updated" && <p className="text-xs text-muted">Tick the confirmation in step 4 first. NumberTrace never marks an account as updated by itself.</p>}
                  </div>
                )}
              </div>
            </li>
          ))}
        </ol>

        <label className="block text-sm">
          <span className="mb-1 block font-medium">Notes</span>
          <textarea value={notes} maxLength={2000} rows={2} onChange={(e) => setNotes(e.target.value)} onBlur={() => notes !== account.notes && saveNotes.mutate(notes)}
            placeholder="e.g. needs the app; code goes to my old SIM until Friday" className="w-full rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm placeholder:text-muted" />
        </label>

        <AccountControls account={account} />

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
          <p className="flex items-center gap-1.5 text-xs text-muted"><Lock className="size-3.5" aria-hidden />NumberTrace never signs in to your accounts, never changes a number and never asks for passwords or codes.</p>
          {upcoming && <Button icon={SkipForward} onClick={goNext}>Skip to next account</Button>}
        </div>
      </div>
    </Card>
  );
}

export default function Migration() {
  const { data, isLoading, isError } = useAccounts();
  const phone = usePhone();
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<"todo" | "done">("todo");
  const [showLow, setShowLow] = useState(false);
  // "I confirmed the new number works" is transient and kept per account, so switching accounts never mixes them up.
  // Kept in sessionStorage (not component state) so a trip to the Accounts page and back, or a refresh, keeps the pending tick.
  const [worksById, setWorksById] = useSessionState<Record<number, boolean>>("nt-wizard-works", {});

  const accounts = useMemo(() => data?.accounts ?? [], [data]);
  const { focus, low } = useMemo(() => splitQueue(accounts), [accounts]);
  const done = useMemo(() => finished(accounts), [accounts]);
  const selectedId = Number(params.get("account")) || null;
  const selected = accounts.find((a) => a.id === selectedId) ?? (tab === "todo" ? focus[0] ?? low[0] : done[0]) ?? null;
  const select = (id: number) => setParams({ account: String(id) }, { replace: true });
  const q = data?.summary.queue;
  const wizardQueue = useMemo(() => [...focus, ...low], [focus, low]);
  const progress = progressOf(wizardQueue.length, done.length);

  const quick = useQuickReview({
    queue: wizardQueue,
    // After a successful save only: the next pending account (else the one before it), or the completion state.
    onAdvance: (next) => (next ? select(next.id) : setParams({}, { replace: true })),
    onRestore: (id) => { setTab("todo"); select(id); },
  });
  const canUndo = !!quick.last && accounts.find((a) => a.id === quick.last!.steps[0].id)?.migration_status === "not_linked";

  // A low-priority account must be visible when it becomes the selection (keyboard / auto-advance).
  useEffect(() => { if (selected && low.some((a) => a.id === selected.id)) setShowLow(true); }, [selected, low]);

  // Keyboard: N not linked, S skip (navigation only), J/K next/previous, U undo. Never while typing or inside a dialog.
  const latest = useRef({ selected, wizardQueue, done, quick, canUndo });
  latest.current = { selected, wizardQueue, done, quick, canUndo };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || typingTarget(e.target)) return;
      if (document.querySelector("[role='dialog']")) return; // popovers, the priority editor, the mobile menu
      const { selected: cur, wizardQueue: queue, done: finishedList, quick: qr, canUndo: undoable } = latest.current;
      const key = e.key.toLowerCase();
      if (!["n", "s", "j", "k", "u"].includes(key)) return;
      if ((key === "n" || key === "s" || key === "u") && e.repeat) { e.preventDefault(); return; } // holding a key never repeats a decision
      e.preventDefault();
      if (key === "n") { if (cur && isUnresolved(cur) && !qr.busy) void qr.run(cur); }
      else if (key === "u") { if (undoable && !qr.busy) void qr.undo(); }
      else if (key === "s") {
        const to = cur && queue.some((a) => a.id === cur.id) ? (queue.length > 1 ? nextAfter(queue, cur.id) : null) : queue[0] ?? null;
        if (to) select(to.id);
      } else {
        const list = cur && !queue.some((a) => a.id === cur.id) && finishedList.some((a) => a.id === cur.id) ? finishedList : queue;
        const to = neighbour(list, cur?.id ?? null, key === "j" ? 1 : -1);
        if (to) select(to.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <>
      <PageHeader title="Migration" description="Work through your accounts in priority order and replace your old phone number, one service at a time." />
      {phone.data && !phone.data.configured && <div className="mb-5"><Alert tone="warning" title="Old phone number not set">Phone evidence cannot be compared yet. <Link to="/phone" className="text-accent underline">Set it up</Link>.</Alert></div>}
      {isError && <Alert tone="danger" title="Could not load accounts">Is the backend running?</Alert>}

      {q && (
        <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4" data-testid="counters">
          {[["To do", q.remaining], ["Critical left", q.critical_remaining], ["High left", q.high_remaining], ["Updated", q.updated]].map(([label, v]) => (
            <Card key={String(label)} className="px-4 py-3"><p className="text-xs uppercase tracking-wide text-muted">{label}</p><p className="text-2xl font-semibold tabular-nums" data-testid={`counter-${String(label)}`}>{v}</p></Card>
          ))}
        </div>
      )}

      {accounts.length > 0 && (
        <Card className="mb-6 px-4 py-3" data-testid="progress">
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-sm">
            <p><span className="font-semibold tabular-nums" data-testid="progress-done">{progress.completed}</span> of <span className="tabular-nums" data-testid="progress-total">{progress.total}</span> accounts reviewed
              · <span className="font-semibold tabular-nums" data-testid="progress-pending">{progress.pending}</span> still open</p>
            <p className="hidden text-xs text-muted sm:block" data-testid="shortcuts">
              Keys: <kbd className="rounded border border-border px-1">N</kbd> not linked · <kbd className="rounded border border-border px-1">S</kbd> skip · <kbd className="rounded border border-border px-1">J</kbd>/<kbd className="rounded border border-border px-1">K</kbd> next/previous · <kbd className="rounded border border-border px-1">U</kbd> undo
            </p>
          </div>
          <div role="progressbar" aria-label="Accounts reviewed" aria-valuemin={0} aria-valuemax={progress.total} aria-valuenow={progress.completed} className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-2">
            <div className="h-full bg-success transition-all" style={{ width: `${progress.percent}%` }} />
          </div>
          <p className="mt-1.5 text-xs text-muted">
            Reviewed = updated, old number not linked, or no longer used. Skipping or opening an account does not count.
            {!showLow && low.length > 0 && ` Showing ${focus.length} open accounts; ${low.length} low priority hidden (still counted as open).`}
          </p>
        </Card>
      )}
      <QuickBar q={quick} canUndo={canUndo} />

      {isLoading ? <Skeleton className="h-64" /> : accounts.length === 0 ? (
        <Card><EmptyState icon={ListChecks} title="No accounts yet" description="Run a scan to discover services, or add one on the Accounts page." action={<Link to="/scans"><Button variant="primary">Go to scans</Button></Link>} /></Card>
      ) : (
        <div className="grid grid-cols-[minmax(0,1fr)] gap-6 lg:grid-cols-[22rem_minmax(0,1fr)]">
          <Card className="min-w-0 self-start">
            <div role="tablist" aria-label="Queue" className="flex gap-1 border-b border-border p-2">
              {([["todo", `To do (${focus.length + low.length})`], ["done", `Done (${done.length})`]] as const).map(([k, label]) => (
                <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)} className={cx("rounded-lg px-3 py-1.5 text-sm transition", tab === k ? "bg-accent/15 font-medium text-accent" : "text-muted hover:bg-surface-2")}>{label}</button>
              ))}
            </div>
            {tab === "todo" ? (
              focus.length + low.length === 0 ? (
                <EmptyState icon={CheckCircle2} title="Queue is empty" description="Every account in your queue is handled. Run another scan from time to time to catch new services." />
              ) : (
                <>
                  <ul className="divide-y divide-border">{focus.map((a) => <QueueRow key={a.id} a={a} selected={selected?.id === a.id} onSelect={() => select(a.id)} onQuick={() => void quick.run(a)} quickDisabled={quick.busy} />)}</ul>
                  {low.length > 0 && (
                    <div className="border-t border-border">
                      <button className="flex w-full items-center justify-between px-4 py-3 text-sm text-accent hover:underline" onClick={() => setShowLow((v) => !v)} aria-expanded={showLow}>
                        {showLow ? "Hide" : "Show"} low priority ({low.length})<ArrowRight className={cx("size-4 transition", showLow && "rotate-90")} aria-hidden />
                      </button>
                      {showLow && <ul className="divide-y divide-border border-t border-border">{low.map((a) => <QueueRow key={a.id} a={a} selected={selected?.id === a.id} onSelect={() => select(a.id)} onQuick={() => void quick.run(a)} quickDisabled={quick.busy} />)}</ul>}
                    </div>
                  )}
                </>
              )
            ) : done.length === 0 ? (
              <EmptyState icon={ListChecks} title="Nothing finished yet" description="Accounts you mark updated, not linked or no longer used appear here." />
            ) : (
              <ul className="divide-y divide-border">{done.map((a) => <QueueRow key={a.id} a={a} selected={selected?.id === a.id} onSelect={() => select(a.id)} />)}</ul>
            )}
            {q && q.excluded_marketing_only > 0 && (
              <p className="border-t border-border px-4 py-3 text-xs text-muted">
                {q.excluded_marketing_only} marketing-only service{q.excluded_marketing_only === 1 ? " is" : "s are"} not in your queue (they only sent promotions). Confirm one as your account on the <Link to="/accounts" className="text-accent underline">Accounts</Link> page to include it.
              </p>
            )}
          </Card>
          <div className="min-w-0">
            {selected ? (
              <Wizard key={selected.id} account={selected} all={accounts} queue={wizardQueue} onSelect={select}
                works={!!worksById[selected.id]} setWorks={(v) => setWorksById((w) => ({ ...w, [selected.id]: v }))} quick={quick} />
            ) : wizardQueue.length === 0 && done.length > 0 ? (
              <Card data-testid="all-done"><EmptyState icon={CheckCircle2} title="All accounts reviewed" description={`All ${done.length} accounts in your queue are handled. Open the Done tab to look at any of them, or undo your last decision above.`}
                action={<Button onClick={() => setTab("done")}>Show Done</Button>} /></Card>
            ) : <Card><EmptyState icon={ListChecks} title="Select an account" description="Pick an account from the queue to see how to update it." /></Card>}
          </div>
        </div>
      )}
    </>
  );
}
