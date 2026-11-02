import type {
  Account, AccountsResponse, AppSettings, DashboardSummary, Diagnostics, GmailStatus, GuidesResponse, Health, Importance, MigrationStatus, PhoneInfo, Scan,
  AttributionPlan, ReanalysisJob, ScanMode, ScanPeriod, Verdict, VerifyResult,
} from "./types";

const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://127.0.0.1:8000";

export class ApiError extends Error {
  constructor(
    public code: string,
    message: string,
    public status = 0,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = init.method ?? "GET";
  const headers: Record<string, string> = {};
  if (method !== "GET") {
    headers["X-NumberTrace"] = "1"; // required by the backend for state-changing calls
    if (init.body) headers["Content-Type"] = "application/json";
  }
  let res: Response;
  try {
    res = await fetch(BASE + path, { ...init, headers });
  } catch {
    throw new ApiError("backend_unreachable", "Cannot reach the NumberTrace backend. Is it running?");
  }
  if (!res.ok) {
    let code = "request_failed";
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      const d = body?.detail;
      if (d && typeof d === "object" && !Array.isArray(d)) {
        code = d.code ?? code;
        message = d.message ?? message;
      }
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(code, message, res.status);
  }
  return (await res.json()) as T;
}

const json = (body: unknown) => JSON.stringify(body);

export const api = {
  health: () => request<Health>("/api/health"),
  summary: () => request<DashboardSummary>("/api/summary"),

  gmailStatus: () => request<GmailStatus>("/api/gmail/status"),
  gmailAuthorize: () => request<{ authorization_url: string }>("/api/gmail/authorize", { method: "POST" }),
  gmailVerify: () => request<VerifyResult>("/api/gmail/verify"),
  gmailDisconnect: () =>
    request<{ disconnected: boolean; local_tokens_deleted: boolean; revoked_at_google: boolean }>("/api/gmail/disconnect", { method: "POST" }),

  phone: () => request<PhoneInfo>("/api/phone"),
  // The typed number is sent once and never kept in React state afterwards, localStorage or the URL.
  savePhone: (body: { old_number?: string; new_number?: string; region: string }) =>
    request<PhoneInfo>("/api/phone", { method: "PUT", body: json(body) }),
  deletePhone: () => request<{ deleted: boolean }>("/api/phone", { method: "DELETE" }),

  accounts: (includeDismissed = false) => request<AccountsResponse>(`/api/accounts${includeDismissed ? "?include_dismissed=true" : ""}`),
  addAccount: (domain: string, service_name?: string) =>
    request<Account>("/api/accounts", { method: "POST", body: json({ domain, service_name: service_name || null }) }),
  guides: () => request<GuidesResponse>("/api/guides"),
  patchAccount: (id: number, patch: { migration_status?: MigrationStatus; notes?: string; importance?: Importance | "auto"; confirmed?: boolean; apply_to_group?: boolean }) =>
    request<Account & { group_skipped?: { id: number; domain: string; importance: Importance | null }[] }>(`/api/accounts/${id}`, { method: "PATCH", body: json(patch) }),
  /** Atomic, idempotent undo of quick "not linked" decisions; rows changed since come back as conflicts, never overwritten. */
  undoStatus: (steps: { id: number; expect: MigrationStatus; restore: MigrationStatus }[]) =>
    request<{ restored: number[]; already: number[]; conflicts: number[] }>("/api/accounts/undo-status", { method: "POST", body: json({ steps }) }),
  removeAccount: (id: number) => request<{ result: "deleted" | "dismissed" }>(`/api/accounts/${id}`, { method: "DELETE" }),
  setFeedback: (messageId: string, verdict: Verdict) =>
    request<Account>(`/api/findings/${encodeURIComponent(messageId)}/feedback`, { method: "PUT", body: json({ verdict }) }),
  clearFeedback: (messageId: string) => request<Account>(`/api/findings/${encodeURIComponent(messageId)}/feedback`, { method: "DELETE" }),
  /** Read-only check of which service each stored email really came from. Changes nothing unless `confirm` is true. */
  checkAttribution: (id: number, confirm = false, expectMoves?: number) =>
    request<AttributionPlan>(`/api/accounts/${id}/attribution`, { method: "POST", body: json({ confirm, expect_moves: expectMoves ?? null }) }),
  restoreAccount: (id: number) => request<Account>(`/api/accounts/${id}/restore`, { method: "POST" }),

  scans: () => request<Scan[]>("/api/scans"),
  startScan: (mode: ScanMode, period: ScanPeriod | null, comprehensive = false) =>
    request<Scan>("/api/scans", { method: "POST", body: json({ mode, period, comprehensive }) }),
  /** The running scan or null. Read-only: polling it (or not) has no effect on the scan job. */
  activeScan: () => request<Scan | null>("/api/scans/active"),
  diagnostics: () => request<Diagnostics>("/api/scans/diagnostics"),
  cancelScan: (id: number) => request<Scan>(`/api/scans/${id}/cancel`, { method: "POST" }),

  startReanalysis: (serviceId: number | null) =>
    request<ReanalysisJob>("/api/reanalysis", { method: "POST", body: json({ service_id: serviceId }) }),
  reanalysisCurrent: () => request<ReanalysisJob | null>("/api/reanalysis/current"),
  cancelReanalysis: (id: number) => request<ReanalysisJob>(`/api/reanalysis/${id}/cancel`, { method: "POST" }),

  settings: () => request<AppSettings>("/api/settings"),
  saveSettings: (patch: { scan_sample_size?: number; message_limit?: number }) =>
    request<AppSettings>("/api/settings", { method: "PUT", body: json(patch) }),
  deleteScanData: () => request<{ deleted_scans: number; removed_services: number }>("/api/data", { method: "DELETE" }),
  deleteEverything: () =>
    request<{ deleted: boolean; local_tokens_deleted: boolean; revoked_at_google: boolean; phone_deleted: boolean }>("/api/data/all", { method: "DELETE" }),
};
