import { useMutation } from "@tanstack/react-query";
import { CheckCircle2, Lock, Pencil, Smartphone, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Alert, Badge, Button, Card, CardHeader, PageHeader, Skeleton } from "../components/ui";
import { api, ApiError } from "../lib/api";
import { useInvalidateData, usePhone } from "../lib/hooks";

const CALLING_CODE: Record<string, string> = {
  DE: "+49", AT: "+43", CH: "+41", NL: "+31", FR: "+33", IT: "+39", ES: "+34", PL: "+48", BE: "+32", LU: "+352",
  DK: "+45", GB: "+44", IE: "+353", US: "+1", CA: "+1",
};
const COUNTRY: Record<string, string> = {
  DE: "Germany", AT: "Austria", CH: "Switzerland", NL: "Netherlands", FR: "France", IT: "Italy", ES: "Spain", PL: "Poland",
  BE: "Belgium", LU: "Luxembourg", DK: "Denmark", GB: "United Kingdom", IE: "Ireland", US: "United States", CA: "Canada",
};

const inputCls = "w-full rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm placeholder:text-muted";

export default function Phone() {
  const { data, isLoading, isError } = usePhone();
  const invalidate = useInvalidateData();
  const [editing, setEditing] = useState(false);
  const [region, setRegion] = useState("DE");
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  // Uncontrolled inputs: the typed numbers live only in the DOM until sent, never in React state or storage.
  const oldRef = useRef<HTMLInputElement>(null);
  const newRef = useRef<HTMLInputElement>(null);

  const save = useMutation({
    mutationFn: () => api.savePhone({ old_number: oldRef.current?.value.trim() || undefined, new_number: newRef.current?.value.trim() || undefined, region }),
    onSuccess: (r) => {
      if (oldRef.current) oldRef.current.value = "";
      if (newRef.current) newRef.current.value = "";
      setEditing(false);
      setNotice(r.evidence_reset ? "Saved. Stored evidence was cleared because the old number changed, so run a new scan." : "Saved.");
      void invalidate();
    },
  });
  const remove = useMutation({
    mutationFn: api.deletePhone,
    onSuccess: () => {
      setConfirmRemove(false);
      setNotice("Phone numbers removed. Stored evidence was cleared; your account decisions were kept.");
      void invalidate();
    },
  });

  const showForm = editing || (data && !data.configured);
  const code = CALLING_CODE[region] ?? "";

  return (
    <>
      <PageHeader title="Phone number" description="Tell NumberTrace which number you are replacing, so it can tell real matches from unrelated numbers in your emails." />
      {isError && <Alert tone="danger" title="Could not load phone settings">Is the backend running?</Alert>}
      {notice && <div className="mb-4"><Alert tone="success">{notice}</Alert></div>}

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="Old phone number" action={data && <Badge tone={data.configured ? "success" : "warning"} icon={data.configured ? CheckCircle2 : undefined}>{data.configured ? "Configured" : "Not set up"}</Badge>} />
          <div className="p-5">
            {isLoading ? (
              <Skeleton className="h-16" />
            ) : !showForm && data ? (
              <div className="space-y-4">
                <div>
                  <p className="text-sm text-muted">Matching emails against</p>
                  <p className="mt-1 font-mono text-2xl tracking-wide" aria-label="Masked old phone number">{data.old_masked}</p>
                  {data.new_masked && <p className="mt-2 text-sm text-muted">Planned new number: <span className="font-mono">{data.new_masked}</span></p>}
                </div>
                {!confirmRemove ? (
                  <div className="flex flex-wrap gap-2">
                    <Button icon={Pencil} onClick={() => { setNotice(null); setEditing(true); setRegion(data.region); }}>Edit</Button>
                    <Button variant="ghost" icon={Trash2} onClick={() => setConfirmRemove(true)}>Remove</Button>
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-2 rounded-lg border border-danger/30 bg-danger/10 px-3 py-2 text-sm">
                    <span>Remove your numbers and clear stored evidence?</span>
                    <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>Remove</Button>
                    <Button variant="ghost" onClick={() => setConfirmRemove(false)}>Cancel</Button>
                  </div>
                )}
              </div>
            ) : (
              <form
                className="space-y-4"
                autoComplete="off"
                onSubmit={(e) => { e.preventDefault(); save.mutate(); }}
              >
                <div className="grid gap-4 sm:grid-cols-[12rem_1fr]">
                  <label className="block text-sm">
                    <span className="mb-1 block font-medium">Country</span>
                    <select value={region} onChange={(e) => setRegion(e.target.value)} className={inputCls}>
                      {(data?.supported_regions ?? ["DE"]).map((r) => <option key={r} value={r}>{COUNTRY[r] ?? r} ({CALLING_CODE[r]})</option>)}
                    </select>
                  </label>
                  <label className="block text-sm">
                    <span className="mb-1 block font-medium">Old number {data?.configured && <span className="font-normal text-muted">(leave empty to keep the current one)</span>}</span>
                    <input ref={oldRef} type="tel" inputMode="tel" autoComplete="off" spellCheck={false} maxLength={40}
                      placeholder={region === "DE" ? "0176 12345678 or +49 176 12345678" : `${code} …`} required={!data?.configured} className={inputCls} />
                  </label>
                </div>
                <details className="text-sm" open={!!data?.new_masked}>
                  <summary className="cursor-pointer text-muted hover:text-fg">Planned new number (optional)</summary>
                  <label className="mt-3 block">
                    <span className="sr-only">New number</span>
                    <input ref={newRef} type="tel" inputMode="tel" autoComplete="off" spellCheck={false} maxLength={40} placeholder="Optional. Not used for matching yet" className={inputCls} />
                  </label>
                </details>
                {save.isError && <Alert tone="danger">{save.error instanceof ApiError ? save.error.message : "Could not save."}</Alert>}
                <div className="flex gap-2">
                  <Button type="submit" variant="primary" icon={Smartphone} loading={save.isPending}>Save number</Button>
                  {data?.configured && <Button type="button" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>}
                </div>
              </form>
            )}
          </div>
        </Card>

        <div className="space-y-6">
          <Card>
            <CardHeader title="How it is used" />
            <ul className="space-y-2 p-5 text-sm text-muted">
              <li>• Equivalent formats are recognised: 0176…, +49176…, 0049176… and spaced variants.</li>
              <li>• Only numbers shown in an account context are compared. Footers, hotlines, codes and dates are ignored.</li>
              <li>• A different number is never treated as a match.</li>
            </ul>
          </Card>
          <Card>
            <CardHeader title="Privacy" />
            <ul className="space-y-2 p-5 text-sm text-muted">
              <li className="flex gap-2"><Lock className="mt-0.5 size-4 shrink-0" aria-hidden />Stored encrypted on this PC (Windows DPAPI), never in the database or your browser.</li>
              <li>• Shown here only in masked form and never logged or sent anywhere.</li>
            </ul>
          </Card>
          {data?.configured && <Link to="/scans" className="inline-block text-sm text-accent hover:underline">Next: run a scan →</Link>}
        </div>
      </div>
    </>
  );
}
