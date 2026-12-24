import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, XCircle } from "lucide-react";
import { api, ApiError } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import type { CaseDetail, Disposition, OperationResult } from "@/types/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Label, Textarea } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { DispositionBadge } from "@/components/status";
import { ErrorNote } from "@/components/ui/misc";
import { PendingDecision } from "@/components/case/PendingDecision";
import { cn, dateTime, humanize, uuid } from "@/lib/utils";

const OPTIONS: { value: Disposition; label: string; hint: string }[] = [
  { value: "CONFIRMED_SUSPICIOUS", label: "Confirmed suspicious", hint: "Not authorised by the customer. Needs a second person's approval" },
  { value: "FALSE_POSITIVE", label: "False positive", hint: "Legitimate customer activity" },
  { value: "NEEDS_FURTHER_INVESTIGATION", label: "Needs further investigation", hint: "Keep open; more information required" },
  { value: "ESCALATED", label: "Escalate", hint: "Route to supervisor / specialist team" },
];
const DISPOSABLE = ["AWAITING_APPROVAL", "ESCALATED", "VERIFIED"];

export function DispositionPanel({ c }: { c: CaseDetail }) {
  const qc = useQueryClient();
  const { user, can } = useAuth();
  const [choice, setChoice] = useState<Disposition | null>(null);
  const [note, setNote] = useState("");
  const [result, setResult] = useState<OperationResult | null>(null);
  const key = useMemo(() => uuid(), [choice, note]); // stable idempotency key per distinct submission
  const users = useQuery({ queryKey: ["users"], queryFn: api.users, enabled: can("assign_case") });
  const [assignee, setAssignee] = useState("");

  const submit = useMutation({
    mutationFn: () => api.disposition(c.id, choice!, note.trim() || null, key),
    onSuccess: (r) => { setResult(r.pending_approval ? null : r); setChoice(null); setNote(""); qc.invalidateQueries({ queryKey: ["case", c.id] }); qc.invalidateQueries({ queryKey: ["caseAudit", c.id] }); qc.invalidateQueries({ queryKey: ["overview"] }); },
  });
  const assign = useMutation({
    mutationFn: (id: string) => api.assign(c.id, id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["case", c.id] }); setAssignee(""); },
  });

  const canDisposition = can("disposition_case");
  const notMine = user?.role === "ANALYST" && c.assigned_to_id !== null && c.assigned_to_id !== user.id;
  const blockedStatus = !DISPOSABLE.includes(c.status);

  return (
    <Card>
      <CardHeader>
        <div><CardTitle>Analyst decision</CardTitle>
          <CardDescription>The AI never decides. Your decision is checked against policy, saved and read back.</CardDescription></div>
      </CardHeader>
      <CardContent className="space-y-3">
        {c.disposition && (
          <div className="rounded-md border border-border bg-surface-muted p-2.5 text-xs">
            <div className="flex items-center justify-between"><span className="label-xs">Current disposition</span><DispositionBadge value={c.disposition} /></div>
            {c.disposition_note && <p className="mt-1 text-ink">"{c.disposition_note}"</p>}
            <p className="mt-1 text-ink-faint">{c.disposition_by_name} · {dateTime(c.disposition_at)}{c.disposition_approved_by_name && ` · approved by ${c.disposition_approved_by_name}`}</p>
          </div>
        )}
        {c.pending_disposition ? <PendingDecision key={c.pending_disposition.approval_id} c={c} onResult={setResult} /> : !canDisposition ? (
          <p className="text-sm text-ink-muted">Your role ({humanize(user?.role)}) is read-only for dispositions.</p>
        ) : notMine ? (
          <p className="text-sm text-ink-muted">This case is assigned to {c.assignee_name}. Ask a supervisor to reassign it to you.</p>
        ) : blockedStatus ? (
          <p className="text-sm text-ink-muted">Disposition is available once the investigation reaches "Awaiting review" (current: {humanize(c.status)}).</p>
        ) : (
          <>
            <div className="space-y-1.5" role="radiogroup" aria-label="Disposition">
              {OPTIONS.map((o) => (
                <button key={o.value} role="radio" aria-checked={choice === o.value} onClick={() => setChoice(o.value)}
                  className={cn("w-full rounded-md border px-3 py-2 text-left transition-colors", choice === o.value ? "border-brand-500 bg-brand-50" : "border-border hover:border-ink-faint")}>
                  <div className="text-sm font-medium text-ink">{o.label}</div><div className="text-2xs text-ink-muted">{o.hint}</div>
                </button>
              ))}
            </div>
            <div><Label htmlFor="note">Explanation (optional)</Label>
              <Textarea id="note" value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} placeholder="Reasoning, customer contact, evidence reviewed…" /></div>
            <Button className="w-full" disabled={!choice || submit.isPending} onClick={() => { setResult(null); submit.mutate(); }}>
              {submit.isPending ? "Recording & verifying…" : c.disposition ? "Override disposition" : "Record disposition"}
            </Button>
            {submit.error && <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{(submit.error as ApiError).message}</div>}
          </>
        )}
        {result && result.checks.length > 0 && (
          <div className={cn("rounded-md border p-2.5 text-xs", result.verified ? "border-emerald-200 bg-emerald-50" : "border-red-200 bg-red-50")}>
            <div className="mb-1 flex items-center gap-1.5 font-semibold">
              {result.verified ? <CheckCircle2 className="h-4 w-4 text-emerald-600" /> : <XCircle className="h-4 w-4 text-red-600" />}
              {result.verified ? "Update verified against authoritative case state" : "Verification failed — case escalated"}
            </div>
            {result.checks.map((ch) => (
              <div key={ch.name} className="flex items-center justify-between text-ink-muted">
                <span>{humanize(ch.name)}</span>{ch.passed ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" /> : <XCircle className="h-3.5 w-3.5 text-red-600" />}
              </div>
            ))}
            {result.reconciled && <p className="mt-1 text-amber-800">A timeout occurred after write; state was reconciled before retry.</p>}
          </div>
        )}
        {can("assign_case") && (
          <div className="border-t border-border pt-3">
            <Label>Reassign case</Label>
            <div className="flex gap-2">
              <Select className="flex-1" value={assignee} onChange={setAssignee} placeholder="Select analyst"
                options={(users.data ?? []).filter((u) => (u.role === "ANALYST" || u.role === "SUPERVISOR") && u.id !== c.assigned_to_id).map((u) => ({ value: u.id, label: u.full_name }))} />
              <Button variant="outline" disabled={!assignee || assign.isPending} onClick={() => assign.mutate(assignee)}>Assign</Button>
            </div>
            {assign.error && <div className="mt-2"><ErrorNote error={assign.error} /></div>}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
