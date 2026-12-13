import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Activity, Bot, Briefcase, Gauge, LogOut, Plug, ScrollText, ShieldCheck, Siren } from "lucide-react";
import { useAuth } from "@/hooks/useAuth";
import { api } from "@/services/api";
import { cn, humanize } from "@/lib/utils";

const NAV = [
  { to: "/", label: "Overview", icon: Gauge, perm: "view_dashboard" },
  { to: "/alerts", label: "Alerts", icon: Siren, perm: "view_alerts" },
  { to: "/cases", label: "Investigations", icon: Briefcase, perm: "view_cases" },
  { to: "/agents", label: "Agent Monitoring", icon: Bot, perm: "view_agents" },
  { to: "/audit", label: "Audit Center", icon: ScrollText, perm: "view_audit" },
  { to: "/connectors", label: "Connector Health", icon: Plug, perm: "view_connectors" },
];

export function Logo({ light = true }: { light?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <div className="flex h-8 w-8 items-center justify-center rounded-md bg-brand-600">
        <Activity className="h-4.5 w-4.5 text-white" strokeWidth={2.5} />
      </div>
      <div className="leading-tight">
        <div className={cn("text-[0.95rem] font-semibold tracking-tight", light ? "text-white" : "text-ink")}>FinFlow AI</div>
        <div className={cn("text-2xs", light ? "text-slate-400" : "text-ink-muted")}>Investigation Console</div>
      </div>
    </div>
  );
}

export function AppLayout() {
  const { user, logout, can } = useAuth();
  const loc = useLocation();
  const controls = useQuery({ queryKey: ["controls"], queryFn: api.controls, refetchInterval: 10000, enabled: can("view_connectors") });
  const killed = controls.data?.controls.investigation_kill_switch?.enabled;
  const paused = controls.data?.controls.queue_paused?.enabled;

  return (
    <div className="flex h-full">
      <aside className="flex w-60 shrink-0 flex-col bg-navy-900">
        <div className="px-4 py-4"><Logo /></div>
        <nav className="mt-2 flex-1 space-y-0.5 px-2">
          {NAV.filter((n) => can(n.perm)).map((n) => (
            <NavLink key={n.to} to={n.to} end={n.to === "/"}
              className={({ isActive }) => cn("flex items-center gap-2.5 rounded-md px-3 py-2 text-sm transition-colors",
                isActive ? "bg-navy-700 font-medium text-white" : "text-slate-300 hover:bg-navy-800 hover:text-white")}>
              <n.icon className="h-4 w-4" />{n.label}
            </NavLink>
          ))}
        </nav>
        <div className="mx-3 mb-3 rounded-md border border-navy-700 bg-navy-950/40 p-3 text-2xs leading-relaxed text-slate-400">
          <div className="mb-1 flex items-center gap-1.5 font-semibold uppercase tracking-wider text-slate-300"><ShieldCheck className="h-3.5 w-3.5" /> Human-in-the-loop</div>
          AI investigates and recommends. Analysts decide. No account freezes, holds or money movement.
        </div>
        <div className="border-t border-navy-700 px-3 py-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-full bg-navy-700 text-xs font-semibold text-white">
              {user?.full_name.split(" ").map((p) => p[0]).join("").slice(0, 2)}
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm text-white">{user?.full_name}</div>
              <div className="text-2xs uppercase tracking-wider text-slate-400">{humanize(user?.role)}</div>
            </div>
            <button onClick={logout} className="rounded p-1.5 text-slate-400 hover:bg-navy-800 hover:text-white" title="Sign out" aria-label="Sign out">
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-border bg-white px-6">
          <div className="text-xs text-ink-muted">
            <span className="font-medium text-ink">FinFlow AI</span>
            <span className="mx-1.5 text-ink-faint">/</span>
            {NAV.find((n) => (n.to === "/" ? loc.pathname === "/" : loc.pathname.startsWith(n.to)))?.label ?? "Console"}
          </div>
          <div className="flex items-center gap-3 text-2xs font-semibold uppercase tracking-wider">
            {killed && <span className="rounded bg-red-600 px-2 py-1 text-white">Kill switch engaged</span>}
            {paused && <span className="rounded bg-amber-500 px-2 py-1 text-white">Queue paused</span>}
            <span className="rounded border border-amber-300 bg-amber-50 px-2 py-1 text-amber-800">Synthetic data · Local</span>
          </div>
        </header>
        <main className="flex-1 overflow-y-auto px-6 py-5"><Outlet /></main>
      </div>
    </div>
  );
}
