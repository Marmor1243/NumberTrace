import { useMutation } from "@tanstack/react-query";
import { SearchCheck } from "lucide-react";
import { useState } from "react";
import { api, ApiError } from "../lib/api";
import { STATUS_LABEL } from "../lib/format";
import { useGmailStatus, useInvalidateData } from "../lib/hooks";
import type { Account, AttributionPlan } from "../lib/types";
import { Alert, Button } from "./ui";

/**
 * For a row stored under a privacy relay's technical domain (e.g. "Appleid" = Apple Private Relay): re-reads only the stored
 * emails of this service from Gmail (read-only, no scan), shows which service each really came from, and moves them only
 * after the user confirms. Statuses, notes and priorities are never copied or overwritten.
 */
export function AttributionCheck({ account }: { account: Account }) {
  const gmail = useGmailStatus();
  const invalidate = useInvalidateData();
  const [plan, setPlan] = useState<AttributionPlan | null>(null);
  const check = useMutation({ mutationFn: () => api.checkAttribution(account.id), onSuccess: setPlan });
  const apply = useMutation({
    mutationFn: () => api.checkAttribution(account.id, true, plan?.moves),
    onSuccess: (done) => { setPlan(done); void invalidate(); },
  });
  const error = check.error ?? apply.error;
  const applied = plan?.applied ?? null;
  const label = account.intermediary_label ?? "a privacy relay";

  return (
    <div data-testid="attribution-check" className="space-y-3 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm">
      <p>
        <span className="font-medium">{account.service_name} may not be a real service.</span> “{account.domain}” is the technical address of {label}, which
        forwards mail for other services. Emails stored here might belong to a different service.
      </p>

      {!plan && (
        <>
          <p className="text-xs text-muted">
            This re-reads only the {account.email_count} stored email{account.email_count === 1 ? "" : "s"} of this service from Gmail (read-only, not a scan) and
            shows what would change. Nothing moves until you confirm.
          </p>
          <Button icon={SearchCheck} loading={check.isPending} disabled={!gmail.data?.connected || account.dismissed} onClick={() => check.mutate()}>
            Check which service these emails belong to
          </Button>
          {!gmail.data?.connected && <p className="text-xs text-muted">Connect Gmail first (Settings).</p>}
        </>
      )}

      {plan && !applied && (
        <div className="space-y-3" data-testid="attribution-plan">
          {plan.moves === 0 ? (
            <Alert tone="info" title="Nothing to correct">
              {plan.unresolved > 0
                ? `${plan.unresolved} email${plan.unresolved === 1 ? "" : "s"} came through the relay without a reliable sign of the real sender, so NumberTrace leaves ${plan.unresolved === 1 ? "it" : "them"} here instead of guessing.`
                : "No stored email could be traced to a different service."}
              {plan.unreadable > 0 && ` ${plan.unreadable} could not be read from Gmail.`}
            </Alert>
          ) : (
            <>
              <ul className="space-y-1.5" data-testid="attribution-moves">
                {plan.items.filter((i) => i.outcome === "moves").map((i) => (
                  <li key={i.message_id} className="rounded-md border border-border bg-surface p-2">
                    <span className="break-words font-medium [overflow-wrap:anywhere]">{i.subject || "(no subject)"}</span>
                    <span className="text-muted"> → </span>
                    <span className="font-medium">{i.to_name}</span> <span className="text-xs text-muted">({i.to_domain})</span>
                  </li>
                ))}
              </ul>
              {plan.targets.map((t) => (
                <p key={t.domain} className="text-xs text-muted">
                  {t.exists
                    ? `${t.service_name} is already in your list (status: ${STATUS_LABEL[t.status ?? "not_reviewed"]}). The emails are added to that existing service, so no duplicate is created.`
                    : `${t.service_name} is not in your list yet. It will be created once, with status “${STATUS_LABEL.not_reviewed}”.`}
                </p>
              ))}
              {plan.conflicts.length > 0 && (
                <ul className="list-disc space-y-1 pl-5 text-xs" data-testid="attribution-conflicts">
                  {plan.conflicts.map((c) => <li key={c}>{c}</li>)}
                </ul>
              )}
              <p className="text-xs text-muted">
                {plan.source_after.will_hide
                  ? `${account.service_name} has nothing left afterwards and none of your decisions, so it is hidden (not deleted). You can restore it under “Removed”.`
                  : `${account.service_name} stays in your list.`}{" "}
                Your Gmail message ids, feedback and the other service's status and notes are kept.
              </p>
              <div className="flex flex-wrap gap-2">
                <Button variant="primary" loading={apply.isPending} onClick={() => apply.mutate()}>
                  Move {plan.moves} email{plan.moves === 1 ? "" : "s"} to {plan.targets.map((t) => t.service_name).join(" and ")}
                </Button>
                <Button variant="ghost" disabled={apply.isPending} onClick={() => setPlan(null)}>Cancel</Button>
              </div>
            </>
          )}
          {plan.moves === 0 && <Button variant="ghost" onClick={() => setPlan(null)}>Close</Button>}
        </div>
      )}

      {applied && (
        <Alert tone="success" title="Correction applied">
          {applied.moved} email{applied.moved === 1 ? "" : "s"} moved{applied.created.length > 0 ? ` (new service: ${applied.created.join(", ")})` : ""}.
          {applied.source_hidden ? ` ${account.service_name} was hidden because nothing was left on it; you can restore it under “Removed”.` : ""}
        </Alert>
      )}
      {error && <Alert tone="danger">{error instanceof ApiError ? error.message : "NumberTrace could not be reached."}</Alert>}
    </div>
  );
}
