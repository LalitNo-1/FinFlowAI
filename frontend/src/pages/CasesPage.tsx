import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { Search } from "lucide-react";
import { api } from "@/services/api";
import { PageHeader } from "@/components/PageHeader";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Pagination, SortTH, Table, TD, TH, THead, TR } from "@/components/ui/table";
import { Empty, ErrorNote, Skeleton } from "@/components/ui/misc";
import { CaseStatusBadge, CompletenessBar, DispositionBadge, RiskBadge, RiskScore } from "@/components/status";
import { Badge } from "@/components/ui/badge";
import { dateTime, maskToken, money } from "@/lib/utils";

const STATUS_OPTS = [
  { value: "SECOND_APPROVAL", label: "Needs second approval" }, { value: "AWAITING_APPROVAL", label: "Awaiting review" }, { value: "ESCALATED", label: "Escalated" }, { value: "VERIFIED", label: "Verified" },
  { value: "PLANNED", label: "Planned" }, { value: "EXECUTING", label: "Executing" }, { value: "VALIDATED", label: "Validated" }, { value: "RECEIVED", label: "Received" },
];
const RANGE_OPTS = [{ value: "1", label: "Last 24 hours" }, { value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }];

export default function CasesPage() {
  const nav = useNavigate();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [risk, setRisk] = useState("");
  const [assigned, setAssigned] = useState("");
  const [evidence, setEvidence] = useState("");
  const [range, setRange] = useState("");
  const [sort, setSort] = useState("-created_at");
  const [page, setPage] = useState(1);
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });

  // The range (not a timestamp) is the query key; the cut-off is computed at fetch time. Building it from
  // Date.now() during render changed the key on every render and refetched in a loop.
  const params = { q, status, risk_level: risk, assigned_to: assigned, evidence, range, sort, page, page_size: 20 };
  const cases = useQuery({
    queryKey: ["cases", params],
    queryFn: () => {
      const { range: r, status: st, ...rest } = params;
      const second = st === "SECOND_APPROVAL"; // a flag on the case, not one of its statuses
      return api.cases({ ...rest, status: second ? "" : st, pending_approval: second || undefined, date_from: r ? new Date(Date.now() - Number(r) * 86400000).toISOString() : undefined });
    },
    placeholderData: keepPreviousData, refetchInterval: 5000,
  });
  const r = (fn: (v: string) => void) => (v: string) => { fn(v); setPage(1); };

  return (
    <div>
      <PageHeader title="Investigation queue" description="Cases prepared by the agent workflow. Risk scores are deterministic rule outputs; dispositions are always made by analysts." />
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <div className="relative min-w-[220px] flex-1">
            <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-ink-faint" />
            <Input className="pl-8" placeholder="Case ID, customer token, transaction…" value={q} onChange={(e) => r(setQ)(e.target.value)} />
          </div>
          <Select value={status} onChange={r(setStatus)} allLabel="All statuses" placeholder="Status" options={STATUS_OPTS} />
          <Select value={risk} onChange={r(setRisk)} allLabel="All risk levels" placeholder="Risk" options={["CRITICAL", "HIGH", "MEDIUM", "LOW"].map((v) => ({ value: v, label: v.charAt(0) + v.slice(1).toLowerCase() }))} />
          <Select value={assigned} onChange={r(setAssigned)} allLabel="All analysts" placeholder="Analyst"
            options={[{ value: "me", label: "Assigned to me" }, { value: "unassigned", label: "Unassigned" },
              ...(users.data ?? []).filter((u) => u.role === "ANALYST" || u.role === "SUPERVISOR").map((u) => ({ value: u.id, label: u.full_name }))]} />
          <Select value={evidence} onChange={r(setEvidence)} allLabel="Any evidence" placeholder="Evidence"
            options={[{ value: "complete", label: "Evidence complete" }, { value: "incomplete", label: "Evidence incomplete" }]} />
          <Select value={range} onChange={r(setRange)} allLabel="Any date" placeholder="Date" options={RANGE_OPTS} />
        </div>
        {cases.error && <div className="p-4"><ErrorNote error={cases.error} /></div>}
        <Table>
          <THead><tr>
            <TH>Case ID</TH>
            <SortTH label="Amount" field="total_amount" sort={sort} onSort={setSort} className="text-right" />
            <TH>Customer token</TH>
            <SortTH label="Risk score" field="risk_score" sort={sort} onSort={setSort} />
            <SortTH label="Status" field="status" sort={sort} onSort={setSort} />
            <TH className="text-center">Alerts</TH>
            <SortTH label="Evidence" field="evidence_completeness" sort={sort} onSort={setSort} />
            <TH>Analyst</TH>
            <SortTH label="Priority" field="priority" sort={sort} onSort={setSort} />
            <TH>Disposition</TH>
            <SortTH label="Created" field="created_at" sort={sort} onSort={setSort} />
          </tr></THead>
          <tbody>
            {cases.data?.items.map((c) => (
              <TR key={c.id} onClick={() => nav(`/cases/${c.id}`)}>
                <TD><Link to={`/cases/${c.id}`} onClick={(e) => e.stopPropagation()} className="mono font-medium text-brand-700 hover:underline">{c.case_ref}</Link>{c.is_historical && <Badge className="mt-0.5">Historical</Badge>}</TD>
                <TD className="text-right tabular">{money(c.total_amount, c.currency)}</TD>
                <TD className="mono text-ink-muted" title={c.account_token}>{maskToken(c.account_token)}</TD>
                <TD><div className="flex items-center gap-2"><RiskScore score={c.risk_score} level={c.risk_level} /><RiskBadge level={c.risk_level} /></div></TD>
                <TD><CaseStatusBadge status={c.status} />{c.pending_approval && <Badge tone="amber" className="mt-0.5">Needs second approval</Badge>}</TD>
                <TD className="text-center tabular">{c.alert_count}</TD>
                <TD><CompletenessBar value={c.evidence_completeness} complete={c.is_evidence_complete} /></TD>
                <TD className="text-ink-muted">{c.assignee_name ?? <span className="text-ink-faint">Unassigned</span>}</TD>
                <TD><RiskBadge level={c.priority} /></TD>
                <TD><DispositionBadge value={c.disposition} /></TD>
                <TD className="text-ink-muted tabular">{dateTime(c.created_at)}</TD>
              </TR>
            ))}
          </tbody>
        </Table>
        {cases.isLoading && <div className="p-4"><Skeleton className="h-40" /></div>}
        {cases.data && cases.data.items.length === 0 && <Empty title="No cases match these filters" />}
        {cases.data && <Pagination page={page} pageSize={20} total={cases.data.total} onPage={setPage} />}
      </Card>
    </div>
  );
}
