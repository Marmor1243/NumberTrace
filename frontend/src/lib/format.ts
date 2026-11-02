import type { AssociationContext, EvidenceLevel, MatchCategory, MigrationStatus, Relevance, Scan, ScanMode, ScanOutcome, ScanPeriod, ScanWarning, Verdict } from "./types";

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function duration(start: string, end: string | null): string {
  if (!end) return "running…";
  const s = Math.max(0, Math.round((new Date(end).getTime() - new Date(start).getTime()) / 1000));
  if (s < 60) return `${s}s`;
  return s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

/** User-facing names for the five evidence levels. */
export const LEVEL_LABEL: Record<EvidenceLevel, string> = {
  exact: "Exact old-number match",
  partial: "Partial match (masked number)",
  phone_related: "Phone-related evidence",
  discovered: "Account discovered",
  conflicting: "Different number seen",
};

export const LEVEL_SHORT: Record<EvidenceLevel, string> = {
  exact: "Exact match",
  partial: "Partial match",
  phone_related: "Phone-related",
  discovered: "Discovered",
  conflicting: "Different number",
};

export const LEVEL_HELP: Record<EvidenceLevel, string> = {
  exact: "An email showed your complete old number in an account context.",
  partial: "An email showed a masked number whose visible digits fit your old number. Other numbers could share them.",
  phone_related: "An account email mentions SMS or phone security, but nothing ties it to your old number.",
  discovered: "The service sent account emails. Nothing links your old number to it.",
  conflicting: "An email showed a different number. That is not a match and does not prove the account was updated.",
};

export const STATUS_LABEL: Record<MigrationStatus, string> = {
  not_reviewed: "Not reviewed",
  needs_update: "Needs phone number update",
  updated: "Successfully updated",
  not_linked: "Old number not linked",
  unable_to_verify: "Unable to verify",
  no_longer_used: "No longer using this account",
};

export const STATUS_ORDER: MigrationStatus[] = ["not_reviewed", "needs_update", "updated", "not_linked", "unable_to_verify", "no_longer_used"];

export const MODE_LABEL: Record<ScanMode, string> = { quick: "Quick", historical: "Historical", deep: "Deep" };
export const PERIOD_LABEL: Record<ScanPeriod, string> = { "12m": "last 12 months", "3y": "last 3 years", all: "all history" };

export function scanLabel(mode: ScanMode, period: ScanPeriod | null): string {
  return mode === "quick" || !period ? MODE_LABEL[mode] : `${MODE_LABEL[mode]} · ${PERIOD_LABEL[period]}`;
}

/** Human-readable messages for the short error codes the backend returns. */
export function describeError(code: string): string {
  const map: Record<string, string> = {
    invalid_state: "The sign-in attempt was not recognised or expired. Please try again.",
    access_denied: "Google access was not granted. Nothing was connected.",
    scope_not_granted: "The Gmail read-only permission was not granted. Tick it on Google's consent screen and try again.",
    no_refresh_token: "Google did not return a long-lived token. Remove NumberTrace under Google Account permissions and try again.",
    gmail_api_disabled: "The Gmail API is not enabled in your Google Cloud project. Enable it, wait a minute, then retry.",
    invalid_grant: "Google rejected the authorization (it may have expired). Please try again.",
    invalid_client: "Google rejected the OAuth client. Check the client file in backend/secrets.",
    reauth_required: "Gmail access expired or was revoked. Reconnect Gmail.",
    network_error: "Could not reach Google. Check your internet connection.",
    rate_limited: "Gmail is rate-limiting requests. Try again in a minute.",
    gmail_unavailable: "Gmail was temporarily unavailable. Try again later.",
    unauthorized: "Gmail rejected the stored credentials. Go to the Gmail page and reconnect.",
    insufficient_permissions: "The Gmail read-only permission is missing. Reconnect Gmail and tick it on Google's consent screen.",
    forbidden: "Gmail denied the request. Reconnect Gmail and check the OAuth consent screen and test-user settings.",
    invalid_request: "Gmail rejected a NumberTrace request. This is a NumberTrace bug, not a problem with your account.",
    internal_error: "NumberTrace hit an internal error. Check the backend console.",
    backend_unreachable: "Cannot reach the NumberTrace backend. Is it running?",
    interrupted: "The app stopped while this scan was running. Results found so far were kept.",
  };
  return map[code] ?? `Something went wrong (${code}).`;
}

/** Failures that are fixed by signing in to Google again. */
export const RECONNECT_CODES = ["reauth_required", "unauthorized", "insufficient_permissions", "forbidden", "invalid_grant"];

export const OUTCOME_LABEL: Record<ScanOutcome, string> = {
  running: "Running",
  completed: "Completed",
  completed_with_warnings: "Completed with warnings",
  cancelled: "Cancelled",
  failed: "Failed",
};

const n = (v: number) => v.toLocaleString("en-US");

/** Plain-language explanation of a scan warning. Counts are real, never estimates. */
export function warningText(w: ScanWarning, s: Scan): string {
  switch (w) {
    case "unreadable": {
      const count = s.pending_retry || s.messages_failed + s.full_failed;
      return `${n(count)} email${count === 1 ? "" : "s"} could not be read. They are on a retry list and are tried again automatically at the start of your next scan. They are not counted as analysed.`;
    }
    case "limit_reached":
      return `The message cap stopped fetching: ${n(s.skipped_limit)} emails that were found were not examined. They are counted, not lost. Raise the cap in Settings or run a comprehensive scan.`;
    case "capped_per_domain":
      return `${n(s.metadata_only)} account emails from busy senders were judged from their headers only (per-sender limit). A comprehensive scan opens them all.`;
  }
}

/** What this scan can and cannot claim about the mailbox. Never implies more coverage than was achieved. */
export function coverageText(s: Scan): string {
  if (s.outcome === "running") return "";
  if (s.mode === "quick") return "A small sample of search results. This is not a scan of the whole mailbox.";
  if (s.comprehensive) {
    return s.outcome === "completed"
      ? "Every message in scope (everything except Spam, Trash, Drafts, Chats and mail you sent) had its headers read or was reused from an earlier scan, and every account email was read in full."
      : "Comprehensive, but not finished cleanly: see the notes below. Results so far are kept, and running it again resumes where it stopped.";
  }
  const of = s.mailbox_total ? ` of the ${n(s.mailbox_total)} messages Gmail reports for the mailbox (including Spam and Trash)` : "";
  return `Search-based: ${n(s.discovered)} unique messages matched the Gmail searches${of}. Mail that the searches do not return was never examined.`;
}

/** Services found in the emails THIS scan processed (reused emails are not re-counted). */
export function servicesLabel(s: Scan): string {
  // Scans from before v0.3 recorded only a combined count, so don't show a misleading "0 new · 0 updated".
  if (s.new_services + s.updated_services === 0 && s.accounts_found > 0) return `${n(s.accounts_found)} seen (new/updated not recorded)`;
  return `${n(s.new_services)} new · ${n(s.updated_services)} updated`;
}

/** discovered = reused + checked + unreadable + skipped. If this is false, something is being dropped. */
export function reconciles(s: Scan): boolean {
  return s.discovered === s.messages_cached + s.messages_examined + s.messages_failed + s.skipped_limit;
}

export const MATCH_LABEL: Record<MatchCategory, string> = {
  exact: "Exact number match",
  partial_strong: "Strong partial match",
  partial_weak: "Weak partial match",
  different: "Different number",
  mentioned: "Phone mentioned, no match",
  none: "No phone evidence",
};
export const MATCH_HELP: Record<MatchCategory, string> = {
  exact: "The complete old number appears in an email.",
  partial_strong: "A masked number shows 4 or more ending digits that fit your old number. Other numbers could still share them.",
  partial_weak: "Only 1-3 ending digits fit your old number. Many numbers share these, so this is weak evidence.",
  different: "An email showed another number. That is not a match and does not prove the account was updated.",
  mentioned: "An email refers to phone-based security, but nothing links it to your old number.",
  none: "The service sent account emails. Nothing links your old number to it.",
};
export const CONTEXT_LABEL: Record<AssociationContext, string> = {
  security_2fa: "Security / SMS 2FA",
  account_recovery: "Account recovery",
  profile_phone: "Profile phone number",
  registration: "Registration",
  transaction: "Order / reservation contact",
  business_contact: "Business contact",
  marketing: "Marketing / newsletter",
  unknown: "Context unknown",
};
export const CONTEXT_HELP: Record<AssociationContext, string> = {
  security_2fa: "The email is about sign-in security that uses SMS or a phone.",
  account_recovery: "The phone is used to recover the account or reset a password.",
  profile_phone: "A phone number stored in the account profile or settings.",
  registration: "Given while signing up for the account.",
  transaction: "Contact details for one order, delivery, booking or reservation. Usually not stored in an account.",
  business_contact: "The company's own contact details or a signature.",
  marketing: "A promotion or newsletter. It shows the sender has your address, not that you have an account.",
  unknown: "NumberTrace could not tell why the number or phone wording appears. Treated conservatively.",
};
export const RELEVANCE_LABEL: Record<Relevance, string> = { high: "High relevance", medium: "Medium relevance", low: "Low relevance", none: "Not relevant" };
export const RELEVANCE_HELP = "How likely it is that this means: update your number here. Combines the number match with the context.";

export const VERDICTS: { key: Verdict; label: string; help: string }[] = [
  { key: "relevant", label: "Relevant to my number change", help: "Rank this finding as highly relevant" },
  { key: "not_relevant", label: "Not relevant", help: "Remove this finding from the ranking" },
  { key: "incorrect", label: "Incorrect classification", help: "NumberTrace read this email wrongly; ignore it in the ranking" },
  { key: "unsure", label: "Unsure", help: "Keep a note that you are not sure; ranking is unchanged" },
];

/** Progress for the global indicator. The total is provisional while Gmail is still being searched. */
export function scanProgress(s: Scan): { pct: number | null; text: string } {
  const handled = s.messages_examined + s.messages_cached + s.messages_failed + s.skipped_limit;
  const pct = s.discovered > 0 ? Math.min(100, Math.round((handled / s.discovered) * 100)) : null;
  const phase =
    s.cancel_requested ? "Cancelling…"
    : s.phase === "analysing" ? "Reading account emails"
    : s.phase === "finishing" ? "Finishing"
    : "Searching Gmail";
  const counts = s.discovered > 0 ? ` · ${handled.toLocaleString("en-US")} of ${s.discovered.toLocaleString("en-US")} emails${s.phase === "listing" ? " so far" : ""}` : "";
  return { pct, text: `${phase}${counts}` };
}
