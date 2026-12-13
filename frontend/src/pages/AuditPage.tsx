import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Bot, Cpu, Search, User } from "lucide-react";
import { api } from "@/services/api";
import { PageHeader } from "@/components/PageHeader";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Pagination, Table, TD, TH, THead, TR } from "@/components/ui/table";
import { Sheet } from "@/components/ui/sheet";
import { Empty, ErrorNote, KV, Skeleton } from "@/components/ui/misc";
import { ResultBadge } from "@/components/status";
import { dateTime } from "@/lib/utils";
import type { AuditEntry } from "@/types/api";

const ActorIcon = ({ t }: { t: string }) => (t === "AGENT" ? <Bot className="h-3.5 w-3.5 text-violet-600" /> : t === "USER" ? <User className="h-3.5 w-3.5 text-brand-600" /> : <Cpu className="h-3.5 w-3.5 text-ink-faint" />);

export default function AuditPage() {
  const [q, setQ] = useState("");
  const [actor, setActor] = useState("");
  const [action, setAction] = useState("");
  const [result, setResult] = useState("");
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<AuditEntry | null>(null);
  const actions = useQuery({ queryKey: ["auditActions"], queryFn: api.auditActions });
  const params = { q, actor_type: actor, action, result, page, page_size: 30 };
  const audit = useQuery({ queryKey: ["audit", params], queryFn: () => api.audit(params), placeholderData: keepPreviousData, refetchInterval: 5000 });
  const r = (fn: (v: string) => void) => (v: string) => { fn(v); setPage(1); };

  return (
    <div>
      <PageHeader title="Audit center" description="Append-only record of every write, policy decision, verification and access denial — by users, agents and the system." />
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <div className="relative min-w-[240px] flex-1">
            <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-ink-faint" />
            <Input className="pl-8" placeholder="Search action, actor, case, entity, correlation ID…" value={q} onChange={(e) => r(setQ)(e.target.value)} />
          </div>
          <Select value={actor} onChange={r(setActor)} allLabel="All actors" placeholder="Actor" options={[{ value: "USER", label: "Users" }, { value: "AGENT", label: "Agents" }, { value: "SYSTEM", label: "System" }]} />
          <Select value={action} onChange={r(setAction)} allLabel="All actions" placeholder="Action" className="min-w-[200px]" options={(actions.data ?? []).map((a) => ({ value: a, label: a }))} />
          <Select value={result} onChange={r(setResult)} allLabel="All results" placeholder="Result"
            options={["SUCCESS", "FAILURE", "BLOCKED", "REJECTED"].map((v) => ({ value: v, label: v.charAt(0) + v.slice(1).toLowerCase() }))} />
        </div>
        <Table>
          <THead><tr><TH>Timestamp</TH><TH>User / agent</TH><TH>Action</TH><TH>Case</TH><TH>Previous state</TH><TH>New state</TH><TH>Result</TH><TH>Correlation ID</TH></tr></THead>
          <tbody>
            {audit.data?.items.map((a) => (
              <TR key={a.id} onClick={() => setOpen(a)}>
                <TD className="tabular text-ink-muted">{dateTime(a.occurred_at)}</TD>
                <TD><span className="flex items-center gap-1.5"><ActorIcon t={a.actor_type} />{a.actor_name}</span></TD>
                <TD className="mono text-xs">{a.action}</TD>
                <TD className="mono text-xs">{a.case_id ? <Link onClick={(e) => e.stopPropagation()} className="text-brand-700 hover:underline" to={`/cases/${a.case_id}`}>{a.case_ref ?? "case"}</Link> : "—"}</TD>
                <TD className="max-w-[170px] truncate font-mono text-2xs text-ink-muted">{a.previous_state ? JSON.stringify(a.previous_state) : "—"}</TD>
                <TD className="max-w-[220px] truncate font-mono text-2xs text-ink-muted">{a.new_state ? JSON.stringify(a.new_state) : "—"}</TD>
                <TD><ResultBadge result={a.result} /></TD>
                <TD className="mono text-2xs text-ink-faint">{a.correlation_id?.slice(0, 13) ?? "—"}</TD>
              </TR>
            ))}
          </tbody>
        </Table>
        {audit.isLoading && <div className="p-4"><Skeleton className="h-40" /></div>}
        {audit.error && <div className="p-4"><ErrorNote error={audit.error} /></div>}
        {audit.data && audit.data.items.length === 0 && <Empty title="No audit records match" />}
        {audit.data && <Pagination page={page} pageSize={30} total={audit.data.total} onPage={setPage} />}
      </Card>
      <Sheet open={!!open} onOpenChange={(o) => !o && setOpen(null)} title={open?.action ?? ""} description={open ? dateTime(open.occurred_at) : undefined}>
        {open && (
          <div className="space-y-4">
            <dl className="grid grid-cols-2 gap-3">
              <KV label="Actor">{open.actor_name} ({open.actor_type.toLowerCase()})</KV><KV label="Result"><ResultBadge result={open.result} /></KV>
              <KV label="Entity">{open.entity_type}</KV><KV label="Entity ID" mono>{open.entity_id}</KV>
              <KV label="Case" mono>{open.case_ref}</KV><KV label="Correlation ID" mono>{open.correlation_id}</KV>
            </dl>
            {(["previous_state", "new_state", "detail"] as const).map((k) => (
              <div key={k}><div className="label-xs mb-1">{k.replace("_", " ")}</div>
                <pre className="overflow-auto rounded-md border border-border bg-surface-muted p-2 font-mono text-2xs">{JSON.stringify(open[k], null, 2) ?? "null"}</pre></div>
            ))}
          </div>
        )}
      </Sheet>
    </div>
  );
}
