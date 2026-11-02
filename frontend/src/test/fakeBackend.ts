import { vi } from "vitest";
import type { Account, AttributionPlan, Evidence, Guide, Importance, MigrationStatus } from "../lib/types";

/** A stored email finding with sensible defaults. */
export const finding = (message_id: string, over: Partial<Evidence> = {}): Evidence => ({
  message_id, subject: `Subject ${message_id}`, sent_at: "2026-05-01T10:00:00+00:00", kind: "registration", level: "discovered", rule: "account_email", hint: null,
  explanation: `Explanation ${message_id}`, gmail_url: `https://mail.google.com/mail/?authuser=me%40gmail.com#all/${message_id}`, match: "none", context: "registration",
  relevance: "none", stale: false, feedback: null, stale_reason: null, stale_detail: null, attribution: null, sms_security: false, ...over,
});

const RANK: Record<Importance, number> = { critical: 0, high: 1, medium: 2, low: 3 };
const UNRESOLVED: MigrationStatus[] = ["not_reviewed", "needs_update", "unable_to_verify"];

export const account = (over: Partial<Account> & Pick<Account, "id" | "service_name">): Account => ({
  domain: `${over.service_name.toLowerCase()}.com`, source: "scan", migration_status: "not_reviewed", notes: "", dismissed: false,
  level: "discovered", match: "none", context: "registration", relevance: "none", priority: 0, importance: "critical",
  importance_reason: "Synthetic reason.", automatic_importance: over.importance ?? "critical", automatic_reason: "Synthetic automatic reason.", importance_source: "registry", importance_override: null, category: "email", category_label: "Email / primary account",
  confirmed: false, account_evidence: "emails", in_queue: true, queue_position: null, guide_id: "generic", grouped_under: null, group_members: [],
  needs_reanalysis: false, marketing_only: false, stale_count: 0, has_conflict: false, intermediary: null, intermediary_label: null, email_count: 1, kinds: [], first_seen: null, last_seen: null,
  explanation: "Synthetic explanation.", settings_url: null, evidence: [], ...over,
});

export const GUIDES: Guide[] = [
  { id: "generic", name: "Other service", verified: false, verified_on: null, official_domains: [], settings_url: null, help_url: null, where: "Account settings", steps: ["Open the service yourself."], security: ["Add the new number first."] },
];

export interface Backend {
  accounts: Account[];
  calls: { method: string; path: string; body: Record<string, unknown> | null }[];
  /** reject the next PATCH with this HTTP status (500 etc.) */
  failPatch: number | null;
  /** make fetch itself fail the way a CORS rejection does in a browser (a TypeError) */
  offline: boolean;
  /** hold PATCH responses until `release()` is called */
  hold: boolean;
  /** POST /api/accounts/undo-status: fail before applying anything, or apply it and then lose the response */
  failUndo: "before" | "after" | null;
  release: () => void;
  getCount: () => number;
  /** what POST /api/accounts/:id/attribution answers (the `applied` part is added when confirm is true) */
  attribution: AttributionPlan | null;
}

/** In-memory stand-in for the NumberTrace API: same shapes, same queue rules, and it records every request. */
export function installFakeBackend(initial: Account[]): Backend {
  const waiters: (() => void)[] = [];
  const be: Backend = {
    accounts: initial.map((a) => ({ ...a })),
    calls: [], failPatch: null, offline: false, hold: false, failUndo: null, attribution: null,
    release: () => { be.hold = false; waiters.splice(0).forEach((w) => w()); },
    getCount: () => be.calls.filter((c) => c.method === "GET" && c.path === "/api/accounts").length,
  };

  const view = (): Account[] => {
    const order = be.accounts
      .filter((a) => a.in_queue && !a.dismissed && UNRESOLVED.includes(a.migration_status))
      .sort((a, b) => RANK[a.importance] - RANK[b.importance] || a.id - b.id);
    return be.accounts.map((a) => ({ ...a, queue_position: order.includes(a) ? order.indexOf(a) + 1 : null }));
  };
  const summary = () => {
    const live = be.accounts.filter((a) => a.in_queue && !a.dismissed);
    const pending = live.filter((a) => UNRESOLVED.includes(a.migration_status));
    const n = (s: MigrationStatus) => live.filter((a) => a.migration_status === s).length;
    return {
      queue: {
        in_scope: live.length, excluded_marketing_only: 0, remaining: pending.length,
        critical_remaining: pending.filter((a) => a.importance === "critical").length, high_remaining: pending.filter((a) => a.importance === "high").length,
        medium_remaining: 0, low_remaining: pending.filter((a) => a.importance === "low").length, needs_update: n("needs_update"), updated: n("updated"),
        not_linked: n("not_linked"), no_longer_used: n("no_longer_used"), unable_to_verify: n("unable_to_verify"), not_reviewed: n("not_reviewed"),
        reviewed: live.length - n("not_reviewed"), resolved: n("updated") + n("not_linked") + n("no_longer_used"),
        reviewed_percent: 0, updated_percent: 0, resolved_percent: 0, next: null,
      },
    };
  };
  const json = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body }) as Response;

  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const path = new URL(String(url)).pathname;
    const method = init?.method ?? "GET";
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
    be.calls.push({ method, path, body });
    if (be.offline) throw new TypeError("Failed to fetch"); // what the browser reports for a CORS-blocked request
    if (method === "POST" && path === "/api/accounts/undo-status") {
      if (be.failUndo === "before") return json({ detail: { code: "internal_error", message: "Something went wrong on the server." } }, 500);
      const out = { restored: [] as number[], already: [] as number[], conflicts: [] as number[] };
      for (const st of (body?.steps ?? []) as { id: number; expect: MigrationStatus; restore: MigrationStatus }[]) {
        const row = be.accounts.find((a) => a.id === st.id);
        if (!row) out.conflicts.push(st.id);
        else if (row.migration_status === st.expect) { row.migration_status = st.restore; out.restored.push(st.id); }
        else if (row.migration_status === st.restore) out.already.push(st.id);
        else out.conflicts.push(st.id);
      }
      if (be.failUndo === "after") return json({ detail: { code: "internal_error", message: "Something went wrong on the server." } }, 500);
      return json(out);
    }
    if (method === "PATCH") {
      if (be.hold) await new Promise<void>((r) => waiters.push(r));
      if (be.failPatch) return json({ detail: { code: "internal_error", message: "Something went wrong on the server." } }, be.failPatch);
      const id = Number(path.split("/").pop());
      const target = be.accounts.find((a) => a.id === id)!;
      const previous = target.migration_status;
      if (typeof body?.migration_status === "string") target.migration_status = body.migration_status as MigrationStatus;
      if (typeof body?.notes === "string") target.notes = body.notes;
      const skipped: { id: number; domain: string; importance: Importance | null }[] = [];
      if (typeof body?.importance === "string") {
        const setLevel = (a: Account, v: string) => {
          a.importance_override = v === "auto" ? null : (v as Importance);
          a.importance = v === "auto" ? (a.automatic_importance ?? a.importance) : (v as Importance);
          a.importance_source = v === "auto" ? "registry" : "user";
        };
        const previousOverride = target.importance_override;
        setLevel(target, body.importance);
        if (body.apply_to_group && previousOverride !== target.importance_override) {
          for (const m of target.group_members) {
            const other = be.accounts.find((a) => a.id === m.id);
            if (!other) continue;
            if (other.importance_override === previousOverride) setLevel(other, body.importance);
            else if (other.importance_override !== target.importance_override) skipped.push({ id: other.id, domain: other.domain, importance: other.importance_override });
          }
        }
      }
      if (body?.apply_to_group && typeof body.migration_status === "string") {
        for (const m of target.group_members) {
          const other = be.accounts.find((a) => a.id === m.id);
          if (other && other.migration_status === previous) other.migration_status = body.migration_status as MigrationStatus;
        }
      }
      return json({ ...view().find((a) => a.id === id), group_skipped: skipped });
    }
    if (method === "POST" && /^\/api\/accounts\/\d+\/attribution$/.test(path) && be.attribution) {
      return json(body?.confirm ? { ...be.attribution, applied: { moved: be.attribution.moves, created: [], source_hidden: be.attribution.source_after.will_hide } } : be.attribution);
    }
    if (path === "/api/gmail/status") return json({ oauth_configured: true, config_error: null, connected: true, needs_reauth: false, email: "me@gmail.com", connected_at: null, scope: "", token_protection: "windows-dpapi" });
    if (path === "/api/accounts") return json({ summary: summary(), removed_count: 0, accounts: view() });
    if (path === "/api/guides") return json({ verification_note: "note", guides: GUIDES });
    if (path === "/api/phone") return json({ configured: true, old_masked: null, new_masked: null, region: "DE", supported_regions: ["DE"] });
    return json(null);
  }));
  return be;
}
