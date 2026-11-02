import { useMutation } from "@tanstack/react-query";
import { ExternalLink, Mail } from "lucide-react";
import { api } from "../lib/api";
import type { FoundEvidence } from "../lib/evidence";
import { formatDate, VERDICTS } from "../lib/format";
import { useInvalidateData } from "../lib/hooks";
import type { Evidence, Verdict } from "../lib/types";
import { ContextBadge, MatchBadge, RelevanceBadge } from "./EvidenceBadge";
import { Badge, cx } from "./ui";

/** Local, reversible feedback. It only changes how this finding is ranked for you; nothing is trained or sent anywhere. */
export function FeedbackButtons({ evidence }: { evidence: Pick<Evidence, "message_id" | "feedback"> }) {
  const invalidate = useInvalidateData();
  const save = useMutation({
    mutationFn: (v: Verdict) => (evidence.feedback === v ? api.clearFeedback(evidence.message_id) : api.setFeedback(evidence.message_id, v)),
    onSuccess: () => invalidate(),
  });
  return (
    <div className="mt-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="Your feedback on this finding">
      {VERDICTS.map((v) => (
        <button key={v.key} type="button" disabled={save.isPending} aria-pressed={evidence.feedback === v.key} title={v.help}
          onClick={() => save.mutate(v.key)}
          className={cx("rounded-md border px-2 py-1 text-xs transition", evidence.feedback === v.key ? "border-accent bg-accent/15 font-medium text-accent" : "border-border text-muted hover:border-muted/60 hover:text-fg")}>
          {v.label}
        </button>
      ))}
      {evidence.feedback && <span className="text-xs text-muted">Click your choice again to undo it.</span>}
      {save.isError && <span role="alert" className="text-xs text-danger">Could not save your feedback.</span>}
    </div>
  );
}

/** Why an email that came through a privacy relay is filed under this service. The relay is a transport, not an account. */
function AttributionNote({ a }: { a: NonNullable<Evidence["attribution"]> }) {
  return (
    <dl data-testid="attribution" className="mt-2 grid gap-x-3 gap-y-1 rounded-md border border-border bg-surface-2 p-2 text-xs sm:grid-cols-[auto_minmax(0,1fr)]">
      <dt className="text-muted">Resolved service</dt>
      <dd className="font-medium" data-testid="attribution-service">{a.origin_domain}</dd>
      <dt className="text-muted">Technical email domain</dt>
      <dd data-testid="attribution-via">{a.via_label}{a.via_domain ? ` (${a.via_domain})` : ""} <span className="text-muted">· a forwarding service, not an account</span></dd>
      {a.display_name && (<><dt className="text-muted">Sender name</dt><dd className="break-words [overflow-wrap:anywhere]">{a.display_name}</dd></>)}
      <dt className="text-muted">Why this service</dt>
      <dd data-testid="attribution-reason">{a.reason}</dd>
    </dl>
  );
}

/**
 * One analysed email, from stored findings only (no Gmail request is made to show it). `compact` is the short preview used in
 * the Migration wizard; the full version adds your feedback buttons and the Gmail link.
 */
export function EvidenceItem({ e, showDomain, compact }: { e: FoundEvidence; showDomain: boolean; compact?: boolean }) {
  return (
    <li data-testid="evidence-item" data-domain={e.domain} className="rounded-lg border border-border bg-surface p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
        <div className="flex min-w-0 flex-wrap gap-1.5">
          <MatchBadge match={e.match} />
          <ContextBadge context={e.context} />
          <RelevanceBadge relevance={e.relevance} />
          {e.sms_security && <Badge tone="neutral">SMS security mentioned</Badge>}
          {e.stale && <Badge tone="warning">Needs re-analysis</Badge>}
        </div>
        <span className="text-xs text-muted">{formatDate(e.sent_at)} · {e.kind.replace("_", " ")}</span>
      </div>
      {/* The subject is untrusted email content: rendered as plain text only (React escapes it). */}
      <p className="mt-2 break-words font-medium [overflow-wrap:anywhere]" data-testid="evidence-subject">{e.subject || "(no subject)"}</p>
      {showDomain && <p className="mt-0.5 text-xs text-muted">Sender domain: <span className="font-medium text-fg" data-testid="evidence-domain">{e.domain}</span></p>}
      <p className={cx("mt-1 text-muted", compact && "line-clamp-2")}>{e.explanation}</p>
      {e.attribution && !compact && <AttributionNote a={e.attribution} />}
      {!compact && <FeedbackButtons evidence={e} />}
      {!compact && e.gmail_url && (
        <a href={e.gmail_url} target="_blank" rel="noopener noreferrer" className="mt-2 inline-flex items-center gap-1 text-xs text-accent hover:underline">
          <Mail className="size-3" aria-hidden /> Open message in Gmail <ExternalLink className="size-3" aria-hidden />
        </a>
      )}
    </li>
  );
}

export function EvidenceList({ evidence, showDomain, compact, limit }: { evidence: FoundEvidence[]; showDomain: boolean; compact?: boolean; limit?: number }) {
  const shown = limit ? evidence.slice(0, limit) : evidence;
  if (shown.length === 0) return <p className="text-sm text-muted">No stored emails for this service.</p>;
  return <ul className="space-y-2.5">{shown.map((e) => <EvidenceItem key={e.message_id} e={e} showDomain={showDomain} compact={compact} />)}</ul>;
}
