import { AlertOctagon, ArrowRight, CheckCircle2, ClipboardCheck, ListChecks, Mail, ShieldAlert, Smartphone, UserCheck, UserRoundSearch, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";
import { ImportanceBadge } from "../components/EvidenceBadge";
import { Alert, Badge, Button, Card, CardHeader, cx, EmptyState, PageHeader, Skeleton } from "../components/ui";
import { duration, formatDateTime, OUTCOME_LABEL, scanLabel, STATUS_LABEL } from "../lib/format";
import { queueOf } from "../lib/migration";
import { useAccounts, useGmailStatus, useSummary } from "../lib/hooks";
import type { NextAction } from "../lib/types";

const NEXT: Record<NextAction, { title: string; text: string; to: string; cta: string; icon: LucideIcon }> = {
  setup_phone: { title: "Enter your old phone number", text: "NumberTrace needs the number you are replacing to tell real matches from unrelated numbers.", to: "/phone", cta: "Set up phone number", icon: Smartphone },
  connect_gmail: { title: "Connect Gmail", text: "Read-only access lets NumberTrace search your account emails locally on this PC.", to: "/gmail", cta: "Connect Gmail", icon: Mail },
  run_scan: { title: "Run your first scan", text: "Start with a quick scan, or scan your full history to find older registrations.", to: "/scans", cta: "Start a scan", icon: UserRoundSearch },
  continue_migration: { title: "Continue your migration", text: "Work through your accounts in priority order and replace your old number.", to: "/migration", cta: "Continue migration", icon: ListChecks },
  all_done: { title: "All required accounts handled", text: "Everything in your queue is handled. Run another scan occasionally to catch services you may have missed.", to: "/scans", cta: "Scan again", icon: CheckCircle2 },
};

function Stat({ icon: Icon, label, value, hint, loading, tone }: { icon: LucideIcon; label: string; value: string | number; hint?: string; loading?: boolean; tone?: "warn" }) {
  return (
    <Card className="p-5">
      <div className="flex items-center justify-between text-muted">
        <span className="text-xs font-medium uppercase tracking-wide">{label}</span>
        <Icon className="size-4" aria-hidden />
      </div>
      {loading ? <Skeleton className="mt-3 h-8 w-16" /> : <p className={cx("mt-2 text-3xl font-semibold tabular-nums", tone === "warn" && Number(value) > 0 && "text-warning")}>{value}</p>}
      {hint && <p className="mt-1 text-xs text-muted">{hint}</p>}
    </Card>
  );
}

function Bar({ label, percent, tone }: { label: string; percent: number; tone: string }) {
  return (
    <div>
      <div className="mb-1 flex justify-between text-xs"><span className="text-muted">{label}</span><span className="font-semibold tabular-nums">{percent}%</span></div>
      <div className="h-2 overflow-hidden rounded-full bg-surface-2" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100} aria-label={label}>
        <div className={cx("h-full rounded-full transition-all", tone)} style={{ width: `${percent}%` }} />
      </div>
    </div>
  );
}

export default function Dashboard() {
  const summary = useSummary();
  const gmail = useGmailStatus();
  const accounts = useAccounts();

  const s = summary.data;
  const q = s?.queue;
  const loading = summary.isLoading;
  const next = s ? NEXT[s.next_action] : null;
  const upcoming = queueOf(accounts.data?.accounts ?? []).slice(0, 5);
  const last = s?.last_scan;
  const nextAccount = q?.next;
  const migrating = s?.next_action === "continue_migration" && !!nextAccount;

  return (
    <>
      <PageHeader title="Dashboard" description="Replace your old phone number across your online accounts, starting with the ones that matter most." />

      {(summary.isError || gmail.isError) && (
        <div className="mb-6">
          <Alert tone="danger" title="Backend is not reachable">
            Start it with <code className="rounded bg-surface-2 px-1">python -m app</code> in the backend folder (see README).
          </Alert>
        </div>
      )}

      {/* The recommended next step is always the first thing on the page. */}
      <Card className="mb-6 border-accent/40 bg-accent/5">
        <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between">
          {!next ? <Skeleton className="h-12 w-full" /> : (
            <>
              <div className="flex gap-4">
                <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-accent/15 text-accent"><next.icon className="size-5" aria-hidden /></div>
                <div className="min-w-0">
                  <p className="text-xs font-medium uppercase tracking-wide text-accent">Next step</p>
                  <h2 className="text-lg font-semibold">{migrating ? `Review ${nextAccount?.service_name}` : next.title}</h2>
                  <p className="mt-0.5 max-w-xl text-sm text-muted">{migrating ? nextAccount?.reason : next.text}</p>
                  {migrating && nextAccount && <div className="mt-2"><ImportanceBadge importance={nextAccount.importance} /></div>}
                </div>
              </div>
              <Link to={migrating && nextAccount ? `/migration?account=${nextAccount.id}` : next.to} className="shrink-0">
                <Button variant="primary" icon={ArrowRight} className="w-full sm:w-auto">{next.cta}</Button>
              </Link>
            </>
          )}
        </div>
      </Card>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Stat icon={ListChecks} label="Requiring review" loading={loading} value={q?.remaining ?? 0} hint="Accounts still in your queue" />
        <Stat icon={AlertOctagon} label="Critical left" loading={loading} value={q?.critical_remaining ?? 0} hint="Email, banking, payments, identity" tone="warn" />
        <Stat icon={ShieldAlert} label="High priority left" loading={loading} value={q?.high_remaining ?? 0} hint="Messaging, social, shopping, work" tone="warn" />
        <Stat icon={ClipboardCheck} label="Need a number change" loading={loading} value={q?.needs_update ?? 0} hint="You marked: old number is set" tone="warn" />
        <Stat icon={CheckCircle2} label="Updated" loading={loading} value={q?.updated ?? 0} hint="You changed the number" />
        <Stat icon={UserCheck} label="Not linked" loading={loading} value={q?.not_linked ?? 0} hint="Confirmed: old number not used" />
        <Card className="p-5 sm:col-span-2">
          <p className="mb-3 text-xs font-medium uppercase tracking-wide text-muted">Migration progress</p>
          {loading || !q ? <Skeleton className="h-14" /> : (
            <div className="space-y-3">
              <Bar label={`Reviewed (${q.reviewed} of ${q.in_scope})`} percent={q.reviewed_percent} tone="bg-info" />
              <Bar label={`Updated (${q.updated} of ${q.in_scope})`} percent={q.updated_percent} tone="bg-success" />
              <p className="text-xs text-muted">
                Reviewed means you looked at an account. Updated means you changed the number. Finished (updated, not linked or no longer used): {q.resolved} of {q.in_scope}.
                {q.excluded_marketing_only > 0 && ` ${q.excluded_marketing_only} marketing-only service${q.excluded_marketing_only === 1 ? " is" : "s are"} not counted.`}
              </p>
            </div>
          )}
        </Card>
      </div>

      <div className="mt-6 grid grid-cols-[minmax(0,1fr)] gap-6 lg:grid-cols-3">
        <Card className="min-w-0 lg:col-span-2">
          <CardHeader
            title="Next in your queue"
            description="Ordered by how much the account matters, then by what you already know"
            action={<Link to="/migration" className="inline-flex items-center gap-1 text-sm text-accent hover:underline">Open Migration <ArrowRight className="size-3.5" aria-hidden /></Link>}
          />
          {accounts.isLoading ? (
            <div className="space-y-3 p-5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-10" />)}</div>
          ) : upcoming.length > 0 ? (
            <ul className="divide-y divide-border">
              {upcoming.map((a) => (
                <li key={a.id}>
                  <Link to={`/migration?account=${a.id}`} className="flex items-center justify-between gap-3 px-5 py-3 hover:bg-surface-2/60">
                    <div className="min-w-0">
                      <p className="truncate font-medium">{a.service_name}</p>
                      <p className="truncate text-xs text-muted">{a.domain} · {STATUS_LABEL[a.migration_status]}</p>
                    </div>
                    <ImportanceBadge importance={a.importance} />
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState icon={UserRoundSearch} title={s && s.total > 0 ? "Nothing left in your queue" : "No scan results yet"}
              description={s && s.total > 0 ? "All required accounts are handled. Marketing-only services are not part of the queue." : "Set your old number, connect Gmail and run a scan to find your accounts."} />
          )}
        </Card>

        <div className="space-y-6">
          <Card>
            <CardHeader title="Latest scan" action={last && <Link to="/scans" className="text-sm text-accent hover:underline">History</Link>} />
            <div className="space-y-2 p-5 text-sm">
              {loading ? <Skeleton className="h-12" /> : last ? (
                <>
                  <Badge tone={last.outcome === "completed" ? "success" : last.outcome === "running" ? "info" : last.outcome === "completed_with_warnings" ? "warning" : last.outcome === "cancelled" ? "neutral" : "danger"}>{OUTCOME_LABEL[last.outcome]}</Badge>
                  <p className="font-medium">{scanLabel(last.mode, last.period)}</p>
                  <p className="text-muted">{formatDateTime(last.started_at)} · {duration(last.started_at, last.finished_at)}</p>
                  <p>{last.discovered.toLocaleString("en-US")} unique emails ({last.messages_examined.toLocaleString("en-US")} new, {last.messages_cached.toLocaleString("en-US")} reused)</p>
                  <p className="text-muted">{last.new_services} new services · {last.services_total ?? "—"} total</p>
                  {!last.matching_enabled && <p className="text-warning">Run without an old number: no number matching.</p>}
                </>
              ) : <p className="text-muted">No scans yet.</p>}
            </div>
          </Card>
          <Alert tone="info" title="How to read results">
            Priority is about the account, not about phone evidence. Evidence comes from old emails and never proves a service's current settings. Only you can mark an account as updated.
          </Alert>
        </div>
      </div>
    </>
  );
}
