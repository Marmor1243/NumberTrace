import { describe, expect, it } from "vitest";
import { applyFilters, countStale, DEFAULT_FILTERS, isStale } from "./accounts";
import type { Account } from "./types";

const acc = (over: Partial<Account>): Account => ({
  id: 1, domain: "a.com", service_name: "A", source: "scan", migration_status: "not_reviewed", notes: "", dismissed: false,
  level: "discovered", match: "none", context: "unknown", relevance: "none", priority: 0, needs_reanalysis: false, marketing_only: false, importance: "medium", importance_reason: "", importance_source: "rule", importance_override: null, category: null, category_label: null, confirmed: false, account_evidence: "emails", in_queue: true, queue_position: null, guide_id: "generic", grouped_under: null, group_members: [],
  stale_count: 0, has_conflict: false, email_count: 1, kinds: [], first_seen: null, last_seen: null, explanation: "", settings_url: null,
  evidence: [], ...over,
});
const list = [
  acc({ id: 1, service_name: "Bundesliga", needs_reanalysis: true, stale_count: 2, migration_status: "not_reviewed" }),
  acc({ id: 2, service_name: "CDkeys", needs_reanalysis: false, stale_count: 1, migration_status: "needs_update" }), // a lower-ranked finding is stale
  acc({ id: 3, service_name: "Bank", migration_status: "needs_update" }),
  acc({ id: 4, service_name: "Shop", migration_status: "updated" }),
];

describe("stale-findings filter", () => {
  it("counts services with any stale finding, not only a stale headline", () => {
    expect(isStale(list[1])).toBe(true);
    expect(countStale(list)).toBe(2);
  });
  it("filters to stale or up-to-date services", () => {
    expect(applyFilters(list, { ...DEFAULT_FILTERS, freshness: "stale" }).map((a) => a.service_name).sort()).toEqual(["Bundesliga", "CDkeys"]);
    expect(applyFilters(list, { ...DEFAULT_FILTERS, freshness: "current" }).map((a) => a.service_name).sort()).toEqual(["Bank", "Shop"]);
    expect(applyFilters(list, DEFAULT_FILTERS)).toHaveLength(4);
  });
  it("combines with the separate migration-status filter", () => {
    const f = { ...DEFAULT_FILTERS, freshness: "stale" as const, status: "needs_update" as const };
    expect(applyFilters(list, f).map((a) => a.service_name)).toEqual(["CDkeys"]);
  });
  it("updates when re-analysis clears the flags", () => {
    const fixed = list.map((a) => ({ ...a, needs_reanalysis: false, stale_count: 0 }));
    expect(countStale(fixed)).toBe(0);
    expect(applyFilters(fixed, { ...DEFAULT_FILTERS, freshness: "stale" })).toEqual([]);
  });
});
