import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Bot, GitBranch } from "lucide-react";
import { api } from "@/services/api";
import { PageHeader } from "@/components/PageHeader";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { Pagination, Table, TD, TH, THead, TR } from "@/components/ui/table";
import { Sheet } from "@/components/ui/sheet";
import { Empty, ErrorNote, KV, Skeleton } from "@/components/ui/misc";
import { ExecStatusBadge } from "@/components/status";
import { dateTime, duration, relative } from "@/lib/utils";

const ROLES: Record<string, string> = {
  "Alert Correlator": "Validates events, deduplicates and groups alerts by correlation key + time window",
  "Evidence Collection Agent": "Retrieves source-linked transaction, merchant, device and history evidence",
  "Risk Analyst Agent": "Runs deterministic rules; LLM explains the score and competing hypotheses",
  "Case Orchestrator": "Creates/updates cases idempotently, attaches evidence, assigns analysts",
  "Safety & Verification Agent": "Policy gateway decisions and authoritative read-back verification",
  "LangGraph Supervisor": "Workflow run: routes between agents, checkpoints state, resumes after failure",
};

function Json({ value }: { value: unknown }) {
  return <pre className="max-h-48 overflow-auto rounded-md border border-border bg-surface-muted p-2 font-mono text-2xs text-ink">{JSON.stringify(value, null, 2)}</pre>;
}

export default function AgentsPage() {
  const [agent, setAgent] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [openId, setOpenId] = useState<string | null>(null);
  const summary = useQuery({ queryKey: ["agentSummary"], queryFn: api.agentSummary, refetchInterval: 5000 });
  const params = { agent_name: agent, status, page, page_size: 25 };
  const execs = useQuery({ queryKey: ["executions", params], queryFn: () => api.executions(params), placeholderData: keepPreviousData, refetchInterval: 5000 });
  const detail = useQuery({ queryKey: ["execution", openId], queryFn: () => api.execution(openId!), enabled: !!openId });
  const d = detail.data?.execution;

  return (
    <div>
      <PageHeader title="Agent monitoring" description="Five specialised agents orchestrated by a LangGraph supervisor. Each step is persisted with inputs, outputs, duration, retries and errors." />
      {summary.error && <div className="mb-4"><ErrorNote error={summary.error} /></div>}
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {summary.isLoading && Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-32" />)}
        {summary.data?.map((s) => (
          <Card key={s.agent_name} role="button" tabIndex={0} aria-pressed={agent === s.agent_name}
            className={"cursor-pointer p-4 transition-colors hover:border-brand-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-500 " + (agent === s.agent_name ? "border-brand-500" : "")}
            onClick={() => { setAgent(s.agent_name === agent ? "" : s.agent_name); setPage(1); }}
            onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setAgent(s.agent_name === agent ? "" : s.agent_name); setPage(1); } }}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="rounded-md bg-navy-900 p-1.5">{s.agent_name.includes("Supervisor") ? <GitBranch className="h-3.5 w-3.5 text-white" /> : <Bot className="h-3.5 w-3.5 text-white" />}</span>
                <span className="text-sm font-semibold text-ink">{s.agent_name}</span>
              </div>
              {s.last_status && <ExecStatusBadge status={s.last_status} />}
            </div>
            <p className="mt-2 text-xs text-ink-muted">{ROLES[s.agent_name]}</p>
            <div className="mt-3 grid grid-cols-4 gap-2 text-xs">
              <div><div className="label-xs">Runs</div><div className="font-semibold tabular">{s.executions}</div></div>
              <div><div className="label-xs">Avg</div><div className="font-semibold tabular">{duration(Math.round(s.avg_duration_ms))}</div></div>
              <div><div className="label-xs">Failed</div><div className="font-semibold tabular">{s.by_status.FAILED ?? 0}</div></div>
              <div><div className="label-xs">Retries</div><div className="font-semibold tabular">{s.total_retries}</div></div>
            </div>
            <div className="mt-2 text-2xs text-ink-faint">Last run {relative(s.last_execution_at)}</div>
          </Card>
        ))}
      </div>

      <Card className="mt-4">
        <CardHeader>
          <CardTitle>Execution log</CardTitle>
          <div className="flex gap-2">
            <Select value={agent} onChange={(v) => { setAgent(v); setPage(1); }} allLabel="All agents" placeholder="Agent" options={Object.keys(ROLES).map((a) => ({ value: a, label: a }))} />
            <Select value={status} onChange={(v) => { setStatus(v); setPage(1); }} allLabel="All statuses" placeholder="Status"
              options={["SUCCEEDED", "FAILED", "BLOCKED", "SKIPPED", "RUNNING"].map((v) => ({ value: v, label: v.charAt(0) + v.slice(1).toLowerCase() }))} />
          </div>
        </CardHeader>
        <Table>
          <THead><tr><TH>Agent</TH><TH>Step</TH><TH>Status</TH><TH>Case</TH><TH>Correlation ID</TH><TH>Started</TH><TH className="text-right">Duration</TH><TH className="text-center">Retries</TH><TH>Error</TH></tr></THead>
          <tbody>
            {execs.data?.items.map((e) => (
              <TR key={e.id} onClick={() => setOpenId(e.id)}>
                <TD>{e.agent_name}</TD><TD className="mono text-xs">{e.node_name}</TD><TD><ExecStatusBadge status={e.status} /></TD>
                <TD className="mono text-xs text-brand-700">{e.case_ref ?? "—"}</TD>
                <TD className="mono text-2xs text-ink-muted">{e.correlation_id?.slice(0, 13) ?? "—"}</TD>
                <TD className="tabular text-ink-muted">{dateTime(e.started_at)}</TD><TD className="text-right tabular">{duration(e.duration_ms)}</TD>
                <TD className="text-center tabular">{e.retry_count}</TD>
                <TD className="max-w-[220px] truncate text-xs text-red-700">{e.error ?? ""}</TD>
              </TR>
            ))}
          </tbody>
        </Table>
        {execs.isLoading && <div className="p-4"><Skeleton className="h-40" /></div>}
        {execs.error && <div className="p-4"><ErrorNote error={execs.error} /></div>}
        {execs.data && execs.data.items.length === 0 && <Empty title="No agent executions match these filters" />}
        {execs.data && <Pagination page={page} pageSize={25} total={execs.data.total} onPage={setPage} />}
      </Card>

      <Sheet open={!!openId} onOpenChange={(o) => !o && setOpenId(null)} title={d ? `${d.agent_name} · ${d.node_name}` : "Execution"} description={d?.workflow_run_id} width="max-w-2xl">
        {d ? (
          <div className="space-y-4">
            <dl className="grid grid-cols-3 gap-3">
              <KV label="Status"><ExecStatusBadge status={d.status} /></KV><KV label="Duration">{duration(d.duration_ms)}</KV><KV label="Retries">{d.retry_count}</KV>
              <KV label="Started">{dateTime(d.started_at)}</KV><KV label="Finished">{dateTime(d.finished_at)}</KV>
              <KV label="Case">{d.case_id ? <Link className="text-brand-700 hover:underline" to={`/cases/${d.case_id}`}>{d.case_ref}</Link> : "—"}</KV>
              <div className="col-span-3"><KV label="Correlation ID" mono>{d.correlation_id}</KV></div>
            </dl>
            {d.error && <div className="rounded-md border border-red-200 bg-red-50 p-2 font-mono text-xs text-red-700">{d.error}</div>}
            <div><div className="label-xs mb-1">Input summary</div><Json value={d.input_summary} /></div>
            <div><div className="label-xs mb-1">Output summary</div><Json value={d.output_summary} /></div>
            <div>
              <div className="label-xs mb-2">Workflow run steps</div>
              <ol className="space-y-1.5">
                {detail.data!.workflow_steps.map((s, i) => (
                  <li key={s.id} className={"flex items-center justify-between rounded border px-2.5 py-1.5 text-xs " + (s.id === d.id ? "border-brand-500 bg-brand-50" : "border-border")}>
                    <span><span className="mr-2 text-ink-faint tabular">{i + 1}.</span><span className="font-medium">{s.agent_name}</span> <span className="mono text-ink-muted">· {s.node_name}</span></span>
                    <span className="flex items-center gap-2"><span className="tabular text-ink-muted">{duration(s.duration_ms)}</span><ExecStatusBadge status={s.status} /></span>
                  </li>
                ))}
              </ol>
            </div>
          </div>
        ) : <CardContent><Skeleton className="h-64" /></CardContent>}
      </Sheet>
    </div>
  );
}
