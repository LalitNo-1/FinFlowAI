import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { UserCheck } from "lucide-react";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import type { CaseDetail, OperationResult } from "@/types/api";
import { Button } from "@/components/ui/button";
import { Label, Textarea } from "@/components/ui/input";
import { DispositionBadge } from "@/components/status";
import { ErrorNote } from "@/components/ui/misc";
import { dateTime } from "@/lib/utils";

/** A decision that takes effect only after a different person approves it. */
export function PendingDecision({ c, onResult }: { c: CaseDetail; onResult: (r: OperationResult | null) => void }) {
  const qc = useQueryClient();
  const { user, can } = useAuth();
  const [note, setNote] = useState("");
  const p = c.pending_disposition!;
  const mine = p.proposed_by_id === user?.id;
  const decide = useMutation({
    mutationFn: (decision: "approve" | "reject") => api.decideDisposition(c.id, p.approval_id, decision, note.trim() || null),
    onSuccess: (r, decision) => onResult(decision === "approve" ? r : null),
    onSettled: () => { for (const k of ["case", "caseAudit"]) qc.invalidateQueries({ queryKey: [k, c.id] }); qc.invalidateQueries({ queryKey: ["cases"] }); },
  });
  return (
    <div className="space-y-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
      <div className="flex items-center justify-between gap-2"><span className="flex items-center gap-1.5 font-semibold"><UserCheck className="h-4 w-4" />Waiting for approval</span><DispositionBadge value={p.disposition} /></div>
      {p.note && <p className="text-ink">"{p.note}"</p>}
      <p className="text-xs">Proposed by {p.proposed_by}, {dateTime(p.proposed_at)}. Expires {dateTime(p.expires_at)}, or if the case changes.</p>
      {mine ? (
        <><p>A supervisor or admin other than you must approve this.</p>
          <Button size="sm" variant="outline" disabled={decide.isPending} onClick={() => decide.mutate("reject")}>Withdraw</Button></>
      ) : can("approve_disposition") ? (
        <><div><Label htmlFor="approval-note">Comment (optional)</Label><Textarea id="approval-note" value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} /></div>
          <div className="flex gap-2"><Button size="sm" disabled={decide.isPending} onClick={() => decide.mutate("approve")}>Approve</Button>
            <Button size="sm" variant="outline" disabled={decide.isPending} onClick={() => decide.mutate("reject")}>Reject</Button></div></>
      ) : <p>A supervisor or admin must approve this.</p>}
      {decide.error && <ErrorNote error={decide.error} />}
    </div>
  );
}
