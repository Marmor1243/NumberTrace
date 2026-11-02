import type { Account, Guide, Importance, MigrationStatus } from "./types";

export const IMPORTANCE_ORDER: Importance[] = ["critical", "high", "medium", "low"];
export const IMPORTANCE_LABEL: Record<Importance, string> = { critical: "Critical", high: "High", medium: "Medium", low: "Low" };
export const IMPORTANCE_HELP =
  "How much it matters that your number is right on this account. Separate from the phone evidence found in emails.";
export const SOURCE_LABEL = { user: "set by you", registry: "known service category", rule: "rule-based" } as const;
export const IMPORTANCE_RANK: Record<Importance, number> = { critical: 0, high: 1, medium: 2, low: 3 };

export const UNRESOLVED: MigrationStatus[] = ["not_reviewed", "needs_update", "unable_to_verify"];
export const isUnresolved = (a: Pick<Account, "migration_status">) => UNRESOLVED.includes(a.migration_status);

/** The required queue in the backend's order (importance, then known work, then phone evidence). */
export function queueOf(accounts: Account[]): Account[] {
  return accounts
    .filter((a) => a.in_queue && a.queue_position !== null && !a.dismissed)
    .sort((a, b) => (a.queue_position ?? 0) - (b.queue_position ?? 0));
}

/** Queue split used by the wizard: what needs attention now vs optional low-priority items. */
export function splitQueue(accounts: Account[]): { focus: Account[]; low: Account[] } {
  const q = queueOf(accounts);
  return { focus: q.filter((a) => a.importance !== "low"), low: q.filter((a) => a.importance === "low") };
}

/** Accounts you already dealt with (updated / not linked / no longer used), most recent decision order not stored. */
export const finished = (accounts: Account[]): Account[] =>
  accounts.filter((a) => !a.dismissed && a.in_queue && !isUnresolved(a)).sort((a, b) => a.service_name.localeCompare(b.service_name));

/** After finishing one account, which one comes next in the queue (wraps to the start)? */
export function nextAfter(queue: Account[], currentId: number | null): Account | null {
  if (!queue.length) return null;
  const i = queue.findIndex((a) => a.id === currentId);
  return queue[i >= 0 && i + 1 < queue.length ? i + 1 : 0] ?? null;
}

/** After completing `id`: the next pending account in list order, else the preceding one, else null (nothing pending). */
export function successorAfter(list: Account[], id: number): Account | null {
  const i = list.findIndex((a) => a.id === id);
  if (i < 0) return list[0] ?? null;
  return list[i + 1] ?? (i > 0 ? list[i - 1] : null);
}

/** Linear J/K navigation without wrapping. Returns the neighbour of `id`, or the first entry if `id` is not in the list. */
export function neighbour(list: Account[], id: number | null, step: 1 | -1): Account | null {
  const i = list.findIndex((a) => a.id === id);
  if (i < 0) return list[0] ?? null;
  return list[i + step] ?? null;
}

/** Overall progress: pending + completed. Vendor siblings are not queue rows, so a grouped vendor counts once. */
export function progressOf(pending: number, completed: number) {
  const total = pending + completed;
  return { total, pending, completed, percent: total === 0 ? 0 : Math.round((completed / total) * 100) };
}

/** Only absolute https links without embedded credentials are ever turned into clickable links. */
export function safeHttpsUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "https:" && !u.username && !u.password ? u.toString() : null;
  } catch {
    return null;
  }
}

export function guideFor(account: Pick<Account, "guide_id">, guides: Guide[] | undefined): Guide | undefined {
  return guides?.find((g) => g.id === account.guide_id) ?? guides?.find((g) => g.id === "generic");
}

/** The wizard's five steps, and which one a status suggests you are on (a hint only: nothing is ever advanced for you). */
export const WIZARD_STEPS = [
  "Open the service",
  "Check whether your old number is set",
  "Replace it with your new number",
  "Confirm the new number works",
  "Mark the account as updated",
] as const;

export function suggestedStep(status: MigrationStatus): number {
  switch (status) {
    case "needs_update": return 2;
    case "updated": return 4;
    case "not_reviewed": return 0;
    default: return 1;
  }
}

/** "Updated" is only offered once you confirm the new number works. NumberTrace never marks anything for you. */
export const canMarkUpdated = (confirmedNewNumberWorks: boolean) => confirmedNewNumberWorks;
