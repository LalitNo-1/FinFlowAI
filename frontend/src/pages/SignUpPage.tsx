import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import { AuthShell } from "@/components/AuthShell";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";

const MIN_PASSWORD = 12;

export default function SignUpPage() {
  const { user, login } = useAuth();
  const nav = useNavigate();
  const qc = useQueryClient();
  const config = useQuery({ queryKey: ["authConfig"], queryFn: api.authConfig, retry: 1 });
  const [form, setForm] = useState({ full_name: "", email: "", password: "", repeat: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);

  if (user) return <Navigate to="/" replace />;
  if (config.data?.mode === "entra") return <Navigate to="/login" replace />;
  const first = config.data?.first_account;
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (form.password.length < MIN_PASSWORD) return setError(`Use at least ${MIN_PASSWORD} characters for the password.`);
    if (form.password !== form.repeat) return setError("The two passwords do not match.");
    setBusy(true);
    setError(null);
    try {
      const { status } = await api.signup({ full_name: form.full_name.trim(), email: form.email, password: form.password });
      void qc.invalidateQueries({ queryKey: ["authConfig"] });
      if (status === "active") {
        await login(form.email, form.password);
        nav("/", { replace: true });
      } else {
        setForm({ full_name: "", email: form.email, password: "", repeat: "" });
        setSent(true);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "The account could not be created");
    } finally {
      setBusy(false);
    }
  }

  if (sent) {
    return (
      <AuthShell title="Waiting for approval" intro={`We received the request for ${form.email}.`}>
        <div role="status" className="mt-6 rounded-lg border border-border bg-surface p-5 text-sm leading-6 text-ink">
          An administrator needs to approve it and choose your role. After that, sign in with the password you just chose.
        </div>
        <Button asChild variant="outline" className="mt-6 w-full"><Link to="/login">Back to sign in</Link></Button>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Create an account" intro={first ? "This is the first account, so it will be the administrator." : "An administrator approves new accounts and chooses the role."}>
      <form onSubmit={submit} className="mt-6 space-y-4">
        <div><Label htmlFor="full_name">Full name</Label><Input id="full_name" autoComplete="name" minLength={2} maxLength={100} value={form.full_name} onChange={set("full_name")} required /></div>
        <div><Label htmlFor="email">Work email</Label><Input id="email" type="email" autoComplete="username" value={form.email} onChange={set("email")} required /></div>
        <div>
          <Label htmlFor="password">Password</Label>
          <Input id="password" type="password" autoComplete="new-password" aria-describedby="password-hint" value={form.password} onChange={set("password")} required />
          <p id="password-hint" className="mt-1 text-xs text-ink-faint">At least {MIN_PASSWORD} characters</p>
        </div>
        <div><Label htmlFor="repeat">Repeat password</Label><Input id="repeat" type="password" autoComplete="new-password" value={form.repeat} onChange={set("repeat")} required /></div>
        {error && <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>}
        <Button type="submit" className="w-full" disabled={busy}>{busy ? "Creating…" : "Create account"}</Button>
      </form>
      <p className="mt-6 text-sm text-ink-muted">Already have an account? <Link to="/login" className="font-medium text-brand-700 hover:underline">Sign in</Link></p>
    </AuthShell>
  );
}
