import { History, LayoutDashboard, ListChecks, Mail, Menu, Moon, Settings, Smartphone, Sun, UserRoundSearch, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useHealth } from "../lib/hooks";
import { useTheme } from "../lib/theme";
import { ScanActivity } from "./ScanActivity";
import { cx } from "./ui";

const NAV = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/migration", label: "Migration", icon: ListChecks },
  { to: "/phone", label: "Phone number", icon: Smartphone },
  { to: "/accounts", label: "Accounts", icon: UserRoundSearch },
  { to: "/gmail", label: "Gmail", icon: Mail },
  { to: "/scans", label: "Scan history", icon: History },
  { to: "/settings", label: "Settings", icon: Settings },
];

function Logo() {
  return (
    <div className="flex items-center gap-2.5 px-2">
      <img src="/favicon.svg" alt="" className="size-8 rounded-lg" />
      <span className="text-lg font-semibold tracking-tight">NumberTrace</span>
    </div>
  );
}

function BackendStatus() {
  const { data, isError, isLoading } = useHealth();
  const tone = isLoading ? "bg-muted" : isError ? "bg-danger" : "bg-success";
  const label = isLoading ? "Checking backend…" : isError ? "Backend offline" : `Backend online · v${data?.version} · schema ${data?.schema_version}`;
  return (
    <div className="flex items-center gap-2 px-2 text-xs text-muted" role="status">
      <span className={cx("size-2 rounded-full", tone)} aria-hidden />
      {label}
    </div>
  );
}

function SidebarContent({ onNavigate }: { onNavigate?: () => void }) {
  const { theme, toggle } = useTheme();
  return (
    <div className="flex h-full flex-col gap-6 p-4">
      <Logo />
      <nav aria-label="Main" className="flex flex-1 flex-col gap-1">
        {NAV.map(({ to, label, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            onClick={onNavigate}
            className={({ isActive }) =>
              cx(
                "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition",
                isActive ? "bg-accent/15 text-accent" : "text-muted hover:bg-surface-2 hover:text-fg",
              )
            }
          >
            <Icon className="size-[18px]" aria-hidden />
            {label}
          </NavLink>
        ))}
      </nav>
      <div className="space-y-3 border-t border-border pt-4">
        <BackendStatus />
        <button
          onClick={toggle}
          className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm text-muted transition hover:bg-surface-2 hover:text-fg"
        >
          {theme === "dark" ? <Sun className="size-[18px]" aria-hidden /> : <Moon className="size-[18px]" aria-hidden />}
          {theme === "dark" ? "Light mode" : "Dark mode"}
        </button>
      </div>
    </div>
  );
}

export default function Layout() {
  const [open, setOpen] = useState(false);
  const { pathname } = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  useEffect(() => setOpen(false), [pathname]);
  // The app scrolls inside <main>, which the browser does not reset on navigation: start every page at the top.
  useEffect(() => {
    mainRef.current?.scrollTo?.({ top: 0 });
  }, [pathname]);

  return (
    <div className="flex h-full">
      <aside className="hidden w-64 shrink-0 border-r border-border bg-surface lg:block">
        <SidebarContent />
      </aside>

      {open && (
        <div className="fixed inset-0 z-40 lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
          <button className="absolute inset-0 bg-black/60" aria-label="Close menu" onClick={() => setOpen(false)} />
          <aside className="relative h-full w-72 max-w-[85%] border-r border-border bg-surface">
            <button className="absolute right-3 top-3 rounded-md p-1.5 text-muted hover:bg-surface-2" aria-label="Close menu" onClick={() => setOpen(false)}>
              <X className="size-5" />
            </button>
            <SidebarContent onNavigate={() => setOpen(false)} />
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-3 border-b border-border bg-surface px-4 py-3 lg:hidden">
          <button className="rounded-md p-1.5 text-muted hover:bg-surface-2" aria-label="Open menu" onClick={() => setOpen(true)}>
            <Menu className="size-5" />
          </button>
          <Logo />
        </header>
        <main ref={mainRef} className="flex-1 overflow-y-auto">
          <ScanActivity />
          <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-8 sm:py-8">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
