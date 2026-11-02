import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { applyFilters, DEFAULT_FILTERS } from "./accounts";
import { canMarkUpdated, finished, guideFor, nextAfter, queueOf, safeHttpsUrl, splitQueue, suggestedStep, WIZARD_STEPS } from "./migration";
import { staleReasonText, watchReanalysis } from "./reanalysis";
import type { Account, Guide, ReanalysisJob } from "./types";

// query-core treats an environment without `window` as a server and then never polls; pretend to be a browser.
vi.hoisted(() => { (globalThis as unknown as { window: unknown }).window = globalThis; });

const acc = (over: Partial<Account>): Account => ({
  id: 1, domain: "a.com", service_name: "A", source: "scan", migration_status: "not_reviewed", notes: "", dismissed: false,
  level: "discovered", match: "none", context: "unknown", relevance: "none", priority: 0, importance: "medium", importance_reason: "",
  importance_source: "rule", importance_override: null, category: null, category_label: null, confirmed: false, account_evidence: "emails",
  in_queue: true, queue_position: null, guide_id: "generic", grouped_under: null, group_members: [], needs_reanalysis: false, marketing_only: false, stale_count: 0,
  has_conflict: false, email_count: 1, kinds: [], first_seen: null, last_seen: null, explanation: "", settings_url: null, evidence: [], ...over,
});

const list = [
  acc({ id: 1, service_name: "Google", importance: "critical", queue_position: 1 }),
  acc({ id: 2, service_name: "WhatsApp", importance: "high", queue_position: 2, migration_status: "needs_update" }),
  acc({ id: 3, service_name: "Reservation", importance: "low", queue_position: 3 }),
  acc({ id: 4, service_name: "PayPal", importance: "critical", migration_status: "updated" }),
  acc({ id: 5, service_name: "Promo", importance: "low", in_queue: false, marketing_only: true, account_evidence: "marketing_only" }),
  acc({ id: 6, service_name: "Removed", importance: "high", dismissed: true, queue_position: 4 }),
];

describe("migration queue", () => {
  it("uses the backend order and leaves out finished, excluded and removed accounts", () => {
    expect(queueOf(list).map((a) => a.service_name)).toEqual(["Google", "WhatsApp", "Reservation"]);
  });
  it("splits low-priority items from the focus list so marketing and one-offs do not clutter it", () => {
    const { focus, low } = splitQueue(list);
    expect(focus.map((a) => a.service_name)).toEqual(["Google", "WhatsApp"]);
    expect(low.map((a) => a.service_name)).toEqual(["Reservation"]);
  });
  it("lists finished accounts separately and never includes marketing-only ones", () => {
    expect(finished(list).map((a) => a.service_name)).toEqual(["PayPal"]);
  });
  it("moves to the next account and wraps around", () => {
    const q = queueOf(list);
    expect(nextAfter(q, 1)?.service_name).toBe("WhatsApp");
    expect(nextAfter(q, 3)?.service_name).toBe("Google");
    expect(nextAfter([], 1)).toBeNull();
  });
});

describe("accounts page ordering and filters", () => {
  it("sorts by migration priority: queue order first, then the rest", () => {
    const names = applyFilters(list.filter((a) => !a.dismissed), DEFAULT_FILTERS).map((a) => a.service_name);
    expect(names.slice(0, 3)).toEqual(["Google", "WhatsApp", "Reservation"]);
    expect(DEFAULT_FILTERS.sort).toBe("priority");
  });
  it("filters by priority level", () => {
    expect(applyFilters(list, { ...DEFAULT_FILTERS, importance: "critical" }).map((a) => a.service_name).sort()).toEqual(["Google", "PayPal"]);
  });
  it("an important account without phone evidence is still ahead of an unimportant account with strong evidence", () => {
    const bank = acc({ id: 10, service_name: "Bank", importance: "critical", queue_position: 1, relevance: "none", priority: 0 });
    const reservation = acc({ id: 11, service_name: "Linde", importance: "low", queue_position: 2, level: "exact", relevance: "low", priority: 140 });
    expect(applyFilters([reservation, bank], DEFAULT_FILTERS).map((a) => a.service_name)).toEqual(["Bank", "Linde"]);
  });
});

describe("wizard", () => {
  it("has the five required steps and never advances for you", () => {
    expect(WIZARD_STEPS).toHaveLength(5);
    expect(suggestedStep("not_reviewed")).toBe(0);
    expect(suggestedStep("needs_update")).toBe(2);
    expect(canMarkUpdated(false)).toBe(false); // "updated" needs your explicit confirmation
    expect(canMarkUpdated(true)).toBe(true);
  });
});

describe("guidance links", () => {
  const guides: Guide[] = [
    { id: "generic", name: "Other", verified: false, verified_on: null, official_domains: [], settings_url: null, help_url: null, where: "x", steps: ["a"] },
    { id: "paypal", name: "PayPal", verified: true, verified_on: "2026-10-31", official_domains: ["paypal.com"], settings_url: "https://www.paypal.com/myaccount/settings/", help_url: null, where: "x", steps: ["a"] },
  ];
  it("only absolute https links without credentials become clickable", () => {
    expect(safeHttpsUrl("https://www.paypal.com/myaccount/settings/")).toBe("https://www.paypal.com/myaccount/settings/");
    for (const bad of ["http://paypal.com", "javascript:alert(1)", "https://user:pw@evil.example/", "//evil.example", "paypal.com", null, undefined, ""]) {
      expect(safeHttpsUrl(bad as string | null)).toBeNull();
    }
  });
  it("falls back to unverified generic guidance for unknown services", () => {
    expect(guideFor({ guide_id: "paypal" }, guides)?.verified).toBe(true);
    expect(guideFor({ guide_id: "nope" }, guides)?.id).toBe("generic");
    expect(guideFor({ guide_id: "generic" }, guides)?.settings_url).toBeNull();
  });
});

describe("re-analysis diagnostics wording and the refresh race", () => {
  it("explains each reason without inventing one", () => {
    expect(staleReasonText("unavailable")).toMatch(/no longer in Gmail/);
    expect(staleReasonText("read_failed", "rate_limited")).toMatch(/\(rate_limited\)/);
    expect(staleReasonText("analysis_error", "ValueError")).toMatch(/could not be analysed.*\(ValueError\)/);
    expect(staleReasonText("not_attempted", "cancelled")).not.toMatch(/cancelled\)/);
    expect(staleReasonText(null)).toBeNull();
  });

  describe("a short job that finishes between two polls still refreshes the accounts", () => {
    let current: ReanalysisJob | null;
    let calls: string[];
    const job = (over: Partial<ReanalysisJob>): ReanalysisJob => ({
      id: 1, service_id: 3, status: "completed", total: 1, done: 1, reanalysed: 1, unavailable: 0, failed: 0, retried: 0, remaining_stale: 0, issues: {},
      error_code: null, error_message: null, started_at: "2026-11-01T10:00:00Z", finished_at: "2026-11-01T10:00:01Z", cancel_requested: false, ...over,
    });
    beforeEach(() => {
      vi.useFakeTimers();
      calls = [];
      current = job({ id: 1 }); // an old, finished job from before the page loaded
      vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        calls.push(String(url));
        return { ok: true, status: 200, json: async () => (String(url).includes("/api/reanalysis/current") ? current : { accounts: [] }) } as Response;
      }));
    });
    afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

    it("does not refetch for a job that was already finished when the app loaded", async () => {
      const client = new QueryClient();
      const accounts = new QueryObserver(client, { queryKey: ["accounts", false], queryFn: async () => (await fetch("/api/accounts")).json() });
      const off = accounts.subscribe(() => {});
      const stop = watchReanalysis(client);
      await vi.advanceTimersByTimeAsync(200);
      const before = calls.filter((c) => c.includes("/api/accounts")).length;
      await vi.advanceTimersByTimeAsync(5000);
      expect(calls.filter((c) => c.includes("/api/accounts")).length).toBe(before);
      stop(); off();
    });

    it("refetches when a NEW job is first seen already finished (never observed as running)", async () => {
      const client = new QueryClient();
      const accounts = new QueryObserver(client, { queryKey: ["accounts", false], queryFn: async () => (await fetch("/api/accounts")).json() });
      const off = accounts.subscribe(() => {});
      const stop = watchReanalysis(client);
      await vi.advanceTimersByTimeAsync(200);
      const before = calls.filter((c) => c.includes("/api/accounts")).length;
      current = job({ id: 2 }); // started and finished within one polling gap
      await client.invalidateQueries({ queryKey: ["reanalysis"] }); // what the "Re-analyze" button does after the POST
      await vi.advanceTimersByTimeAsync(200);
      expect(calls.filter((c) => c.includes("/api/accounts")).length).toBeGreaterThan(before);
      stop(); off();
    });
  });
});
