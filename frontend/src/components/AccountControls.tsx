import { useMutation } from "@tanstack/react-query";
import { UserCheck } from "lucide-react";
import { api } from "../lib/api";
import { useInvalidateData } from "../lib/hooks";
import { SOURCE_LABEL } from "../lib/migration";
import type { Account } from "../lib/types";
import { ImportanceBadge } from "./EvidenceBadge";
import { PriorityEditor } from "./PriorityEditor";
import { Button } from "./ui";

/**
 * Your own say over an account: priority override ("important" / "unimportant" / automatic) and "this is my account".
 * These are stored locally and never overwritten by scans, re-analysis or classifier upgrades.
 */
export function AccountControls({ account }: { account: Account }) {
  const invalidate = useInvalidateData();
  const patch = useMutation({
    mutationFn: (p: { confirmed?: boolean }) => api.patchAccount(account.id, p),
    onSuccess: () => invalidate(),
  });
  const busy = patch.isPending;
  const undecided = account.account_evidence === "none" || account.account_evidence === "marketing_only";
  return (
    <div className="space-y-2 rounded-lg border border-border bg-surface p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <ImportanceBadge importance={account.importance} />
        <span className="text-xs text-muted">
          {account.importance_source === "user" ? "Set by you (manual)" : `Automatic · ${SOURCE_LABEL[account.importance_source]}`}
          {account.category_label ? ` · ${account.category_label}` : ""}
        </span>
      </div>
      <p className="text-muted">{account.importance_reason}</p>
      <div className="flex flex-wrap items-center gap-2">
        <PriorityEditor account={account} />
        <Button
          variant={account.confirmed ? "secondary" : undecided ? "primary" : "secondary"}
          icon={UserCheck}
          disabled={busy}
          onClick={() => patch.mutate({ confirmed: !account.confirmed })}
          title="Tell NumberTrace you really have an account here. Confirmed accounts always belong to your migration queue."
        >
          {account.confirmed ? "Confirmed as my account (undo)" : "This is my account"}
        </Button>
      </div>
      {patch.isError && <p role="alert" className="text-danger">Could not save. Is the backend running?</p>}
    </div>
  );
}
