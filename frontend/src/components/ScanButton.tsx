import { Loader2, Play } from "lucide-react";
import { Link } from "react-router-dom";
import { useGmailStatus, useScans } from "../lib/hooks";
import { cx } from "./ui";

/** Takes the user to the scan launcher (modes and period are chosen there). */
export function ScanButton({ variant = "primary", label = "Start a scan" }: { variant?: "primary" | "secondary"; label?: string }) {
  const { data: gmail } = useGmailStatus();
  const { data: scans } = useScans();
  const running = scans?.some((s) => s.status === "running") ?? false;
  const disabled = !gmail?.connected;
  return (
    <Link
      to="/scans"
      aria-disabled={disabled}
      tabIndex={disabled ? -1 : undefined}
      title={disabled ? "Connect Gmail first" : undefined}
      className={cx(
        "inline-flex items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition",
        variant === "primary" ? "bg-accent text-accent-fg hover:opacity-90" : "border border-border bg-surface-2 hover:border-muted/60",
        disabled && "pointer-events-none opacity-50",
      )}
    >
      {running ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
      {running ? "Scan running…" : label}
    </Link>
  );
}
