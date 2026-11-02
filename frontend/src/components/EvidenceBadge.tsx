import { ArrowLeftRight, CircleHelp, Phone, ShieldAlert, ShieldCheck } from "lucide-react";
import { CONTEXT_HELP, CONTEXT_LABEL, LEVEL_HELP, LEVEL_SHORT, MATCH_HELP, MATCH_LABEL, RELEVANCE_HELP, RELEVANCE_LABEL } from "../lib/format";
import { IMPORTANCE_HELP, IMPORTANCE_LABEL } from "../lib/migration";
import type { AssociationContext, EvidenceLevel, Importance, MatchCategory, Relevance } from "../lib/types";
import { Badge } from "./ui";

const config = {
  exact: { tone: "success", icon: ShieldCheck },
  partial: { tone: "warning", icon: ShieldAlert },
  phone_related: { tone: "info", icon: Phone },
  conflicting: { tone: "neutral", icon: ArrowLeftRight },
  discovered: { tone: "neutral", icon: CircleHelp },
} as const;

/** Colour is never the only signal: each level also has its own icon and label. */
export function EvidenceBadge({ level }: { level: EvidenceLevel }) {
  const { tone, icon } = config[level];
  return (
    <span title={LEVEL_HELP[level]}>
      <Badge tone={tone} icon={icon}>
        {LEVEL_SHORT[level]}
      </Badge>
    </span>
  );
}

const MATCH_STYLE: Record<MatchCategory, { tone: "success" | "warning" | "info" | "neutral"; icon: typeof Phone }> = {
  exact: { tone: "success", icon: ShieldCheck },
  partial_strong: { tone: "warning", icon: ShieldAlert },
  partial_weak: { tone: "neutral", icon: ShieldAlert },
  different: { tone: "neutral", icon: ArrowLeftRight },
  mentioned: { tone: "info", icon: Phone },
  none: { tone: "neutral", icon: CircleHelp },
};

/** Number-match category (classification A). */
export function MatchBadge({ match }: { match: MatchCategory }) {
  const { tone, icon } = MATCH_STYLE[match];
  return <span title={MATCH_HELP[match]}><Badge tone={tone} icon={icon}>{MATCH_LABEL[match]}</Badge></span>;
}

/** Association context (classification B): why the number or phone wording appears in the email. */
export function ContextBadge({ context }: { context: AssociationContext }) {
  return <span title={CONTEXT_HELP[context]}><Badge tone="neutral">{CONTEXT_LABEL[context]}</Badge></span>;
}

export function RelevanceBadge({ relevance }: { relevance: Relevance }) {
  const tone = relevance === "high" ? "success" : relevance === "medium" ? "warning" : "neutral";
  return <span title={RELEVANCE_HELP}><Badge tone={tone}>{RELEVANCE_LABEL[relevance]}</Badge></span>;
}

const IMPORTANCE_TONE = { critical: "danger", high: "warning", medium: "info", low: "neutral" } as const;

/** Migration priority (importance). Separate from the phone-evidence badges: a bank is Critical without any phone evidence. */
export function ImportanceBadge({ importance }: { importance: Importance }) {
  return <span title={IMPORTANCE_HELP}><Badge tone={IMPORTANCE_TONE[importance]}>{IMPORTANCE_LABEL[importance]} priority</Badge></span>;
}
