import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";

// Demo accounts are only shown in local/demo builds (VITE_DEMO_MODE=true), never in
// a production bundle.
const DEMO_MODE = import.meta.env.VITE_DEMO_MODE === "true";
const DEMO_PASSWORD = DEMO_MODE ? "FinFlow!Demo1" : "";
const DEMO_USERS = [
  { email: "analyst@finflow.demo", name: "Avery Analyst", role: "Analyst", desc: "Investigate, record dispositions" },
  { email: "supervisor@finflow.demo", name: "Riley Supervisor", role: "Supervisor", desc: "Assign, override, system controls" },
  { email: "auditor@finflow.demo", name: "Casey Auditor", role: "Auditor", desc: "Read-only, audit center" },
  { email: "admin@finflow.demo", name: "Morgan Admin", role: "Admin", desc: "Full access, fault injection" },
];

export default function LoginPage() {
  const { user, login, loginWithSsoCode } = useAuth();
  const config = useQuery({ queryKey: ["authConfig"], queryFn: api.authConfig, staleTime: Infinity, retry: 1 });
  const sso = config.data?.mode === "entra";
  const demo = DEMO_MODE && !sso;
  const nav = useNavigate();
  const loc = useLocation() as { state?: { from?: string } };
  const [email, setEmail] = useState(DEMO_MODE ? "analyst@finflow.demo" : "");
  const [expired] = useState(() => sessionStorage.getItem("finflow.sessionExpired") === "1");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Back from Microsoft: the address carries a one-minute, single-use code (or a reason), never the session token.
  const handled = useRef(false);
  useEffect(() => {
    if (handled.current) return;
    const frag = new URLSearchParams(window.location.hash.slice(1));
    const code = frag.get("sso");
    const problem = frag.get("sso_error");
    if (!code && !problem) return;
    handled.current = true;
    window.history.replaceState(window.history.state, "", window.location.pathname);
    if (problem) {
      setError(problem === "not_linked" ? "Your organisation account is not set up in FinFlow. Ask an administrator to add you." : "Sign-in did not complete. Try again.");
      return;
    }
    setBusy(true);
    loginWithSsoCode(code!).catch((e) => setError(e instanceof Error ? e.message : "Sign-in failed")).finally(() => setBusy(false));
  }, [loginWithSsoCode]);

  if (user) return <Navigate to={loc.state?.from ?? "/"} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(email, password);
      nav(loc.state?.from ?? "/", { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-full flex-col-reverse justify-end lg:flex-row lg:justify-start">
      <div className="flex w-full items-center p-6 sm:p-12 lg:w-[480px] lg:shrink-0">
        <div className="w-full max-w-sm">
          <h1 className="text-3xl font-semibold text-ink">Sign in</h1>
          <p className="mt-1 text-sm text-ink-muted">{sso ? "Use your organisation account." : demo ? "Use a demo account below." : "Sign in with your FinFlow account."}</p>
          {expired && <div className="mt-4 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900" role="status">Your session expired. Sign in again to continue.</div>}
          {sso ? (
            <div className="mt-6 space-y-4">
              {error && <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700" role="alert">{error}</div>}
              <Button className="w-full" disabled={busy} onClick={() => window.location.assign(api.ssoStartUrl)}>{busy ? "Signing in…" : "Sign in with Microsoft"}</Button>
            </div>
          ) : <form onSubmit={submit} className="mt-6 space-y-4">
            <div><Label htmlFor="email">Email</Label><Input id="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></div>
            <div><Label htmlFor="password">Password</Label><Input id="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></div>
            {error && <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>}
            <Button type="submit" className="w-full" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</Button>
          </form>}

          {demo && <div className="mt-8">
            <h2 className="text-sm font-semibold text-ink">Demo accounts</h2>
            <p className="mt-1 text-xs text-ink-muted">Synthetic data only. Pick a role to fill in the form. The password is <code className="font-mono text-ink">{DEMO_PASSWORD}</code></p>
            <div className="mt-3 divide-y divide-border border-y border-border">
              {DEMO_USERS.map((u) => (
                <button key={u.email} type="button" aria-pressed={email === u.email} onClick={() => { setEmail(u.email); setPassword(DEMO_PASSWORD); }}
                  className="flex w-full items-baseline justify-between gap-4 py-2.5 text-left hover:bg-surface">
                  <span className="text-sm font-medium text-ink">{u.role}</span><span className="text-xs text-ink-muted">{u.desc}</span>
                </button>
              ))}
            </div>
          </div>}
        </div>
      </div>
      <div className="flex flex-1 flex-col justify-between bg-brand-600 p-6 text-white sm:p-12">
        <p className="text-sm font-medium">Fraud investigation console</p>
        <div className="mt-10">
          <p className="text-6xl font-extrabold leading-none tracking-tight sm:text-8xl xl:text-9xl" style={{ fontStretch: "125%" }}>FinFlow</p>
          <p className="mt-6 hidden max-w-md text-lg leading-snug sm:block">Agents gather the evidence and show where each fact came from. You decide what happened.</p>
        </div>
      </div>
    </div>
  );
}
