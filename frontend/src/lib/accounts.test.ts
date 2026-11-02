import { describe, expect, it } from "vitest";
import { applyFilters, countByEvidence, DEFAULT_FILTERS, matchesEvidence } from "./accounts";
import { coverageText, describeError, duration, LEVEL_LABEL, OUTCOME_LABEL, reconciles, RECONNECT_CODES, scanLabel, servicesLabel, STATUS_LABEL, warningText } from "./format";
import type { Account, Scan } from "./types";

const acc = (over: Partial<Account>): Account => ({
  id: 1, domain: "acme.com", service_name: "Acme", source: "scan", migration_status: "not_reviewed", notes: "", dismissed: false,
  level: "discovered", has_conflict: false, email_count: 1, kinds: [], first_seen: null, last_seen: null, explanation: "",
  settings_url: null, evidence: [], match: "none", context: "unknown", relevance: "none", priority: 0,
  needs_reanalysis: false, marketing_only: false, importance: "medium", importance_reason: "", importance_source: "rule", importance_override: null, category: null, category_label: null, confirmed: false, account_evidence: "emails", in_queue: true, queue_position: null, guide_id: "generic", grouped_under: null, group_members: [], stale_count: 0, ...over,
});

const list = [
  acc({ id: 1, service_name: "Zed", domain: "zed.io", level: "discovered", last_seen: "2025-06-01" }),
  acc({ id: 2, service_name: "Acme", domain: "acme.com", level: "exact", last_seen: "2023-01-01" }),
  acc({ id: 3, service_name: "DFB", domain: "dfb.de", level: "conflicting", last_seen: "2025-01-01" }),
  acc({ id: 4, service_name: "Pay", domain: "pay.com", level: "partial", has_conflict: true, last_seen: "2024-01-01", migration_status: "updated" }),
  acc({ id: 5, service_name: "Chat", domain: "chat.org", level: "phone_related", last_seen: "2024-06-01" }),
];
const ids = (a: Account[]) => a.map((x) => x.id);

describe("evidence filters", () => {
  it("filters each level exactly", () => {
    for (const [lvl, id] of [["exact", 2], ["partial", 4], ["phone_related", 5], ["discovered", 1]] as const) {
      expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, evidence: lvl }))).toEqual([id]);
    }
  });
  it("'different number' includes accounts that also have stronger evidence", () => {
    expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, evidence: "conflicting", sort: "alpha" }))).toEqual([3, 4]);
    expect(matchesEvidence(list[3], "partial")).toBe(true);
  });
  it("counts match the filters", () => {
    expect(countByEvidence(list)).toEqual({ all: 5, exact: 1, partial: 1, phone_related: 1, discovered: 1, conflicting: 2 });
  });
});

describe("status filters and search", () => {
  it("open = not yet resolved", () => {
    expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, status: "open", sort: "alpha" }))).toEqual([2, 5, 3, 1]);
    expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, status: "updated" }))).toEqual([4]);
  });
  it("searches name and domain, case-insensitively", () => {
    expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, query: " ACME " }))).toEqual([2]);
    expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, query: "dfb.de" }))).toEqual([3]);
  });
});

describe("sorting", () => {
  it("strongest evidence first", () => expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, sort: "strongest" }))).toEqual([2, 4, 5, 3, 1]));
  it("most recent first", () => expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, sort: "recent" }))).toEqual([1, 3, 5, 4, 2]));
  it("alphabetical", () => expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, sort: "alpha" }))).toEqual([2, 5, 3, 4, 1]));
  it("migration relevance puts unresolved + strongest first and finished accounts last", () => {
    expect(ids(applyFilters(list, { ...DEFAULT_FILTERS, sort: "relevant" }))).toEqual([2, 5, 3, 1, 4]);
  });
  it("does not mutate the input", () => {
    const copy = [...list];
    applyFilters(list, { ...DEFAULT_FILTERS, sort: "alpha" });
    expect(list).toEqual(copy);
  });
});

describe("labels and messages", () => {
  it("never calls anything a confirmed or live result", () => {
    const text = Object.values(LEVEL_LABEL).join(" ").toLowerCase();
    expect(text).not.toMatch(/confirmed|verified|current|live|%/);
    expect(LEVEL_LABEL.conflicting).toBe("Different number seen");
  });
  it("has all six migration statuses", () => expect(Object.keys(STATUS_LABEL)).toHaveLength(6));
  it("describes scans and durations", () => {
    expect(scanLabel("deep", "3y")).toBe("Deep · last 3 years");
    expect(scanLabel("quick", null)).toBe("Quick");
    expect(duration("2026-01-01T00:00:00Z", "2026-01-01T01:05:00Z")).toBe("1h 5m");
    expect(duration("2026-01-01T00:00:00Z", null)).toBe("running…");
  });
  it("falls back safely for unknown error codes", () => {
    expect(describeError("rate_limited")).toMatch(/rate-limiting/);
    expect(describeError("weird")).toBe("Something went wrong (weird).");
  });
  it("explains every failure category actionably, and only reconnect-type failures offer a reconnect", () => {
    for (const code of ["reauth_required", "insufficient_permissions", "rate_limited", "invalid_request", "network_error", "internal_error"]) {
      expect(describeError(code)).not.toMatch(/^Something went wrong/);
    }
    expect(RECONNECT_CODES).toContain("insufficient_permissions");
    expect(RECONNECT_CODES).not.toContain("rate_limited");
    expect(RECONNECT_CODES).not.toContain("invalid_request");
  });
});

const scan = (over: Partial<Scan> = {}): Scan => ({
  id: 7, status: "completed", outcome: "completed", cancel_requested: false, warnings: [], comprehensive: 0, discovered: 1892, messages_listed: 3031,
  estimate_hits: 1400, mailbox_total: 6767, metadata_only: 0, skipped_limit: 0, pending_retry: 0, full_failed: 0, new_services: 3,
  updated_services: 5, services_total: 91, queries_total: 8, queries_done: 8, mode: "deep", period: "all", phase: null,
  started_at: "2026-10-31T17:06:12Z", finished_at: "2026-10-31T17:11:35Z", sample_size: 20000, messages_examined: 1622,
  messages_cached: 259, messages_failed: 11, full_fetched: 60, accounts_found: 8, matching_enabled: 1, error_code: null,
  error_message: null, ...over,
});

describe("scan diagnostics wording", () => {
  it("has distinct labels for the four end states", () => {
    const labels = [OUTCOME_LABEL.completed, OUTCOME_LABEL.completed_with_warnings, OUTCOME_LABEL.cancelled, OUTCOME_LABEL.failed];
    expect(new Set(labels).size).toBe(4);
  });
  it("reconciles unique ids: the real deep scan 7 adds up to 1,892, not 3,031", () => {
    expect(reconciles(scan())).toBe(true);
    expect(reconciles(scan({ discovered: 3031 }))).toBe(false); // the raw search-hit sum is not the unique count
  });
  it("search-based coverage names the mailbox total as Gmail's count and never claims the whole mailbox", () => {
    const text = coverageText(scan());
    expect(text).toMatch(/1,892 unique messages matched/);
    expect(text).toMatch(/6,767 messages Gmail reports/);
    expect(text).toMatch(/never examined/);
    expect(text).not.toMatch(/every message|entire mailbox|fully/i);
  });
  it("only a clean comprehensive scan claims every message was covered", () => {
    expect(coverageText(scan({ comprehensive: 1 }))).toMatch(/Every message in scope/);
    expect(coverageText(scan({ comprehensive: 1, outcome: "completed_with_warnings" }))).not.toMatch(/Every message/);
    expect(coverageText(scan({ comprehensive: 1, outcome: "cancelled" }))).toMatch(/resumes/);
    expect(coverageText(scan({ mode: "quick", period: null }))).toMatch(/not a scan of the whole mailbox/);
  });
  it("explains each warning with real counts", () => {
    expect(warningText("unreadable", scan({ pending_retry: 11 }))).toMatch(/11 emails could not be read.*retry/);
    expect(warningText("unreadable", scan({ pending_retry: 1 }))).toMatch(/1 email could not/);
    expect(warningText("limit_reached", scan({ skipped_limit: 1500 }))).toMatch(/1,500 emails.*counted, not lost/);
    expect(warningText("capped_per_domain", scan({ metadata_only: 26 }))).toMatch(/26 account emails.*headers only/);
  });
  it("says whether the services column counts new or all services", () => {
    expect(servicesLabel(scan())).toBe("3 new · 5 updated");
    expect(servicesLabel(scan({ new_services: 0, updated_services: 0, accounts_found: 32 }))).toBe("32 seen (new/updated not recorded)");
    expect(servicesLabel(scan({ new_services: 0, updated_services: 0, accounts_found: 0 }))).toBe("0 new · 0 updated");
  });
});
