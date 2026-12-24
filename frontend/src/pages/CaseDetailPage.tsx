import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { AlertTriangle, ArrowLeft, CheckCircle2, Download, RefreshCw, ScanSearch, XCircle } from "lucide-react";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { ErrorNote, KV, Skeleton } from "@/components/ui/misc";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { CaseStatusBadge, CompletenessBar, RiskBadge } from "@/components/status";
import { RiskPanel } from "@/components/case/RiskPanel";
import { DispositionPanel } from "@/components/case/DispositionPanel";
import { AlertsCard, AuditTrail, EntityCards, EvidenceTimeline, ExecutionTimeline, Lifecycle, PolicyDecisions, TransactionsCard } from "@/components/case/Sections";
import { dateTime, duration, humanize, money } from "@/lib/utils";

export default function CaseDetailPage() {
  const { caseId } = useParams<{ caseId: string }>();
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["case", caseId], queryFn: () => api.case(caseId!), refetchInterval: 5000 });
  const canAudit = can("view_audit");
  const audit = useQuery({ queryKey: ["caseAudit", caseId], queryFn: () => api.caseAudit(caseId!), refetchInterval: 5000, enabled: canAudit });
  const invalidate = () => { qc.invalidateQueries({ queryKey: ["case", caseId] }); qc.invalidateQueries({ queryKey: ["caseAudit", caseId] }); };
  const investigate = useMutation({ mutationFn: () => api.investigate(caseId!), onSuccess: invalidate });
  const reconcile = useMutation({ mutationFn: () => api.reconcile(caseId!), onSuccess: invalidate });
  const exportCase = useMutation({ mutationFn: () => api.exportCase(caseId!), onSuccess: invalidate });

  if (q.isLoading) return <div className="space-y-4"><Skeleton className="h-24" /><Skeleton className="h-96" /></div>;
  if (q.error || !q.data) return <ErrorNote error={q.error} />;
  const c = q.data;
  const invTime = c.investigation_started_at && c.investigation_completed_at
    ? new Date(c.investigation_completed_at).getTime() - new Date(c.investigation_started_at).getTime() : null;
  const checks = c.verification_detail?.checks ?? [];

  return (
    <div className="space-y-4">
      <Link to="/cases" className="inline-flex items-center gap-1 text-xs text-ink-muted hover:text-ink"><ArrowLeft className="h-3.5 w-3.5" />Investigation queue</Link>

      <Card>
        <div className="flex flex-wrap items-start justify-between gap-4 px-5 pb-4 pt-5">
          <div>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
              <h1 className="font-mono text-2xl font-medium text-ink">{c.case_ref}</h1>
              <CaseStatusBadge status={c.status} /><RiskBadge level={c.risk_level} />
              <span className="text-xs text-ink-muted">Priority {humanize(c.priority)}</span>
            </div>
            <p className="mt-1 text-sm text-ink-muted">{c.alert_count} correlated alert(s) · {money(c.total_amount, c.currency)} · customer <span className="mono">{c.account_token}</span></p>
          </div>
          <div className="flex flex-wrap gap-2">
            {can("investigate") && !["VERIFIED", "EXECUTING"].includes(c.status) && (
              <Button variant="outline" size="sm" onClick={() => investigate.mutate()} disabled={investigate.isPending}><RefreshCw />Re-run agents</Button>)}
            {can("reconcile") && <Button variant="outline" size="sm" onClick={() => reconcile.mutate()} disabled={reconcile.isPending}><ScanSearch />Reconcile</Button>}
            {can("export_evidence") && <Button variant="outline" size="sm" onClick={() => exportCase.mutate()} disabled={exportCase.isPending}><Download />Export packet</Button>}
          </div>
        </div>
        <div className="px-5 pb-5"><Lifecycle history={c.status_history} status={c.status} /></div>
        {(reconcile.data || exportCase.data || investigate.data) && (
          <div className="border-t border-border bg-surface-muted px-5 py-3 text-xs text-ink-muted">
            {investigate.data && <div>Re-investigation {investigate.data.queued ? "queued" : `completed: ${investigate.data.outcome}`}.</div>}
            {reconcile.data && <div>Reconciliation: {reconcile.data.consistent ? "consistent with authoritative state" : `${reconcile.data.findings.length} finding(s)`} ({humanize(reconcile.data.authoritative_status)}).</div>}
            {exportCase.data && <div>Evidence packet exported: <span className="mono">{exportCase.data.location}</span></div>}
          </div>
        )}
        {[investigate, reconcile, exportCase].some((m) => m.error) && (
          <div className="border-t border-border px-5 py-3">
            {[investigate, reconcile, exportCase].map((m, i) => m.error && <ErrorNote key={i} error={m.error} />)}
          </div>
        )}
      </Card>

      {!c.is_evidence_complete && (
        <div className="flex gap-2 rounded-md border border-amber-300 bg-amber-50 px-4 py-2.5 text-sm text-amber-900">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <div><b>Evidence incomplete ({Math.round(Number(c.evidence_completeness) * 100)}%).</b> {c.missing_evidence.length} item(s) could not be retrieved. Missing information is shown explicitly and never inferred.</div>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-4">
          <Card>
            <CardHeader><div><CardTitle>Case overview</CardTitle><CardDescription>Correlation ID <span className="mono">{c.correlation_id}</span></CardDescription></div></CardHeader>
            <CardContent>
              <dl className="grid grid-cols-2 gap-4 md:grid-cols-4">
                <KV label="Total amount">{money(c.total_amount, c.currency)}</KV>
                <KV label="Primary transaction" mono>{c.primary_transaction_ref}</KV>
                <KV label="Assigned analyst">{c.assignee_name ?? "Unassigned"}</KV>
                <KV label="Evidence"><CompletenessBar value={c.evidence_completeness} complete={c.is_evidence_complete} /></KV>
                <KV label="Created">{dateTime(c.created_at)}</KV>
                <KV label="Agent investigation time">{duration(invTime)}</KV>
                <KV label="Policy version" mono>{c.policy_version}</KV>
                <KV label="Idempotency key" mono>{c.idempotency_key}</KV>
              </dl>
            </CardContent>
          </Card>
          <RiskPanel analysis={c.analysis} evidence={c.evidence} />
          <TransactionsCard c={c} />
          <AlertsCard c={c} />
          <EntityCards c={c} />
          <EvidenceTimeline c={c} />
          <Card>
            <Tabs defaultValue="agents">
              <div className="px-5 pt-2">
                <TabsList>
                  <TabsTrigger value="agents">Agent execution ({c.executions.length})</TabsTrigger>
                  {canAudit && <TabsTrigger value="audit">Audit trail ({audit.data?.length ?? 0})</TabsTrigger>}
                  <TabsTrigger value="policy">Policy decisions ({c.approvals.length})</TabsTrigger>
                </TabsList>
              </div>
              <TabsContent value="agents"><ExecutionTimeline c={c} /></TabsContent>
              {canAudit && <TabsContent value="audit">{audit.data ? <AuditTrail entries={audit.data} /> : <Skeleton className="m-4 h-32" />}</TabsContent>}
              <TabsContent value="policy"><PolicyDecisions c={c} /></TabsContent>
            </Tabs>
          </Card>
        </div>

        <div className="space-y-4 lg:sticky lg:top-4 lg:self-start">
          <DispositionPanel c={c} />
          <Card>
            <CardHeader><div><CardTitle>Read-back verification</CardTitle>
              <CardDescription>{c.verification_detail?.operation === "disposition" ? "Last disposition update" : "Agent case write"} · {dateTime(c.verification_detail?.verified_at)}</CardDescription></div>
              {c.verification_status === "PASSED" ? <CheckCircle2 className="h-5 w-5 text-emerald-600" /> : c.verification_status === "FAILED" ? <XCircle className="h-5 w-5 text-red-600" /> : null}
            </CardHeader>
            <CardContent className="space-y-1.5">
              {checks.length === 0 && <p className="text-sm text-ink-muted">No verification recorded.</p>}
              {checks.map((ch) => (
                <div key={ch.name} className="flex items-center justify-between text-xs">
                  <span className="text-ink-muted">{humanize(ch.name)}</span>
                  {ch.passed ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" /> : <XCircle className="h-3.5 w-3.5 text-red-600" />}
                </div>
              ))}
            </CardContent>
          </Card>
          {c.summary && c.analysis === null && <Card><CardContent className="text-sm text-ink-muted">{c.summary}</CardContent></Card>}
        </div>
      </div>
    </div>
  );
}
