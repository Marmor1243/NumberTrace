import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { reanalysisInterval, reanalysisSummary, watchReanalysis } from "./reanalysis";
import type { ReanalysisJob } from "./types";

// query-core treats an environment without `window` as a server and then never polls; pretend to be a browser.
vi.hoisted(() => { (globalThis as unknown as { window: unknown }).window = globalThis; });

const job = (over: Partial<ReanalysisJob> = {}): ReanalysisJob => ({
  id: 3, service_id: 1, status: "running", total: 4, done: 1, reanalysed: 1, unavailable: 0, failed: 0, error_code: null,
  error_message: null, started_at: "2026-10-31T20:00:00Z", finished_at: null, cancel_requested: false, retried: 0, remaining_stale: null, issues: {}, ...over,
});

let current: ReanalysisJob | null;
let calls: { url: string; method: string }[];
beforeEach(() => {
  vi.useFakeTimers();
  calls = [];
  current = job();
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), method: init?.method ?? "GET" });
    const body = String(url).includes("/api/reanalysis/current") ? current : { accounts: [] };
    return { ok: true, status: 200, json: async () => body } as Response;
  }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const count = (needle: string) => calls.filter((c) => c.url.includes(needle)).length;

describe("the UI updates by itself when a re-analysis finishes", () => {
  it("polls only while a job runs", () => {
    expect(reanalysisInterval(job())).toBe(1000);
    expect(reanalysisInterval(job({ status: "completed" }))).toBe(false);
    expect(reanalysisInterval(null)).toBe(false);
  });

  it("refetches accounts, summary and diagnostics when the running job completes, and not before", async () => {
    const client = new QueryClient();
    // pages that are currently showing these queries
    const accounts = new QueryObserver(client, { queryKey: ["accounts", false], queryFn: api.accounts as never });
    const summary = new QueryObserver(client, { queryKey: ["summary"], queryFn: api.summary as never });
    const offA = accounts.subscribe(() => {});
    const offS = summary.subscribe(() => {});
    const stop = watchReanalysis(client);
    await vi.advanceTimersByTimeAsync(3500);
    const duringJob = count("/api/accounts");
    expect(current?.status).toBe("running");
    expect(count("/api/reanalysis/current")).toBeGreaterThanOrEqual(3); // progress polling
    expect(count("/api/accounts")).toBe(duringJob);

    current = job({ status: "completed", done: 4, reanalysed: 4, finished_at: "2026-10-31T20:00:05Z" }); // the backend finishes
    await vi.advanceTimersByTimeAsync(1500);
    expect(count("/api/accounts")).toBeGreaterThan(duringJob); // badges/evidence refetched, no browser refresh needed
    expect(count("/api/summary")).toBeGreaterThan(1);

    const polls = count("/api/reanalysis/current");
    await vi.advanceTimersByTimeAsync(30_000);
    expect(count("/api/reanalysis/current")).toBe(polls); // polling stopped once finished
    expect(calls.every((c) => c.method === "GET")).toBe(true); // watching never starts, cancels or changes a job
    stop(); offA(); offS();
  });
});

describe("result wording", () => {
  it("reports success and warnings honestly and never claims live account state", () => {
    const ok = reanalysisSummary(job({ status: "completed", reanalysed: 4 }));
    expect(ok).toMatch(/4 findings were re-read with the current rules/);
    expect(ok).toMatch(/not a check of the account's current settings/);
    const warn = reanalysisSummary(job({ status: "completed_with_warnings", reanalysed: 2, unavailable: 1, failed: 1 }));
    expect(warn).toMatch(/1 email is no longer in Gmail \(the old finding was kept and is still marked\)/);
    expect(warn).toMatch(/1 email could not be read .*try again/);
    expect(reanalysisSummary(job({ reanalysed: 1 }))).toMatch(/^1 finding was/);
  });

  it("starting a re-analysis posts only for the chosen service (null = all stale findings)", async () => {
    await api.startReanalysis(7);
    await api.startReanalysis(null);
    expect(calls.map((c) => c.method)).toEqual(["POST", "POST"]);
    expect(calls.every((c) => c.url.endsWith("/api/reanalysis"))).toBe(true);
  });
});
