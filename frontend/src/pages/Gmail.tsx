import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, ExternalLink, Lock, Mail, PlugZap, Unplug } from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ScanButton } from "../components/ScanButton";
import { Alert, Badge, Button, Card, CardHeader, PageHeader, Skeleton } from "../components/ui";
import { api, ApiError } from "../lib/api";
import { describeError, formatDateTime } from "../lib/format";
import { useGmailStatus } from "../lib/hooks";
import type { VerifyResult } from "../lib/types";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 py-3 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="min-w-0 break-words text-sm font-medium">{children}</dd>
    </div>
  );
}

export default function Gmail() {
  const qc = useQueryClient();
  const { data: status, isLoading, isError } = useGmailStatus();
  const [params, setParams] = useSearchParams();
  const [banner, setBanner] = useState<{ ok: boolean; text: string } | null>(null);
  const [verify, setVerify] = useState<VerifyResult | null>(null);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const [disconnectInfo, setDisconnectInfo] = useState<{ revoked: boolean } | null>(null);

  // Result of the Google redirect (?connect=success|error&reason=…). Shown once, then removed from the URL.
  useEffect(() => {
    const result = params.get("connect");
    if (!result) return;
    setBanner(result === "success" ? { ok: true, text: "Gmail connected." } : { ok: false, text: describeError(params.get("reason") ?? "") });
    setParams({}, { replace: true });
    qc.invalidateQueries({ queryKey: ["gmail-status"] });
  }, [params, setParams, qc]);

  const connect = useMutation({
    mutationFn: api.gmailAuthorize,
    onSuccess: ({ authorization_url }) => {
      window.location.href = authorization_url; // hand over to Google's own consent screen
    },
  });
  const check = useMutation({ mutationFn: api.gmailVerify, onSuccess: setVerify });
  const disconnect = useMutation({
    mutationFn: api.gmailDisconnect,
    onSuccess: (r) => {
      setConfirmDisconnect(false);
      setVerify(null);
      setDisconnectInfo({ revoked: r.revoked_at_google });
      qc.invalidateQueries({ queryKey: ["gmail-status"] });
    },
  });

  const connected = status?.connected;
  const err = (e: unknown) => (e instanceof ApiError ? (e.code === "backend_unreachable" ? describeError(e.code) : e.message) : "Unexpected error");

  return (
    <>
      <PageHeader title="Gmail connection" description="NumberTrace connects to Gmail with Google's official OAuth sign-in and read-only access." />

      <div className="space-y-4">
        {banner && <Alert tone={banner.ok ? "success" : "danger"} title={banner.ok ? undefined : "Could not connect Gmail"}>{banner.text}</Alert>}
        {disconnectInfo && (
          <Alert tone="success" title="Gmail disconnected">
            Local tokens were deleted. {disconnectInfo.revoked ? "Google confirmed the access was revoked." : "We could not confirm revocation with Google, so please also remove access in your Google Account (see below)."}
          </Alert>
        )}
        {(isError || connect.isError) && <Alert tone="danger" title="Problem">{err(connect.error) !== "Unexpected error" ? err(connect.error) : "Cannot reach the backend. Is it running?"}</Alert>}
        {status?.needs_reauth && <Alert tone="warning" title="Reconnect required">Google no longer accepts the stored access (it expired or was revoked). Connect again to continue.</Alert>}
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="Connection" action={isLoading ? undefined : <Badge tone={connected ? "success" : "neutral"} icon={connected ? CheckCircle2 : Unplug}>{connected ? "Connected" : "Not connected"}</Badge>} />
          <div className="p-5">
            {isLoading ? (
              <div className="space-y-3"><Skeleton className="h-6" /><Skeleton className="h-6" /><Skeleton className="h-10 w-40" /></div>
            ) : !status ? null : !status.oauth_configured ? (
              <div className="space-y-4">
                <Alert tone="warning" title="Google OAuth client not configured">
                  {status.config_error?.message} Follow the “Google Cloud setup” section of the README, save the downloaded JSON as <code className="rounded bg-surface-2 px-1">backend/secrets/client_secret.json</code>, then reload this page.
                </Alert>
                <p className="text-sm text-muted">Redirect URI to register: <code className="rounded bg-surface-2 px-1 break-all">{status.redirect_uri}</code></p>
              </div>
            ) : connected ? (
              <>
                <dl className="divide-y divide-border">
                  <Row label="Google account">{status.email}</Row>
                  <Row label="Connected since">{formatDateTime(status.connected_at)}</Row>
                  <Row label="Permission">Gmail read-only <span className="text-muted">(cannot send, delete or change email)</span></Row>
                  <Row label="Token storage"><span className="inline-flex items-center gap-1.5"><Lock className="size-3.5" aria-hidden />{status.token_protection === "windows-dpapi" ? "Encrypted with Windows (DPAPI)" : "Local file, owner-only permissions"}</span></Row>
                </dl>
                {verify && (
                  <div className="mt-4">
                    {verify.ok ? <Alert tone="success" title="Gmail API is reachable">Signed in as {verify.email}{verify.messages_total != null && ` · ${verify.messages_total.toLocaleString()} messages in mailbox`}.</Alert>
                      : <Alert tone="danger" title="Gmail API check failed">{describeError(verify.code)}</Alert>}
                  </div>
                )}
                <div className="mt-5 flex flex-wrap gap-2">
                  <Button icon={PlugZap} loading={check.isPending} onClick={() => check.mutate()}>Verify Gmail API</Button>
                  <ScanButton />
                  {!confirmDisconnect ? (
                    <Button variant="ghost" icon={Unplug} onClick={() => setConfirmDisconnect(true)}>Disconnect</Button>
                  ) : (
                    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-danger/30 bg-danger/10 px-3 py-1.5 text-sm">
                      <span>Delete local tokens and revoke access?</span>
                      <Button variant="danger" loading={disconnect.isPending} onClick={() => disconnect.mutate()}>Disconnect</Button>
                      <Button variant="ghost" onClick={() => setConfirmDisconnect(false)}>Cancel</Button>
                    </div>
                  )}
                </div>
              </>
            ) : (
              <div className="flex flex-col items-start gap-4">
                <p className="text-sm text-muted">You'll be sent to Google to sign in and approve read-only access. NumberTrace never sees your Google password.</p>
                <Button variant="primary" icon={Mail} loading={connect.isPending} onClick={() => connect.mutate()}>{status.needs_reauth ? "Reconnect Gmail" : "Connect Gmail"}</Button>
              </div>
            )}
          </div>
        </Card>

        <div className="space-y-6">
          <Card>
            <CardHeader title="Privacy" />
            <ul className="space-y-2 p-5 text-sm text-muted">
              <li>• Emails are analysed locally on this PC.</li>
              <li>• Nothing is sent to AI or other external services.</li>
              <li>• Full email bodies are never stored — only sender domain, subject, date and a masked hint (last 2 digits).</li>
              <li>• Tokens never reach this web page.</li>
            </ul>
          </Card>
          <Card>
            <CardHeader title="Revoking access" />
            <div className="space-y-3 p-5 text-sm text-muted">
              <p>“Disconnect” deletes the local tokens and asks Google to revoke them. You can always revoke NumberTrace yourself in your Google Account too:</p>
              <a href="https://myaccount.google.com/permissions" target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1.5 text-accent hover:underline">
                Google Account → Third-party access <ExternalLink className="size-3.5" aria-hidden />
              </a>
            </div>
          </Card>
        </div>
      </div>
    </>
  );
}
