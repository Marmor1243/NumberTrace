import type { Account, Evidence, Relevance } from "./types";

/** An email finding plus the sender domain / service row it was stored under (a vendor can have several). */
export type FoundEvidence = Evidence & { domain: string; accountId: number };

const RELEVANCE_RANK: Record<Relevance, number> = { high: 3, medium: 2, low: 1, none: 0 };

/** The rows that make up one vendor: the account itself first, then the same service under other sender domains. */
export function groupAccounts(account: Account, all: Account[]): Account[] {
  const ids = new Set([account.id, ...account.group_members.map((m) => m.id)]);
  return all
    .filter((a) => ids.has(a.id))
    .sort((a, b) => Number(b.id === account.id) - Number(a.id === account.id) || a.domain.localeCompare(b.domain));
}

/**
 * All stored findings for a vendor, from every row of the group, each tagged with its own domain. The database keeps the rows
 * separate (nothing is merged); this is only how they are shown. De-duplicated by message id, most relevant first.
 */
export function groupEvidence(account: Account, all: Account[]): FoundEvidence[] {
  const seen = new Map<string, FoundEvidence>();
  for (const row of groupAccounts(account, all)) {
    for (const e of row.evidence) if (!seen.has(e.message_id)) seen.set(e.message_id, { ...e, domain: row.domain, accountId: row.id });
  }
  const time = (iso: string | null) => (iso ? new Date(iso).getTime() || 0 : 0);
  return [...seen.values()].sort((a, b) => RELEVANCE_RANK[b.relevance] - RELEVANCE_RANK[a.relevance] || time(b.sent_at) - time(a.sent_at));
}

/** Deep link to the analysed emails of an account. Uses the stable service id, never the display name. */
export const evidenceLink = (accountId: number, fromId?: number | null) =>
  `/accounts?account=${accountId}${fromId ? `&from=${fromId}` : ""}`;

/** Parses an id from the URL; anything that is not a positive integer is ignored instead of breaking the page. */
export function parseId(value: string | null): number | null {
  if (!value || !/^\d{1,9}$/.test(value)) return null;
  const n = Number(value);
  return n > 0 ? n : null;
}
