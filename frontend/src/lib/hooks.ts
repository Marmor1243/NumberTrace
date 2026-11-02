import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { reanalysisQuery, watchReanalysis } from "./reanalysis";
import type { Scan } from "./types";

export const useHealth = () => useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 15_000, retry: false });
export const useGmailStatus = () => useQuery({ queryKey: ["gmail-status"], queryFn: api.gmailStatus, retry: false });
export const useSummary = () => useQuery({ queryKey: ["summary"], queryFn: api.summary, retry: false });
export const usePhone = () => useQuery({ queryKey: ["phone"], queryFn: api.phone, retry: false });
export const useDiagnostics = () => useQuery({ queryKey: ["diagnostics"], queryFn: api.diagnostics, retry: false, staleTime: 30_000 });
export const useSettings = () => useQuery({ queryKey: ["settings"], queryFn: api.settings, retry: false });
export const useAccounts = (includeDismissed = false) =>
  useQuery({ queryKey: ["accounts", includeDismissed], queryFn: () => api.accounts(includeDismissed), retry: false });

/** Polls every 1.5 s while a scan is running, so progress shows up without a manual refresh. */
export const useScans = () =>
  useQuery({
    queryKey: ["scans"],
    queryFn: api.scans,
    retry: false,
    refetchInterval: (q) => ((q.state.data as Scan[] | undefined)?.some((s) => s.status === "running") ? 1500 : false),
  });

/** Everything derived from stored accounts/scans/phone: call after any change that affects them. */
export function useInvalidateData() {
  const qc = useQueryClient();
  return () => Promise.all(["accounts", "summary", "scans", "phone"].map((k) => qc.invalidateQueries({ queryKey: [k] })));
}

export function useStartScan() {
  const invalidate = useInvalidateData();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ mode, period, comprehensive }: { mode: Parameters<typeof api.startScan>[0]; period: Parameters<typeof api.startScan>[1]; comprehensive?: boolean }) =>
      api.startScan(mode, period, comprehensive),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["diagnostics"] }); return invalidate(); },
  });
}

/**
 * Saves a migration status. The accounts cache is updated optimistically, so the UI reacts at once, rolled back with the
 * error shown if the request fails, and re-synced with the server afterwards. While pending, callers disable the buttons.
 */
export function useSetStatus(account: { id: number; group_members?: unknown[] }) {
  const qc = useQueryClient();
  const invalidate = useInvalidateData();
  return useMutation({
    mutationFn: (migration_status: import("./types").MigrationStatus) =>
      api.patchAccount(account.id, { migration_status, apply_to_group: (account.group_members?.length ?? 0) > 0 }),
    onMutate: async (migration_status) => {
      await qc.cancelQueries({ queryKey: ["accounts"] });
      const previous = qc.getQueriesData<import("./types").AccountsResponse>({ queryKey: ["accounts"] });
      qc.setQueriesData<import("./types").AccountsResponse>({ queryKey: ["accounts"] }, (old) =>
        old ? { ...old, accounts: old.accounts.map((a) => (a.id === account.id ? { ...a, migration_status } : a)) } : old);
      return { previous };
    },
    onError: (_e, _v, ctx) => ctx?.previous.forEach(([key, data]) => qc.setQueryData(key, data)),
    onSettled: () => invalidate(),
  });
}

export const useGuides = () => useQuery({ queryKey: ["guides"], queryFn: api.guides, retry: false, staleTime: Infinity });
export const useReanalysis = () => useQuery(reanalysisQuery);

/** Mounted once in the layout: refreshes accounts/summary as soon as any re-analysis job ends. */
export function useReanalysisWatcher() {
  const qc = useQueryClient();
  useEffect(() => watchReanalysis(qc), [qc]);
}

/** Faster while a scan runs; slow otherwise so a scan started elsewhere still shows up. */
export const activeScanInterval = (scan: Scan | null | undefined) => (scan ? 1500 : 10_000);

/** Read-only view of the backend's running scan. Mounting/unmounting it (navigation) never touches the scan job. */
export const activeScanQuery = {
  queryKey: ["scans", "active"] as const,
  queryFn: api.activeScan,
  retry: false,
  refetchInterval: (q: { state: { data: Scan | null | undefined } }) => activeScanInterval(q.state.data),
};
export const useActiveScan = () => useQuery(activeScanQuery);

/**
 * Mounted once in the app layout (so it works on every page): keeps accounts/summary fresh while a scan runs
 * and refreshes everything once when it ends, whichever page the user is looking at.
 */
export function useGlobalScanRefresh() {
  const invalidate = useInvalidateData();
  const qc = useQueryClient();
  const { data: active } = useActiveScan();
  const running = active?.id ?? null;
  const previous = useRef<number | null>(running);
  useEffect(() => {
    if (previous.current !== null && running === null) {
      void invalidate();
      void qc.invalidateQueries({ queryKey: ["diagnostics"] });
    }
    previous.current = running;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [running]);
  const found = active?.accounts_found;
  useEffect(() => {
    if (running !== null) {
      void qc.invalidateQueries({ queryKey: ["accounts"] });
      void qc.invalidateQueries({ queryKey: ["summary"] });
    }
  }, [found, running, qc]);
}
