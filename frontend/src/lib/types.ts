export type EvidenceLevel = "exact" | "partial" | "phone_related" | "discovered" | "conflicting";
export type EmailKind = "registration" | "verification" | "security" | "account_activity" | "marketing";
export type MigrationStatus = "not_reviewed" | "needs_update" | "updated" | "not_linked" | "unable_to_verify" | "no_longer_used";
/** Number-match category (independent of context). */
export type MatchCategory = "exact" | "partial_strong" | "partial_weak" | "different" | "mentioned" | "none";
/** Why the number/phone wording appears in the email. */
export type AssociationContext = "security_2fa" | "account_recovery" | "profile_phone" | "registration" | "transaction" | "business_contact" | "marketing" | "unknown";
export type Relevance = "high" | "medium" | "low" | "none";
export type Importance = "critical" | "high" | "medium" | "low";
export type AccountEvidence = "confirmed" | "manual" | "emails" | "marketing_only" | "none";
export type Verdict = "relevant" | "not_relevant" | "incorrect" | "unsure";
export type ScanMode = "quick" | "historical" | "deep";
export type ScanPeriod = "12m" | "3y" | "all";

export interface Health {
  status: string;
  /** application release */
  version: string;
  /** database migration level, independent of the release */
  schema_version: number;
}

export interface GmailStatus {
  oauth_configured: boolean;
  config_error: { code: string; message: string } | null;
  connected: boolean;
  needs_reauth: boolean;
  email: string | null;
  connected_at: string | null;
  scope: string;
  token_protection: "windows-dpapi" | "file-permissions";
  redirect_uri: string;
}

export type VerifyResult =
  | { ok: true; email: string; messages_total: number | null }
  | { ok: false; code: string };

export interface Evidence {
  message_id: string;
  subject: string;
  sent_at: string | null;
  kind: EmailKind;
  level: EvidenceLevel;
  rule: string;
  hint: string | null;
  explanation: string;
  gmail_url: string | null;
  match: MatchCategory;
  context: AssociationContext;
  relevance: Relevance;
  /** classified by an older rule set (or before the number changed): context is not trustworthy until re-analysed */
  stale: boolean;
  feedback: Verdict | null;
  /** why this finding is still stale after a re-analysis, when known */
  stale_reason: StaleReason | null;
  stale_detail: string | null;
  /** set when the email reached you through a privacy relay (e.g. Apple Private Relay): which service it was filed under, and why */
  attribution: Attribution | null;
  /** the email also mentions SMS security codes */
  sms_security: boolean;
}

export interface Attribution {
  via: string;
  /** e.g. "Apple Private Relay": a technical sender, never an account service */
  via_label: string;
  via_domain: string | null;
  display_name: string | null;
  origin_domain: string;
  signals: ("encoded_sender" | "display_name")[];
  reason: string;
}

export interface AttributionTarget {
  domain: string;
  service_name: string;
  exists: boolean;
  incoming: number;
  id?: number;
  status?: MigrationStatus;
  has_notes?: boolean;
  dismissed?: boolean;
}

export interface AttributionPlan {
  service: { id: number; domain: string; service_name: string; status: MigrationStatus; has_notes: boolean; emails: number };
  items: { message_id: string; subject: string; sent_at: string | null; outcome: "moves" | "stays" | "unresolved" | "unreadable"; to_domain: string | null; to_name: string | null }[];
  moves: number;
  stays: number;
  unresolved: number;
  unreadable: number;
  truncated: boolean;
  targets: AttributionTarget[];
  /** plain-language notes about your own decisions that stay where they are */
  conflicts: string[];
  source_after: { remaining: number; will_hide: boolean; has_decisions: boolean };
  requires_confirmation: boolean;
  applied: { moved: number; created: string[]; source_hidden: boolean } | null;
}

export type StaleReason = "unavailable" | "read_failed" | "analysis_error" | "not_attempted" | "unexplained";

export interface Account {
  id: number;
  domain: string;
  service_name: string;
  source: "scan" | "manual";
  migration_status: MigrationStatus;
  notes: string;
  dismissed: boolean;
  level: EvidenceLevel;
  match: MatchCategory;
  context: AssociationContext;
  relevance: Relevance;
  /** ordering key only (higher = more relevant to the migration) */
  priority: number;
  importance: Importance;
  /** plain-language why, never a percentage */
  importance_reason: string;
  importance_source: "user" | "registry" | "rule";
  /** your manual priority, or null for automatic */
  importance_override: Importance | null;
  /** what the rules alone say (what "Reset to automatic" restores), also while a manual priority is set */
  automatic_importance?: Importance;
  automatic_reason?: string;
  category: string | null;
  category_label: string | null;
  /** you said "this is my account" */
  confirmed: boolean;
  account_evidence: AccountEvidence;
  /** part of the required migration queue (not dismissed, not marketing-only) */
  in_queue: boolean;
  /** 1-based place in the ordered queue of unresolved accounts, else null */
  queue_position: number | null;
  guide_id: string;
  /** id of the row that represents this vendor in the queue (same service under another sender domain), else null */
  grouped_under: number | null;
  /** the vendor's other rows (e.g. paypal.de for paypal.com); nothing is merged */
  group_members: { id: number; domain: string; migration_status: MigrationStatus; importance?: Importance; importance_source?: "user" | "registry" | "rule" }[];
  needs_reanalysis: boolean;
  /** only promotional mail was found: the sender has your address, which does not prove an account */
  marketing_only: boolean;
  stale_count: number;
  has_conflict: boolean;
  /** this row is stored under a privacy relay's technical domain (e.g. appleid.com): its emails may belong to another service */
  intermediary?: string | null;
  intermediary_label?: string | null;
  email_count: number;
  kinds: EmailKind[];
  first_seen: string | null;
  last_seen: string | null;
  explanation: string;
  settings_url: string | null;
  evidence: Evidence[];
}

export interface Summary {
  total: number;
  levels: Record<EvidenceLevel, number>;
  relevance: Record<Relevance, number>;
  needs_reanalysis: number;
  queue: MigrationQueue;
  conflicting_seen: number;
  migration: Record<MigrationStatus, number>;
  needs_review: number;
  resolved: number;
  progress_percent: number;
}

export interface MigrationQueue {
  in_scope: number;
  excluded_marketing_only: number;
  remaining: number;
  critical_remaining: number;
  high_remaining: number;
  medium_remaining: number;
  low_remaining: number;
  needs_update: number;
  updated: number;
  not_linked: number;
  no_longer_used: number;
  unable_to_verify: number;
  not_reviewed: number;
  /** looked at (any status but "not reviewed") */
  reviewed: number;
  /** finished: updated, not linked or no longer used */
  resolved: number;
  reviewed_percent: number;
  updated_percent: number;
  resolved_percent: number;
  next: { id: number; service_name: string; importance: Importance; reason: string } | null;
}

export interface Guide {
  id: string;
  name: string;
  /** true only if the steps and links were checked against the vendor's own documentation */
  verified: boolean;
  verified_on: string | null;
  official_domains: string[];
  /** hand-verified vendor settings page; null if none (never guessed) */
  settings_url: string | null;
  /** official help article on the vendor's own domain; null for unverified guides */
  help_url: string | null;
  where: string;
  steps: string[];
  security?: string[];
}

export interface GuidesResponse {
  verification_note: string;
  guides: Guide[];
}

export interface AccountsResponse {
  summary: Summary;
  removed_count: number;
  accounts: Account[];
}

export type NextAction = "setup_phone" | "connect_gmail" | "run_scan" | "continue_migration" | "all_done";

export interface DashboardSummary extends Summary {
  phone_configured: boolean;
  gmail_connected: boolean;
  last_scan: Scan | null;
  next_action: NextAction;
}

export interface PhoneInfo {
  configured: boolean;
  old_masked: string | null;
  new_masked: string | null;
  region: string;
  supported_regions: string[];
  evidence_reset?: boolean;
}

export type ScanOutcome = "running" | "completed" | "completed_with_warnings" | "cancelled" | "failed";
export type ScanWarning = "unreadable" | "limit_reached" | "capped_per_domain";

export interface Scan {
  id: number;
  status: "running" | "completed" | "failed" | "cancelled";
  outcome: ScanOutcome;
  /** a stop was requested and the worker is winding down */
  cancel_requested: boolean;
  warnings: ScanWarning[];
  comprehensive: number;
  /** unique message ids Gmail returned (confirmed) */
  discovered: number;
  /** raw sum over all searches: overlapping searches count a message once per search */
  messages_listed: number;
  /** sum of Gmail's own resultSizeEstimate: a rough guess, never a count */
  estimate_hits: number | null;
  /** Gmail's total message count for the whole mailbox (includes Spam/Trash) */
  mailbox_total: number | null;
  metadata_only: number;
  skipped_limit: number;
  pending_retry: number;
  /** account emails whose full text could not be read (their headers were) */
  full_failed: number;
  new_services: number;
  updated_services: number;
  services_total: number | null;
  queries_total: number;
  queries_done: number;
  mode: ScanMode;
  period: ScanPeriod | null;
  phase: string | null;
  started_at: string;
  finished_at: string | null;
  sample_size: number;
  messages_examined: number;
  messages_cached: number;
  /** messages whose headers could not be read after retry */
  messages_failed: number;
  full_fetched: number;
  accounts_found: number;
  matching_enabled: number;
  error_code: string | null;
  error_message: string | null;
}

export type ReanalysisStatus = "running" | "completed" | "completed_with_warnings" | "cancelled" | "failed";

/** Re-reads only the Gmail messages behind stale findings; never a mailbox scan. */
export interface ReanalysisJob {
  id: number;
  /** null = every service with stale findings */
  service_id: number | null;
  status: ReanalysisStatus;
  total: number;
  done: number;
  reanalysed: number;
  /** no longer in Gmail: the old finding was kept and is still flagged */
  unavailable: number;
  /** could not be read or analysed: the old finding was kept and is still flagged */
  failed: number;
  /** transient read failures recovered by the single retry round */
  retried: number;
  /** findings still stale when the job ended (null while running) */
  remaining_stale: number | null;
  /** reason code -> count for the findings that are still stale */
  issues: Partial<Record<StaleReason, number>>;
  error_code: string | null;
  error_message: string | null;
  started_at: string;
  finished_at: string | null;
  cancel_requested: boolean;
}

export interface AppSettings {
  scan_sample_size: number;
  scan_max_messages: number;
  message_limit: number;
  token_protection: string;
  redirect_uri: string;
  data_dir: string;
  coverage: { included: string[]; excluded: string[] };
}

export interface Diagnostics {
  /** Gmail's own count of all messages (incl. Spam/Trash). Not the number of scannable or candidate messages. */
  mailbox_total: number | null;
  mailbox_total_error: string | null;
  cache: {
    analysed_current: number;
    metadata_only: number;
    not_account_related: number;
    stale_pending_reprocessing: number;
    failed_pending_retry: number;
  };
  known_messages: number;
  estimated_minutes_comprehensive: number | null;
}
