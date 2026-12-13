import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { FileSearch, GitMerge, Info, Lock, ShieldCheck } from "lucide-react";
import { useAuth } from "@/hooks/useAuth";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Logo } from "@/layouts/AppLayout";

// Demo accounts are only shown in local/demo builds (VITE_DEMO_MODE=true or the Vite dev server), never in
// a production bundle.
const DEMO_MODE = import.meta.env.DEV || import.meta.env.VITE_DEMO_MODE === "true";
const DEMO_PASSWORD = DEMO_MODE ? "FinFlow!Demo1" : "";
const DEMO_USERS = [
  { email: "analyst@finflow.demo", name: "Avery Analyst", role: "Analyst", desc: "Investigate, record dispositions" },
  { email: "supervisor@finflow.demo", name: "Riley Supervisor", role: "Supervisor", desc: "Assign, override, system controls" },
  { email: "auditor@finflow.demo", name: "Casey Auditor", role: "Auditor", desc: "Read-only, audit center" },
  { email: "admin@finflow.demo", name: "Morgan Admin", role: "Admin", desc: "Full access, fault injection" },
];

export default function LoginPage() {
  const { user, login } = useAuth();
  const nav = useNavigate();
  const loc = useLocation() as { state?: { from?: string } };
  const [email, setEmail] = useState(DEMO_MODE ? "analyst@finflow.demo" : "");
  const [expired] = useState(() => sessionStorage.getItem("finflow.sessionExpired") === "1");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
    <div className="flex min-h-full">
      <div className="hidden w-[46%] flex-col justify-between bg-navy-900 p-10 lg:flex">
        <Logo />
        <div className="max-w-md">
          <h1 className="text-3xl font-semibold leading-tight tracking-tight text-white">From suspicious alert to evidence-complete investigation.</h1>
          <p className="mt-3 text-sm leading-relaxed text-slate-300">
            FinFlow AI correlates risk alerts, gathers source-linked evidence and explains risk signals, so analysts spend their time deciding, not searching.
          </p>
          <ul className="mt-8 space-y-4 text-sm text-slate-200">
            {[
              [GitMerge, "Deterministic alert correlation and deduplication"],
              [FileSearch, "Every fact linked to its source system"],
              [ShieldCheck, "Policy gateway blocks adverse financial actions"],
              [Lock, "Verified writes, idempotency and a complete audit trail"],
            ].map(([Icon, text], i) => {
              const I = Icon as typeof GitMerge;
              return <li key={i} className="flex items-center gap-3"><span className="rounded-md bg-navy-700 p-1.5"><I className="h-4 w-4 text-brand-200" /></span>{text as string}</li>;
            })}
          </ul>
        </div>
        <p className="text-2xs text-slate-500">Investigation-assistance only. Human analysts retain final decision authority.</p>
      </div>

      <div className="flex flex-1 items-center justify-center bg-surface-muted p-6">
        <div className="w-full max-w-sm">
          <div className="mb-6 lg:hidden"><Logo light={false} /></div>
          <h2 className="text-xl font-semibold text-ink">Sign in</h2>
          <p className="mt-1 text-sm text-ink-muted">{DEMO_MODE ? "Use a demo account below." : "Sign in with your FinFlow account."}</p>
          {expired && <div className="mt-4 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900" role="status">Your session expired. Sign in again to continue.</div>}
          <form onSubmit={submit} className="mt-6 space-y-4">
            <div><Label htmlFor="email">Email</Label><Input id="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></div>
            <div><Label htmlFor="password">Password</Label><Input id="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></div>
            {error && <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>}
            <Button type="submit" variant="navy" className="w-full" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</Button>
          </form>

          {DEMO_MODE && <div className="mt-6 rounded-lg border border-amber-300 bg-amber-50 p-3">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-900"><Info className="h-3.5 w-3.5" />Demo authentication · synthetic data</div>
            <p className="mt-1 text-xs text-amber-900/80">Local demo accounts share the password <code className="rounded bg-white/70 px-1 font-mono">{DEMO_PASSWORD}</code>. Select a role to fill in the form.</p>
            <div className="mt-2 grid gap-1.5">
              {DEMO_USERS.map((u) => (
                <button key={u.email} type="button" onClick={() => { setEmail(u.email); setPassword(DEMO_PASSWORD); }}
                  className="flex items-center justify-between rounded-md border border-amber-200 bg-white px-2.5 py-1.5 text-left hover:border-brand-500">
                  <span><span className="block text-xs font-medium text-ink">{u.role} · {u.name}</span><span className="block text-2xs text-ink-muted">{u.desc}</span></span>
                  <span className="font-mono text-2xs text-ink-faint">{u.email.split("@")[0]}</span>
                </button>
              ))}
            </div>
          </div>}
        </div>
      </div>
    </div>
  );
}
