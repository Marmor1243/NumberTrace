import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, ApiError } from "./api";
import { STATUS_LABEL } from "./format";
import { useInvalidateData } from "./hooks";
import { isUnresolved, successorAfter } from "./migration";
import type { Account, AccountsResponse, MigrationStatus } from "./types";

/** What one quick "Old number is not linked" decision changed, so exactly that can be put back. */
export interface QuickRecord {
  name: string;
  /** main account first, then sibling rows of the same vendor that the group decision moved */
  steps: { id: number; previous: MigrationStatus }[];
}

type Problem = { text: string; retry: () => void };

const reason = (e: unknown) => (e instanceof ApiError && e.code === "backend_unreachable"
  ? "the NumberTrace backend could not be reached (or the browser blocked the request)" : e instanceof Error ? e.message : "the backend rejected the request");

/**
 * The one place that applies "Old number is not linked" from the list, the keyboard or the wizard. It uses the existing
 * PATCH (status not_linked = Done) and only advances AFTER the save succeeded. One request at a time: repeated clicks or
 * keypresses while a save is running are ignored, so a status can never land on the wrong account.
 */
export function useQuickReview(opts: { queue: Account[]; onAdvance: (next: Account | null) => void; onRestore: (id: number) => void }) {
  const qc = useQueryClient();
  const invalidate = useInvalidateData();
  const busy = useRef(false);
  const [pendingId, setPendingId] = useState<number | null>(null);
  const [undoing, setUndoing] = useState(false);
  const [last, setLast] = useState<QuickRecord | null>(null);
  const lastRef = useRef<QuickRecord | null>(null);
  const remember = (r: QuickRecord | null) => { lastRef.current = r; setLast(r); };
  const [problem, setProblem] = useState<Problem | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const patchCache = (changes: Map<number, MigrationStatus>) =>
    qc.setQueriesData<AccountsResponse>({ queryKey: ["accounts"] }, (old) =>
      old ? { ...old, accounts: old.accounts.map((a) => (changes.has(a.id) ? { ...a, migration_status: changes.get(a.id)! } : a)) } : old);

  const run = async (account: Account) => {
    if (busy.current || !isUnresolved(account)) return;
    busy.current = true;
    setPendingId(account.id); setProblem(null); setInfo(null);
    const target = successorAfter(opts.queue, account.id);
    try {
      await api.patchAccount(account.id, { migration_status: "not_linked", apply_to_group: account.group_members.length > 0 });
      // the backend moves only sibling rows that still held the same status; mirror exactly that
      const steps = [{ id: account.id, previous: account.migration_status },
        ...account.group_members.filter((m) => m.migration_status === account.migration_status).map((m) => ({ id: m.id, previous: m.migration_status }))];
      patchCache(new Map(steps.map((s) => [s.id, "not_linked" as MigrationStatus])));
      remember({ name: account.service_name, steps });
      void invalidate();
      opts.onAdvance(target);
    } catch (e) {
      setProblem({ text: `${account.service_name} was not saved: ${reason(e)}. It stays open. Nothing was skipped.`, retry: () => void run(account) });
    } finally {
      busy.current = false; setPendingId(null);
    }
  };

  // One atomic request. The backend decides per row: still not linked -> restored; already restored (an interrupted earlier
  // attempt) -> fine; anything else -> a real later change, left alone. A failed request changes nothing, so retrying is safe.
  const undo = async () => {
    const record = lastRef.current;
    if (busy.current || !record) return;
    busy.current = true; setUndoing(true); setProblem(null); setInfo(null);
    try {
      const result = await api.undoStatus(record.steps.map((s) => ({ id: s.id, expect: "not_linked" as MigrationStatus, restore: s.previous })));
      const main = record.steps[0];
      const mainDone = result.restored.includes(main.id) || result.already.includes(main.id);
      patchCache(new Map(record.steps.filter((s) => result.restored.includes(s.id) || result.already.includes(s.id)).map((s) => [s.id, s.previous])));
      remember(null);
      void invalidate();
      if (mainDone) {
        setInfo(`${record.name} is back to "${STATUS_LABEL[main.previous]}".${result.conflicts.length ? " Rows you changed separately were left alone." : ""}`);
        opts.onRestore(main.id);
      } else {
        setInfo(`${record.name} was changed since, so nothing was undone.`);
      }
    } catch (e) {
      setProblem({ text: `Undo failed: ${reason(e)}. Nothing was changed; the decision stands.`, retry: () => void undo() });
    } finally {
      busy.current = false; setUndoing(false);
    }
  };

  return { run, undo, pendingId, undoing, busy: pendingId !== null || undoing, last, problem, info, dismiss: () => { setProblem(null); setInfo(null); } };
}
