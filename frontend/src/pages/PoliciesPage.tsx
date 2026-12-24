import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Plus, Trash2 } from "lucide-react";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import { PageHeader } from "@/components/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input, Label, Textarea } from "@/components/ui/input";
import { ErrorNote, Skeleton } from "@/components/ui/misc";
import { cn, dateTime, humanize } from "@/lib/utils";
import type { PolicyReference, RiskParameters, RiskPolicyVersion } from "@/types/api";

type NumberField = "velocity_min_count" | "velocity_window_minutes" | "new_device_hours" | "shared_device_accounts" | "amount_multiplier"
  | "amount_floor" | "min_history" | "alert_threshold" | "medium_from" | "high_from" | "critical_from";
const FIELDS: { key: NumberField; label: string; step?: string }[] = [
  { key: "velocity_min_count", label: "Payments that make a burst" },
  { key: "velocity_window_minutes", label: "Burst window (minutes)" },
  { key: "new_device_hours", label: "Device counts as new for (hours)" },
  { key: "shared_device_accounts", label: "Accounts that make a device shared" },
  { key: "amount_multiplier", label: "Unusual amount: times the median", step: "0.1" },
  { key: "amount_floor", label: "Unusual amount: minimum", step: "0.01" },
  { key: "min_history", label: "Earlier payments needed to judge an amount" },
  { key: "alert_threshold", label: "Points needed to raise an alert" },
  { key: "medium_from", label: "Medium risk from score" },
  { key: "high_from", label: "High risk from score" },
  { key: "critical_from", label: "Critical risk from score" },
];
const TONE = { PUBLISHED: "green", DRAFT: "amber", RETIRED: "neutral", DISCARDED: "neutral" } as const;

function Changes({ from, to }: { from: RiskParameters; to: RiskParameters }) {
  const rows = [
    ...FIELDS.filter((f) => Number(from[f.key]) !== Number(to[f.key])).map((f) => ({ label: f.label, a: from[f.key], b: to[f.key] })),
    ...Object.keys(to.weights).filter((k) => from.weights[k] !== to.weights[k]).map((k) => ({ label: `Weight: ${humanize(k)}`, a: from.weights[k], b: to.weights[k] })),
    ...Object.keys(to.alert_points).filter((k) => from.alert_points[k] !== to.alert_points[k]).map((k) => ({ label: `Alert points: ${humanize(k)}`, a: from.alert_points[k], b: to.alert_points[k] })),
    ...(JSON.stringify(from.high_risk_mccs) !== JSON.stringify(to.high_risk_mccs) ? [{ label: "Higher-risk merchant categories", a: Object.keys(from.high_risk_mccs).join(", "), b: Object.keys(to.high_risk_mccs).join(", ") }] : []),
    ...(from.currency !== to.currency ? [{ label: "Currency", a: from.currency, b: to.currency }] : []),
  ];
  if (!rows.length) return <p className="text-sm text-ink-muted">Same thresholds as the version in use.</p>;
  return (
    <ul className="space-y-1 text-sm">
      {rows.map((r) => <li key={r.label} className="flex flex-wrap justify-between gap-2"><span className="text-ink-muted">{r.label}</span><span className="tabular"><span className="text-ink-faint line-through">{r.a}</span> <b>{r.b}</b></span></li>)}
    </ul>
  );
}

function References({ items }: { items: PolicyReference[] }) {
  if (!items.length) return <p className="text-sm text-ink-muted">No references recorded.</p>;
  return (
    <ul className="space-y-2">
      {items.map((r, i) => (
        <li key={i} className="rounded-md border border-border p-2.5 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium text-ink">{r.title}{r.clause && <span className="font-normal text-ink-muted"> · {r.clause}</span>}</span>
            <Badge tone={r.compliance_reviewed ? "green" : "amber"}>{r.compliance_reviewed ? "Reviewed by compliance" : "Not reviewed"}</Badge>
          </div>
          {r.summary && <p className="mt-1 text-xs text-ink-muted">{r.summary}</p>}
          {r.url && <a href={r.url} target="_blank" rel="noopener noreferrer" className="mt-1 inline-flex items-center gap-1 text-xs text-brand-700 hover:underline">Open source<ExternalLink className="h-3 w-3" /></a>}
        </li>
      ))}
    </ul>
  );
}

function Editor({ base, editing, onDone }: { base: RiskPolicyVersion; editing: RiskPolicyVersion | null; onDone: () => void }) {
  const qc = useQueryClient();
  const start = editing ?? base;
  const [p, setP] = useState<RiskParameters>(start.parameters);
  const [refs, setRefs] = useState<PolicyReference[]>(start.references);
  const [note, setNote] = useState(editing?.change_note ?? "");
  const save = useMutation({
    mutationFn: () => {
      const body = { parameters: p, references: refs.map((r) => ({ ...r, url: r.url || null, clause: r.clause || null, summary: r.summary || null })), change_note: note };
      return editing?.id ? api.editPolicy(editing.id, body) : api.createPolicy(body);
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["policies"] }); onDone(); },
  });
  const setRef = (i: number, patch: Partial<PolicyReference>) => setRefs(refs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  return (
    <Card>
      <CardHeader><div><CardTitle>{editing ? `Edit ${editing.version}` : "New draft"}</CardTitle><CardDescription>Nothing changes until a different person publishes it.</CardDescription></div></CardHeader>
      <CardContent>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {FIELDS.map((f) => (
              <div key={f.key}><Label htmlFor={f.key}>{f.label}</Label>
                <Input id={f.key} type="number" min={0} step={f.step ?? "1"} required value={p[f.key]} onChange={(e) => setP({ ...p, [f.key]: e.target.value })} /></div>
            ))}
          </div>
          <fieldset><legend className="mb-2 text-sm font-medium text-ink">Points each finding adds to the risk score</legend>
            <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
              {Object.entries(p.weights).map(([k, v]) => (
                <div key={k}><Label htmlFor={`w-${k}`}>{humanize(k)}</Label>
                  <Input id={`w-${k}`} type="number" min={0} max={100} required value={v} onChange={(e) => setP({ ...p, weights: { ...p.weights, [k]: Number(e.target.value) } })} /></div>
              ))}
            </div></fieldset>
          <div className="space-y-2">
            <div className="text-sm font-medium text-ink">References</div>
            {refs.map((r, i) => (
              <div key={i} className="grid gap-2 rounded-md border border-border p-2.5 sm:grid-cols-[2fr_1fr_2fr_auto]">
                <Input aria-label="Reference title" placeholder="Title" required minLength={3} value={r.title} onChange={(e) => setRef(i, { title: e.target.value })} />
                <Input aria-label="Clause" placeholder="Clause" value={r.clause ?? ""} onChange={(e) => setRef(i, { clause: e.target.value })} />
                <Input aria-label="Link" placeholder="https://…" type="url" value={r.url ?? ""} onChange={(e) => setRef(i, { url: e.target.value })} />
                <Button type="button" variant="outline" size="sm" aria-label="Remove reference" onClick={() => setRefs(refs.filter((_, j) => j !== i))}><Trash2 /></Button>
                <label className="flex items-center gap-2 text-xs text-ink-muted sm:col-span-4"><input type="checkbox" checked={r.compliance_reviewed} onChange={(e) => setRef(i, { compliance_reviewed: e.target.checked })} />Compliance has checked this reference is current and applies</label>
              </div>
            ))}
            <Button type="button" variant="outline" size="sm" onClick={() => setRefs([...refs, { title: "", clause: null, url: null, summary: null, applies_to: [], compliance_reviewed: false }])}><Plus />Add reference</Button>
          </div>
          <div><Label htmlFor="change-note">What changed and why</Label><Textarea id="change-note" required minLength={5} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} /></div>
          {save.error && <ErrorNote error={save.error} />}
          <div className="flex gap-2"><Button type="submit" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save draft"}</Button><Button type="button" variant="outline" onClick={onDone}>Cancel</Button></div>
        </form>
      </CardContent>
    </Card>
  );
}

export default function PoliciesPage() {
  const qc = useQueryClient();
  const { user, can } = useAuth();
  const q = useQuery({ queryKey: ["policies"], queryFn: api.policies });
  const [edit, setEdit] = useState<RiskPolicyVersion | "new" | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const act = useMutation({ mutationFn: ({ id, action }: { id: string; action: "publish" | "discard" }) => api.policyAction(id, action), onSuccess: () => qc.invalidateQueries({ queryKey: ["policies"] }) });
  const manage = can("manage_policy");
  if (q.isLoading) return <Skeleton className="h-96" />;
  if (q.error || !q.data) return <ErrorNote error={q.error} />;
  const active = q.data.find((v) => v.status === "PUBLISHED")!;
  const shown = q.data.find((v) => v.version === selected) ?? active;
  const own = shown.author_id === user?.id;

  return (
    <div>
      <PageHeader title="Risk policy" description="Thresholds the deterministic rules use to raise alerts and score risk. Every analysis records the version it used. Prohibited financial actions are fixed in code and cannot be changed here."
        actions={manage && !edit && <Button onClick={() => setEdit("new")}><Plus />New draft</Button>} />
      {edit ? <Editor base={active} editing={edit === "new" ? null : edit} onDone={() => setEdit(null)} /> : (
        <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
          <Card>
            <CardHeader><CardTitle>Versions</CardTitle></CardHeader>
            <CardContent className="space-y-1.5">
              {q.data.map((v) => (
                <button key={v.version} onClick={() => { setSelected(v.version); act.reset(); }} aria-pressed={v.version === shown.version}
                  className={cn("w-full rounded-md border px-3 py-2 text-left", v.version === shown.version ? "border-brand-500 bg-brand-50" : "border-border hover:border-ink-faint")}>
                  <span className="flex items-center justify-between gap-2"><span className="mono text-xs font-medium">{v.version}</span><Badge tone={TONE[v.status]}>{v.status === "PUBLISHED" ? "In use" : humanize(v.status)}</Badge></span>
                  <span className="mt-0.5 block truncate text-xs text-ink-muted">{v.change_note}</span>
                </button>
              ))}
            </CardContent>
          </Card>
          <div className="space-y-4">
            <Card>
              <CardHeader><div><CardTitle className="mono">{shown.version}</CardTitle>
                <CardDescription>{shown.author ? `Written by ${shown.author}` : "Shipped with the platform"}{shown.published_by && ` · published by ${shown.published_by}, ${dateTime(shown.published_at)}`}</CardDescription></div>
                {manage && shown.status === "DRAFT" && shown.id && (
                  <div className="flex flex-wrap gap-2">
                    {own ? <Button size="sm" variant="outline" onClick={() => setEdit(shown)}>Edit</Button>
                      : <Button size="sm" disabled={act.isPending} onClick={() => act.mutate({ id: shown.id!, action: "publish" })}>Publish</Button>}
                    <Button size="sm" variant="outline" disabled={act.isPending} onClick={() => act.mutate({ id: shown.id!, action: "discard" })}>Discard</Button>
                  </div>)}
              </CardHeader>
              <CardContent className="space-y-3">
                {act.error && <ErrorNote error={act.error} />}
                {manage && shown.status === "DRAFT" && own && <p className="text-sm text-amber-800">You wrote this draft, so a different supervisor or admin must publish it.</p>}
                {shown.change_note && <p className="text-sm text-ink">{shown.change_note}</p>}
                {shown.version !== active.version && <div><div className="label-xs mb-1">Compared with the version in use</div><Changes from={active.parameters} to={shown.parameters} /></div>}
                <dl className="grid grid-cols-2 gap-3 border-t border-border pt-3 md:grid-cols-3">
                  {FIELDS.map((f) => <div key={f.key}><dt className="text-xs text-ink-muted">{f.label}</dt><dd className="tabular text-sm font-medium text-ink">{shown.parameters[f.key]}{f.key === "amount_floor" && ` ${shown.parameters.currency}`}</dd></div>)}
                </dl>
              </CardContent>
            </Card>
            <Card><CardHeader><div><CardTitle>References</CardTitle><CardDescription>Added by policy authors. FinFlow does not check that they are current or legally correct.</CardDescription></div></CardHeader>
              <CardContent><References items={shown.references} /></CardContent></Card>
          </div>
        </div>
      )}
    </div>
  );
}
