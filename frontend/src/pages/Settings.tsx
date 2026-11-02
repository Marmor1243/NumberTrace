import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Save, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Alert, Button, Card, CardHeader, PageHeader, Skeleton } from "../components/ui";
import { api } from "../lib/api";
import { useInvalidateData, useSettings } from "../lib/hooks";

type Confirm = null | "results" | "everything";

export default function SettingsPage() {
  const qc = useQueryClient();
  const invalidate = useInvalidateData();
  const { data, isLoading, isError } = useSettings();
  const [size, setSize] = useState(25);
  const [limit, setLimit] = useState(20000);
  const [confirm, setConfirm] = useState<Confirm>(null);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    if (data) { setSize(data.scan_sample_size); setLimit(data.message_limit); }
  }, [data]);

  const save = useMutation({ mutationFn: () => api.saveSettings({ scan_sample_size: size, message_limit: limit }), onSuccess: (s) => qc.setQueryData(["settings"], s) });
  const wipeResults = useMutation({
    mutationFn: api.deleteScanData,
    onSuccess: (r) => { setConfirm(null); setDone(`Deleted ${r.deleted_scans} scan${r.deleted_scans === 1 ? "" : "s"} and their evidence. Services you reviewed or added were kept.`); void invalidate(); },
  });
  const wipeAll = useMutation({
    mutationFn: api.deleteEverything,
    onSuccess: () => {
      setConfirm(null);
      setDone("All local data was deleted: scans, services, notes, phone numbers and the Gmail connection.");
      void qc.invalidateQueries();
    },
  });

  const unchanged = size === data?.scan_sample_size && limit === data?.message_limit;

  return (
    <>
      <PageHeader title="Settings" description="Scan limits, local data and privacy controls." />
      {isError && <Alert tone="danger" title="Could not load settings">Is the backend running?</Alert>}
      {done && <div className="mb-5"><Alert tone="success">{done}</Alert></div>}

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader title="Scan limits" description="Safety caps. Deep and historical scans can read far more than a quick scan." />
          <div className="space-y-5 p-5">
            {isLoading ? <Skeleton className="h-24" /> : (
              <>
                <label className="block text-sm">
                  <span className="font-medium">Quick scan sample: <span className="tabular-nums">{size}</span> emails</span>
                  <input type="range" min={5} max={data?.scan_max_messages ?? 50} step={5} value={size} onChange={(e) => setSize(Number(e.target.value))} className="mt-3 w-full accent-[var(--accent)]" />
                </label>
                <label className="block text-sm">
                  <span className="font-medium">Historical / deep scan cap</span>
                  <input type="number" min={100} max={200000} step={100} value={limit} onChange={(e) => setLimit(Number(e.target.value))} className="mt-2 w-40 rounded-lg border border-border bg-surface-2 px-3 py-2" />
                  <span className="mt-1 block text-xs text-muted">Maximum new emails examined per scan (100 to 200,000). Already-analysed emails don't count.</span>
                </label>
                <div className="flex items-center gap-3">
                  <Button variant="primary" icon={Save} loading={save.isPending} disabled={unchanged || limit < 100 || limit > 200000} onClick={() => save.mutate()}>Save</Button>
                  {save.isSuccess && unchanged && <span className="text-sm text-success">Saved</span>}
                </div>
              </>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="Which mail is scanned" />
          <div className="space-y-3 p-5 text-sm">
            <div><p className="font-medium">Included</p><ul className="mt-1 list-inside list-disc text-muted">{data?.coverage.included.map((c) => <li key={c}>{c}</li>)}</ul></div>
            <div><p className="font-medium">Excluded</p><ul className="mt-1 list-inside list-disc text-muted">{data?.coverage.excluded.map((c) => <li key={c}>{c}</li>)}</ul></div>
            <p className="text-xs text-muted">Archived mail is included. Even a deep scan cannot guarantee that every account is found.</p>
          </div>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader title="Local data" description="Everything NumberTrace stores stays on this PC." />
          <div className="space-y-4 p-5 text-sm">
            <p className="text-muted">Location: <span className="break-all font-mono text-xs text-fg">{data?.data_dir ?? "…"}</span></p>
            <p className="text-muted">Stored: sender domains, email subjects, dates, evidence type and masked hints, plus your statuses and notes. Never full email bodies. Phone numbers and Gmail tokens are stored encrypted, outside the database.</p>

            <div className="grid gap-4 md:grid-cols-2">
              <div className="space-y-2 rounded-lg border border-border p-4">
                <p className="font-medium">Delete scan results</p>
                <p className="text-muted">Removes scans, evidence and the scan cache. Services you reviewed, annotated or added yourself are kept.</p>
                {confirm !== "results" ? <Button variant="danger" icon={Trash2} onClick={() => { setDone(null); setConfirm("results"); }}>Delete scan results</Button> : (
                  <div className="flex flex-wrap items-center gap-2"><span>Sure?</span><Button variant="danger" loading={wipeResults.isPending} onClick={() => wipeResults.mutate()}>Yes, delete</Button><Button variant="ghost" onClick={() => setConfirm(null)}>Cancel</Button></div>
                )}
              </div>
              <div className="space-y-2 rounded-lg border border-danger/40 bg-danger/5 p-4">
                <p className="font-medium">Delete all local data</p>
                <p className="text-muted">Removes everything above plus your services, notes, phone numbers and the Gmail connection (access is revoked at Google first). This cannot be undone.</p>
                {confirm !== "everything" ? <Button variant="danger" icon={Trash2} onClick={() => { setDone(null); setConfirm("everything"); }}>Delete everything</Button> : (
                  <div className="flex flex-wrap items-center gap-2"><span>Delete ALL data?</span><Button variant="danger" loading={wipeAll.isPending} onClick={() => wipeAll.mutate()}>Yes, delete everything</Button><Button variant="ghost" onClick={() => setConfirm(null)}>Cancel</Button></div>
                )}
              </div>
            </div>
          </div>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader title="Security" />
          <dl className="grid gap-4 p-5 text-sm sm:grid-cols-2">
            <div><dt className="text-muted">Token and phone number protection</dt><dd className="mt-0.5 font-medium">{isLoading ? "…" : data?.token_protection === "windows-dpapi" ? "Windows DPAPI (bound to your Windows user)" : "File permissions only"}</dd></div>
            <div><dt className="text-muted">OAuth redirect (loopback)</dt><dd className="mt-0.5 break-all font-mono text-xs">{data?.redirect_uri ?? "…"}</dd></div>
            <div className="text-muted sm:col-span-2">The API only listens on localhost. To remove Gmail access, use “Disconnect” on the Gmail page or revoke it at myaccount.google.com/permissions.</div>
          </dl>
        </Card>
      </div>
    </>
  );
}
