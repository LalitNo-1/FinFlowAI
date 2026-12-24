import { NavLink, Outlet } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/hooks/useAuth";
import { api } from "@/services/api";
import { cn, humanize } from "@/lib/utils";

const NAV = [
  { to: "/", label: "Overview", perm: "view_dashboard" },
  { to: "/alerts", label: "Alerts", perm: "view_alerts" },
  { to: "/cases", label: "Investigations", perm: "view_cases" },
  { to: "/agents", label: "Agents", perm: "view_agents" },
  { to: "/audit", label: "Audit", perm: "view_audit" },
  { to: "/policies", label: "Risk policy", perm: "view_policy" },
  { to: "/connectors", label: "Connectors", perm: "view_connectors" },
  { to: "/users", label: "Users", perm: "manage_users" },
];

export function Logo() {
  return (
    <span className="flex items-center gap-2 text-base font-bold text-ink" style={{ fontStretch: "118%" }}>
      <img src="/favicon.svg" alt="" className="h-5 w-5" />FinFlow
    </span>
  );
}

export function AppLayout() {
  const { user, logout, can } = useAuth();
  const info = useQuery({ queryKey: ["environment"], queryFn: api.health, staleTime: Infinity, enabled: can("view_connectors") });
  const controls = useQuery({ queryKey: ["controls"], queryFn: api.controls, refetchInterval: 10000, enabled: can("view_connectors") });
  const killed = controls.data?.controls.investigation_kill_switch?.enabled;
  const paused = controls.data?.controls.queue_paused?.enabled;

  return (
    <div className="flex h-full flex-col">
      {killed && <div role="status" className="bg-red-600 px-6 py-1.5 text-sm font-medium text-white">Kill switch engaged. Agents are stopped and new alerts are held.</div>}
      {paused && <div role="status" className="bg-amber-500 px-6 py-1.5 text-sm font-medium text-black">Queue paused. New alerts are waiting.</div>}
      <header className="flex shrink-0 flex-wrap items-center gap-x-8 border-b border-border px-6 lg:flex-nowrap">
        <div className="py-3"><Logo /></div>
        <nav aria-label="Main" className="order-last -mb-px flex w-full gap-5 overflow-x-auto [scrollbar-width:none] lg:order-none lg:w-auto lg:flex-1">
          {NAV.filter((n) => can(n.perm)).map((n) => (
            <NavLink key={n.to} to={n.to} end={n.to === "/"}
              className={({ isActive }) => cn("whitespace-nowrap border-b-2 py-3 text-sm",
                isActive ? "border-brand-500 font-semibold text-ink" : "border-transparent text-ink-muted hover:text-ink")}>
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="ml-auto flex items-center gap-4 py-2 text-xs">
          <div className="text-right leading-tight">
            <div className="font-medium text-ink">{user?.full_name}</div>
            <div className="text-ink-faint">{humanize(user?.role)}</div>
          </div>
          <button onClick={logout} className="text-ink-muted underline-offset-4 hover:text-ink hover:underline">Sign out</button>
        </div>
      </header>
      <main className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1680px] px-6 py-6">
          <Outlet />
          <footer className="mt-10 flex flex-wrap justify-between gap-2 text-xs text-ink-faint">
            <span>Agents investigate and recommend. Analysts decide. FinFlow cannot freeze accounts, hold payments or move money.</span>
            {info.data?.environment === "local" && <span className="text-amber-700">Local environment</span>}
          </footer>
        </div>
      </main>
    </div>
  );
}
