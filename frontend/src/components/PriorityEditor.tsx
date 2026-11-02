import { useMutation } from "@tanstack/react-query";
import { Check, RotateCcw, SlidersHorizontal } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError } from "../lib/api";
import { useInvalidateData } from "../lib/hooks";
import { IMPORTANCE_LABEL, SOURCE_LABEL } from "../lib/migration";
import type { Account, Importance } from "../lib/types";
import { ImportanceBadge } from "./EvidenceBadge";
import { Button, cx } from "./ui";

/** Ascending, left to right on the slider. */
export const PRIORITY_LEVELS: Importance[] = ["low", "medium", "high", "critical"];
type Draft = Importance | "auto";

const MEANING: Record<Importance, string> = {
  low: "Check this last. Fine to leave until the end, or skip if you no longer use it.",
  medium: "Worth updating, but nothing breaks quickly if it waits a while.",
  high: "Update soon. You would likely miss important codes or notices otherwise.",
  critical: "Update first. A wrong number here can lock you out or block banking, email or recovery.",
};
const TEXT = { critical: "text-danger", high: "text-warning", medium: "text-info", low: "text-muted" } as const;
const ACCENT = { critical: "accent-danger", high: "accent-warning", medium: "accent-info", low: "accent-muted" } as const;

/**
 * "Change priority": a compact popover with a four-position slider. Nothing is saved until "Save priority"; closing it
 * (Cancel, Escape, a click outside) discards the draft. The shown state only changes after the backend confirmed the save.
 * One component for the Migration wizard and the Accounts page. Priority is separate from migration status and from the
 * relevance of an email's evidence.
 */
export function PriorityEditor({ account }: { account: Account }) {
  const invalidate = useInvalidateData();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<Draft>("auto");
  const [applyToGroup, setApplyToGroup] = useState(true);
  const [above, setAbove] = useState(false);
  const [shiftX, setShiftX] = useState(0);
  const dialog = useRef<HTMLDivElement>(null);
  const [saved, setSaved] = useState<{ skipped: string[] } | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const trigger = () => root.current?.querySelector<HTMLButtonElement>('[data-testid="change-priority"]') ?? null;
  const slider = useRef<HTMLInputElement>(null);
  const id = useId();

  const current: Draft = account.importance_override ?? "auto";
  const autoLevel: Importance = account.automatic_importance ?? account.importance;
  const shown: Importance = draft === "auto" ? autoLevel : draft;
  const grouped = account.group_members.length > 0;
  const dirty = draft !== current;
  const siblings = account.group_members.map((m) => m.domain).join(", ");

  const save = useMutation({
    mutationFn: () => api.patchAccount(account.id, { importance: draft, apply_to_group: grouped && applyToGroup }),
    onSuccess: async (result) => {
      // A new priority can reorder the queue / list above this control. Keep what the user is looking at where it is.
      const before = root.current?.getBoundingClientRect().top;
      await invalidate();
      await new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));
      const after = root.current?.getBoundingClientRect().top;
      if (before !== undefined && after !== undefined && Math.abs(after - before) > 1) {
        const scroller = root.current?.closest("main");
        if (scroller) scroller.scrollTop += after - before;
        else window.scrollBy(0, after - before);
      }
      setSaved({ skipped: (result.group_skipped ?? []).map((s) => `${s.domain} keeps its own priority (${IMPORTANCE_LABEL[s.importance ?? "medium"]})`) });
      setOpen(false);
    },
  });

  const close = (restoreFocus = false) => {
    if (save.isPending) return; // a request in flight finishes first
    setOpen(false);
    save.reset();
    if (restoreFocus) trigger()?.focus();
  };

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); close(true); } };
    const onOutside = (e: Event) => { if (root.current && !root.current.contains(e.target as Node)) close(); };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onOutside);
    document.addEventListener("touchstart", onOutside);
    slider.current?.focus({ preventScroll: true });
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onOutside);
      document.removeEventListener("touchstart", onOutside);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, save.isPending]);

  // Keep the popover inside the screen on narrow viewports: nudge it sideways when the trigger sits near an edge.
  useLayoutEffect(() => {
    if (!open || !dialog.current) return;
    const place = () => {
      const el = dialog.current;
      if (!el) return;
      el.style.transform = "";
      const r = el.getBoundingClientRect();
      const margin = 8;
      const dx = r.right > window.innerWidth - margin ? window.innerWidth - margin - r.right : r.left < margin ? margin - r.left : 0;
      setShiftX(dx);
    };
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [open]);

  useEffect(() => { if (!saved) return; const t = setTimeout(() => setSaved(null), 6000); return () => clearTimeout(t); }, [saved]);

  const openEditor = () => {
    setDraft(current);
    setApplyToGroup(true);
    setSaved(null);
    save.reset();
    const r = trigger()?.getBoundingClientRect();
    setAbove(!!r && window.innerHeight - r.bottom < 380 && r.top > 380); // open upwards only when there is no room below
    setOpen(true);
  };

  const manual = account.importance_override !== null && account.importance_override !== undefined;
  return (
    <div ref={root} className="relative inline-block" data-testid="priority-editor">
      <Button type="button" icon={SlidersHorizontal} aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? id : undefined}
        onClick={() => (open ? close() : openEditor())} data-testid="change-priority">
        Change priority
      </Button>

      {saved && (
        <p role="status" className="mt-1.5 text-xs text-success" data-testid="priority-saved">
          <Check className="mr-1 inline size-3" aria-hidden />Priority saved.{saved.skipped.length > 0 && <span className="text-muted"> {saved.skipped.join("; ")}.</span>}
        </p>
      )}

      {open && (
        <div ref={dialog} id={id} role="dialog" style={shiftX ? { transform: `translateX(${shiftX}px)` } : undefined} aria-label={`Change priority for ${account.service_name}`} data-testid="priority-popover"
          className={cx("absolute left-0 z-30 w-[min(22rem,calc(100vw-3rem))] rounded-xl border border-border bg-surface p-4 shadow-xl", above ? "bottom-full mb-2" : "top-full mt-2")}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <ImportanceBadge importance={shown} />
            <span className="text-xs font-medium text-muted" data-testid="priority-mode">
              {draft === "auto" ? `Automatic · ${SOURCE_LABEL[account.importance_source === "user" ? "rule" : account.importance_source]}` : "Set by you"}
            </span>
          </div>

          <div className="mt-4">
            <input ref={slider} type="range" min={0} max={PRIORITY_LEVELS.length - 1} step={1} value={PRIORITY_LEVELS.indexOf(shown)}
              onChange={(e) => setDraft(PRIORITY_LEVELS[Number(e.target.value)])}
              aria-label="Priority level" aria-valuetext={`${IMPORTANCE_LABEL[shown]} priority${draft === "auto" ? ", automatic" : ", set by you"}`}
              className={cx("h-8 w-full cursor-pointer touch-pan-y", ACCENT[shown])} data-testid="priority-slider" />
            <div className="mt-1 grid grid-cols-4 text-center text-xs" aria-hidden>
              {PRIORITY_LEVELS.map((l) => (
                <button key={l} type="button" tabIndex={-1} onClick={() => setDraft(l)} data-testid={`level-${l}`}
                  className={cx("rounded px-1 py-1 transition hover:bg-surface-2", l === shown ? cx("font-semibold", TEXT[l]) : "text-muted")}>
                  {IMPORTANCE_LABEL[l]}
                </button>
              ))}
            </div>
          </div>

          <p className="mt-3 text-sm" data-testid="priority-meaning" aria-live="polite">{MEANING[shown]}</p>
          <p className="mt-2 text-xs text-muted" data-testid="priority-explainer">
            {draft === "auto"
              ? `Automatic: ${account.automatic_reason ?? account.importance_reason}`
              : manual && draft === account.importance_override
                ? "Your current decision. Scans and re-analysis never change it."
                : `NumberTrace would calculate ${IMPORTANCE_LABEL[autoLevel]} here. Your choice replaces that until you reset it.`}
          </p>

          {grouped && (
            <label className="mt-3 flex items-start gap-2 text-xs">
              <input type="checkbox" checked={applyToGroup} onChange={(e) => setApplyToGroup(e.target.checked)} className="mt-0.5" />
              <span>Also apply to this vendor's other {account.group_members.length === 1 ? "row" : "rows"} ({siblings}) that still have the same priority setting. A row you decided separately is never overwritten.</span>
            </label>
          )}

          {save.isError && (
            <p role="alert" className="mt-3 text-xs text-danger" data-testid="priority-error">
              {save.error instanceof ApiError ? save.error.message : "Could not save. Is the backend running?"} Your priority was not changed.
            </p>
          )}

          <div className="mt-4 flex flex-wrap items-center gap-2">
            <Button type="button" variant="primary" loading={save.isPending} disabled={!dirty} onClick={() => save.mutate()}>Save priority</Button>
            <Button type="button" variant="ghost" disabled={save.isPending} onClick={() => close(true)}>Cancel</Button>
            <Button type="button" variant="ghost" icon={RotateCcw} className="ml-auto" disabled={save.isPending || draft === "auto"} onClick={() => setDraft("auto")}>
              Reset to automatic
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
