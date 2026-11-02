import type { Account, EvidenceLevel, Importance, MigrationStatus, Relevance } from "./types";
import { IMPORTANCE_RANK } from "./migration";

export const LEVEL_RANK: Record<EvidenceLevel, number> = { discovered: 0, conflicting: 1, phone_related: 2, partial: 3, exact: 4 };
export const UNRESOLVED: MigrationStatus[] = ["not_reviewed", "needs_update", "unable_to_verify"];

export type EvidenceFilter = "all" | EvidenceLevel;
export type StatusFilter = "all" | "open" | MigrationStatus;
export type RelevanceFilter = "all" | Relevance;
export type FreshnessFilter = "all" | "stale" | "current";
export type ImportanceFilter = "all" | Importance;
export type SortKey = "priority" | "strongest" | "recent" | "alpha" | "relevant";

export interface Filters {
  evidence: EvidenceFilter;
  relevance: RelevanceFilter;
  importance: ImportanceFilter;
  freshness: FreshnessFilter;
  status: StatusFilter;
  query: string;
  sort: SortKey;
}

export const DEFAULT_FILTERS: Filters = { evidence: "all", relevance: "all", importance: "all", freshness: "all", status: "all", query: "", sort: "priority" };

/** "Conflicting" also matches accounts where a different number was seen next to stronger evidence. */
export function matchesEvidence(a: Account, f: EvidenceFilter): boolean {
  if (f === "all") return true;
  return f === "conflicting" ? a.level === "conflicting" || a.has_conflict : a.level === f;
}

/** "Needs re-analysis" = the headline finding or any other finding was classified by older rules. */
export const isStale = (a: Account): boolean => a.needs_reanalysis || a.stale_count > 0;

export function matchesFreshness(a: Account, f: FreshnessFilter): boolean {
  return f === "all" || (f === "stale") === isStale(a);
}

export const countStale = (accounts: Account[]): number => accounts.filter(isStale).length;

export function matchesStatus(a: Account, f: StatusFilter): boolean {
  if (f === "all") return true;
  return f === "open" ? UNRESOLVED.includes(a.migration_status) : a.migration_status === f;
}

const time = (iso: string | null) => (iso ? new Date(iso).getTime() || 0 : 0);

const comparators: Record<SortKey, (a: Account, b: Account) => number> = {
  // Migration priority: the backend's queue order for open work (importance, known work, phone evidence), then the rest.
  priority: (a, b) =>
    Number(b.queue_position !== null) - Number(a.queue_position !== null) ||
    (a.queue_position ?? 0) - (b.queue_position ?? 0) ||
    Number(UNRESOLVED.includes(b.migration_status)) - Number(UNRESOLVED.includes(a.migration_status)) ||
    IMPORTANCE_RANK[a.importance] - IMPORTANCE_RANK[b.importance] ||
    (b.priority ?? 0) - (a.priority ?? 0) ||
    a.service_name.localeCompare(b.service_name, undefined, { sensitivity: "base" }),
  strongest: (a, b) => (b.priority ?? 0) - (a.priority ?? 0) || LEVEL_RANK[b.level] - LEVEL_RANK[a.level] || time(b.last_seen) - time(a.last_seen),
  recent: (a, b) => time(b.last_seen) - time(a.last_seen),
  alpha: (a, b) => a.service_name.localeCompare(b.service_name, undefined, { sensitivity: "base" }),
  // Work that still needs doing first; within it by migration relevance (match x context), not by phone words alone.
  relevant: (a, b) =>
    Number(UNRESOLVED.includes(b.migration_status)) - Number(UNRESOLVED.includes(a.migration_status)) ||
    (b.priority ?? 0) - (a.priority ?? 0) ||
    LEVEL_RANK[b.level] - LEVEL_RANK[a.level] ||
    time(b.last_seen) - time(a.last_seen),
};

export function applyFilters(accounts: Account[], f: Filters): Account[] {
  const q = f.query.trim().toLowerCase();
  return accounts
    .filter((a) => matchesEvidence(a, f.evidence) && matchesStatus(a, f.status) && matchesFreshness(a, f.freshness) && (f.relevance === "all" || a.relevance === f.relevance) && (f.importance === "all" || a.importance === f.importance))
    .filter((a) => !q || a.service_name.toLowerCase().includes(q) || a.domain.includes(q))
    .sort(comparators[f.sort]);
}

export function countByEvidence(accounts: Account[]): Record<EvidenceFilter, number> {
  const counts: Record<EvidenceFilter, number> = { all: accounts.length, exact: 0, partial: 0, phone_related: 0, discovered: 0, conflicting: 0 };
  for (const a of accounts) {
    counts[a.level] += 1;
    if (a.has_conflict && a.level !== "conflicting") counts.conflicting += 1;
  }
  return counts;
}
