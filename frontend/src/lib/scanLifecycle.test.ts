import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// query-core treats an environment without `window` as a server and then never polls; pretend to be a browser.
vi.hoisted(() => { (globalThis as unknown as { window: unknown }).window = globalThis; });

import { api } from "./api";
import { applyFilters, DEFAULT_FILTERS } from "./accounts";
import { scanProgress } from "./format";
import { activeScanInterval, activeScanQuery } from "./hooks";
import type { Account, Scan } from "./types";

const running = (over: Partial<Scan> = {}): Scan => ({
  id: 9, status: "running", outcome: "running", cancel_requested: false, warnings: [], comprehensive: 1, discovered: 1000,
  messages_listed: 1400, estimate_hits: null, mailbox_total: 6767, metadata_only: 0, skipped_limit: 0, pending_retry: 0, full_failed: 0,
  new_services: 0, updated_services: 0, services_total: null, queries_total: 1, queries_done: 0, mode: "deep", period: "all",
  phase: "listing", started_at: "2026-10-31T17:06:12Z", finished_at: null, sample_size: 0, messages_examined: 400, messages_cached: 100,
  messages_failed: 0, full_fetched: 0, accounts_found: 3, matching_enabled: 1, error_code: null, error_message: null, ...over,
});

let calls: { url: string; method: string }[];
beforeEach(() => {
  vi.useFakeTimers();
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), method: init?.method ?? "GET" });
    return { ok: true, status: 200, json: async () => running() } as Response; // plain object: no real I/O under fake timers
  }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const observe = (client: QueryClient) => new QueryObserver(client, activeScanQuery as never);

describe("scan activity is independent of the page that shows it", () => {
  it("polls faster while a scan runs and slowly otherwise", () => {
    expect(activeScanInterval(running())).toBe(1500);
    expect(activeScanInterval(null)).toBeGreaterThan(5000);
  });

  it("navigating away stops polling but never cancels or touches the backend job", async () => {
    const client = new QueryClient();
    const off = observe(client).subscribe(() => {});
    await vi.advanceTimersByTimeAsync(4000);
    const whileOnPage = calls.length;
    expect(whileOnPage).toBeGreaterThanOrEqual(2); // it polled while the page was mounted

    off(); // the Scans page unmounts (user opens Accounts, which has no scan polling)
    await vi.advanceTimersByTimeAsync(60_000);
    expect(calls.length).toBe(whileOnPage); // polling really stopped ...
    expect(calls.every((c) => c.method === "GET" && c.url.endsWith("/api/scans/active"))).toBe(true); // ... and nothing else was sent
    expect(calls.some((c) => /cancel/.test(c.url))).toBe(false);
  });

  it("returning to the page shows the cached status at once and then the fresh one", async () => {
    const client = new QueryClient();
    const first = observe(client).subscribe(() => {});
    await vi.advanceTimersByTimeAsync(100);
    first();
    const back = observe(client);
    expect((back.getCurrentResult().data as Scan).outcome).toBe("running"); // not hidden by a UI reset
    const before = calls.length;
    const off = back.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(100);
    expect(calls.length).toBeGreaterThan(before); // and it refreshes
    off();
  });

  it("a browser refresh (brand-new cache) learns the running scan from the backend alone", async () => {
    const reloaded = new QueryClient();
    const off = observe(reloaded).subscribe(() => {});
    await vi.advanceTimersByTimeAsync(100);
    expect((reloaded.getQueryData(["scans", "active"]) as Scan).id).toBe(9);
    off();
    expect(calls.every((c) => c.method === "GET")).toBe(true);
  });

  it("the only client call that can stop a scan is the explicit cancel request", async () => {
    await api.cancelScan(9);
    expect(calls).toEqual([{ url: expect.stringMatching(/\/api\/scans\/9\/cancel$/), method: "POST" }]);
  });
});

describe("scan progress wording", () => {
  it("is provisional while listing, honest about cancelling", () => {
    expect(scanProgress(running()).pct).toBe(50);
    expect(scanProgress(running()).text).toMatch(/Searching Gmail · 500 of 1,000 emails so far/);
    expect(scanProgress(running({ phase: "analysing" })).text).toMatch(/^Reading account emails/);
    expect(scanProgress(running({ cancel_requested: true })).text).toMatch(/^Cancelling…/);
    expect(scanProgress(running({ discovered: 0, messages_examined: 0, messages_cached: 0 })).pct).toBeNull();
  });
});

describe("accounts are ranked by migration relevance, not by phone words", () => {
  const acc = (over: Partial<Account>): Account => ({
    id: 1, domain: "a.com", service_name: "A", source: "scan", migration_status: "not_reviewed", notes: "", dismissed: false,
    level: "discovered", match: "none", context: "unknown", relevance: "none", priority: 0, needs_reanalysis: false, marketing_only: false, importance: "medium", importance_reason: "", importance_source: "rule", importance_override: null, category: null, category_label: null, confirmed: false, account_evidence: "emails", in_queue: true, queue_position: null, guide_id: "generic", grouped_under: null, group_members: [], stale_count: 0,
    has_conflict: false, email_count: 1, kinds: [], first_seen: null, last_seen: null, explanation: "", settings_url: null, evidence: [], ...over,
  });
  const restaurant = acc({ id: 1, service_name: "Gastronovi", level: "exact", match: "exact", context: "transaction", relevance: "low", priority: 140 });
  const bank = acc({ id: 2, service_name: "Bank", level: "phone_related", match: "mentioned", context: "security_2fa", relevance: "medium", priority: 235 });

  it("puts SMS security above an exact number from a reservation", () => {
    expect(applyFilters([restaurant, bank], DEFAULT_FILTERS).map((a) => a.service_name)).toEqual(["Bank", "Gastronovi"]);
  });
  it("can filter by relevance", () => {
    expect(applyFilters([restaurant, bank], { ...DEFAULT_FILTERS, relevance: "low" }).map((a) => a.service_name)).toEqual(["Gastronovi"]);
  });
});
