import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { api } from "@/services/api";
import { PageHeader } from "@/components/PageHeader";
import { Figures } from "@/components/Figures";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { Empty, ErrorNote, Skeleton } from "@/components/ui/misc";
import { AlertTrendChart, CaseStatusChart, RiskDistributionChart } from "@/components/charts";
import { CaseStatusBadge, ExecStatusBadge, HealthDot, RiskBadge, RiskScore } from "@/components/status";
import { duration, money, relative } from "@/lib/utils";

export default function OverviewPage() {
  const nav = useNavigate();
  const ov = useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 5000 });
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: () => api.metrics(14), refetchInterval: 10000 });
  const recent = useQuery({ queryKey: ["cases", "recent"], queryFn: () => api.cases({ page_size: 12, sort: "-created_at" }), refetchInterval: 5000 });
  const conns = useQuery({ queryKey: ["connectors"], queryFn: api.connectors, refetchInterval: 15000 });
  const execs = useQuery({ queryKey: ["executions", "recent"], queryFn: () => api.executions({ page_size: 4 }), refetchInterval: 5000 });
  const o = ov.data;
  const l = ov.isLoading;

  return (
    <div>
      <PageHeader title="Overview" />

      {ov.error && <div className="mb-4"><ErrorNote error={ov.error} /></div>}
      <Figures loading={l}
        lead={{ label: "Cases waiting for a decision", value: o?.awaiting_review, note: `${o?.escalated_cases ?? 0} escalated`, to: "/cases", action: "Open the queue" }}
        items={[
          { label: "Alerts received", value: o?.total_alerts, note: `${o?.alerts_last_24h ?? 0} in the last 24 hours` },
          { label: "Open investigations", value: o?.open_cases, note: `of ${o?.total_cases ?? 0} cases` },
          { label: "Decided", value: o?.verified_cases, note: `${o?.verified_writes ?? 0} saves read back and confirmed` },
          { label: "Average investigation", value: o?.avg_investigation_seconds != null ? duration(o.avg_investigation_seconds * 1000) : "—", note: "from alert to complete evidence" },
          { label: "Duplicate alerts", value: o?.duplicate_alerts, note: o ? `${Math.round(o.duplicate_rate * 100)}% of alerts received` : undefined },
          { label: "Evidence complete", value: o ? `${o.evidence_completeness}%` : "—", note: `${o?.incomplete_cases ?? 0} with gaps` },
        ]} />

      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="flex min-w-0 flex-col gap-4 lg:col-span-2">
        <Card className="flex-1">
          <CardHeader>
            <div><CardTitle>Recent investigations</CardTitle><CardDescription>Newest cases created by the agent workflow</CardDescription></div>
            <Link to="/cases" className="text-xs font-medium text-brand-700 hover:underline">View queue</Link>
          </CardHeader>
          <Table>
            <THead><tr><TH>Case</TH><TH>Amount</TH><TH>Risk</TH><TH>Status</TH><TH>Analyst</TH><TH>Created</TH></tr></THead>
            <tbody>
              {recent.data?.items.map((c) => (
                <TR key={c.id} onClick={() => nav(`/cases/${c.id}`)}>
                  <TD className="mono font-medium text-brand-700">{c.case_ref}</TD>
                  <TD className="tabular">{money(c.total_amount, c.currency)}</TD>
                  <TD><div className="flex items-center gap-2"><RiskScore score={c.risk_score} level={c.risk_level} /><RiskBadge level={c.risk_level} /></div></TD>
                  <TD><CaseStatusBadge status={c.status} /></TD>
                  <TD className="text-ink-muted">{c.assignee_name ?? "Unassigned"}</TD>
                  <TD className="text-ink-muted">{relative(c.created_at)}</TD>
                </TR>
              ))}
            </tbody>
          </Table>
          {recent.isLoading && <div className="p-4"><Skeleton className="h-24" /></div>}
          {recent.error && <div className="p-4"><ErrorNote error={recent.error} /></div>}
          {recent.data && recent.data.items.length === 0 && <Empty title="No investigations yet" hint="Cases appear here when alerts arrive from a connected system." />}
        </Card>
          <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader><div><CardTitle>Alert intake</CardTitle><CardDescription>Last 14 days, by event date</CardDescription></div></CardHeader>
          <CardContent>{metrics.data ? <AlertTrendChart data={metrics.data.alert_trend} /> : metrics.error ? <ErrorNote error={metrics.error} /> : <Skeleton className="h-[220px]" />}</CardContent>
        </Card>
        <Card>
          <CardHeader><div><CardTitle>Risk distribution</CardTitle><CardDescription>Cases by deterministic risk level</CardDescription></div></CardHeader>
          <CardContent>{metrics.data ? <RiskDistributionChart data={metrics.data.risk_distribution} /> : metrics.error ? <ErrorNote error={metrics.error} /> : <Skeleton className="h-[220px]" />}</CardContent>
        </Card>
          </div>
        </div>

        <div className="space-y-4">
          <Card>
            <CardHeader><div><CardTitle>Connector health</CardTitle><CardDescription>Source systems & platform dependencies</CardDescription></div>
              <Link to="/connectors" className="text-xs font-medium text-brand-700 hover:underline">Details</Link></CardHeader>
            <CardContent className="space-y-2.5">
              {conns.error && <ErrorNote error={conns.error} />}
              {conns.data?.map((c) => (
                <div key={c.connector_name} className="flex items-center justify-between text-sm">
                  <span className="flex items-center gap-2"><HealthDot status={c.last_checked_at ? c.status : ""} />{c.display_name}</span>
                  <span className="text-xs text-ink-muted">{!c.last_checked_at ? "Not used yet" : c.status === "HEALTHY" ? `${c.latency_ms ?? 0} ms` : c.status.toLowerCase()}</span>
                </div>
              ))}
            </CardContent>
          </Card>
        <Card>
          <CardHeader><div><CardTitle>Case status</CardTitle><CardDescription>Investigation lifecycle</CardDescription></div></CardHeader>
          <CardContent>{metrics.data ? <CaseStatusChart data={metrics.data.case_status} /> : metrics.error ? <ErrorNote error={metrics.error} /> : <Skeleton className="h-[220px]" />}</CardContent>
        </Card>
          <Card>
            <CardHeader><div><CardTitle>Recent agent activity</CardTitle></div>
              <Link to="/agents" className="text-xs font-medium text-brand-700 hover:underline">Monitor</Link></CardHeader>
            <div className="divide-y divide-border border-t border-border">
              {execs.data?.items.map((e) => (
                <div key={e.id} className="flex items-center justify-between gap-2 px-5 py-2.5">
                  <div className="min-w-0">
                    <div className="truncate text-sm text-ink">{e.agent_name}</div>
                    <div className="truncate text-2xs text-ink-faint">{e.node_name} · {e.case_ref ?? "—"} · {relative(e.started_at)}</div>
                  </div>
                  <ExecStatusBadge status={e.status} />
                </div>
              ))}
            </div>
          </Card>
          {o && o.blocked_actions > 0 && (
            <div className="px-1 text-xs text-ink-muted">
              {o.blocked_actions} prohibited action proposal(s) blocked by the policy gateway
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
