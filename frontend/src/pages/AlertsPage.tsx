import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { ExternalLink, Play, RefreshCw, Search, Zap } from "lucide-react";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import { PageHeader } from "@/components/PageHeader";
import { DeadLetterPanel } from "@/components/DeadLetterPanel";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Pagination, SortTH, Table, TD, TH, THead, TR } from "@/components/ui/table";
import { Empty, ErrorNote, KV, Skeleton } from "@/components/ui/misc";
import { Modal, Sheet } from "@/components/ui/sheet";
import { Badge } from "@/components/ui/badge";
import { AlertStatusBadge, CorrelationBadge, RiskBadge } from "@/components/status";
import { dateTime, maskToken, money } from "@/lib/utils";
import type { ReplayResponse } from "@/types/api";

export default function AlertsPage() {
  const nav = useNavigate();
  const qc = useQueryClient();
  const { can } = useAuth();
  const [q, setQ] = useState("");
  const [severity, setSeverity] = useState("");
  const [status, setStatus] = useState("");
  const [corr, setCorr] = useState("");
  const [sort, setSort] = useState("-received_at");
  const [page, setPage] = useState(1);
  const [openId, setOpenId] = useState<string | null>(null);
  const [replayOpen, setReplayOpen] = useState(false);
  const [lastReplay, setLastReplay] = useState<ReplayResponse | null>(null);

  const params = { q, severity, investigation_status: status, correlation_status: corr, sort, page, page_size: 20 };
  const alerts = useQuery({ queryKey: ["alerts", params], queryFn: () => api.alerts(params), placeholderData: keepPreviousData, refetchInterval: 4000 });
  const detail = useQuery({ queryKey: ["alert", openId], queryFn: () => api.alert(openId!), enabled: !!openId, refetchInterval: 4000 });
  const scenarios = useQuery({ queryKey: ["scenarios"], queryFn: api.scenarios });

  const replay = useMutation({
    mutationFn: (s: string) => api.replayScenario(s),
    onSuccess: (r) => { setLastReplay(r); setReplayOpen(false); setQ(r.account_token ?? ""); setPage(1); qc.invalidateQueries(); },
  });
  const reinvestigate = useMutation({ mutationFn: (id: string) => api.replayAlerts([id]), onSuccess: () => qc.invalidateQueries() });
  const openCase = useMutation({
    mutationFn: (id: string) => api.createCase([id]),
    onSuccess: (r) => { qc.invalidateQueries(); nav(`/cases/${r.case_id}`); },
  });

  const reset = (fn: (v: string) => void) => (v: string) => { fn(v); setPage(1); };
  const a = detail.data;

  return (
    <div>
      <PageHeader title="Alert management" description="Suspicious-transaction alerts from the risk feed. Alerts are validated, deduplicated and correlated automatically; no chat prompt is required."
        actions={can("replay_alerts") && !!scenarios.data?.length && <Button onClick={() => setReplayOpen(true)}><Play />Replay scenario</Button>} />

      {lastReplay && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-md border border-brand-200 bg-brand-50 px-4 py-2.5 text-sm">
          <span className="text-brand-700">
            <Zap className="mr-1.5 inline h-4 w-4" />Scenario <b>{lastReplay.scenario}</b> submitted {lastReplay.submitted} event(s): {lastReplay.accepted} accepted,{" "}
            {lastReplay.duplicate_events} duplicate event(s) ignored. Agents are investigating. Filtered to account <span className="mono">{maskToken(lastReplay.account_token ?? "")}</span>.
          </span>
          <Button size="xs" variant="outline" onClick={() => { setLastReplay(null); setQ(""); }}>Clear</Button>
        </div>
      )}

      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <div className="relative min-w-[260px] flex-1">
            <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-ink-faint" />
            <Input className="pl-8" placeholder="Search alert, transaction, account token, rule…" value={q} onChange={(e) => reset(setQ)(e.target.value)} />
          </div>
          <Select value={severity} onChange={reset(setSeverity)} allLabel="All severities" placeholder="Severity"
            options={["LOW", "MEDIUM", "HIGH", "CRITICAL"].map((v) => ({ value: v, label: v.charAt(0) + v.slice(1).toLowerCase() }))} />
          <Select value={corr} onChange={reset(setCorr)} allLabel="All correlation" placeholder="Correlation"
            options={[{ value: "CORRELATED", label: "Correlated" }, { value: "DUPLICATE", label: "Duplicate" }, { value: "PENDING", label: "Pending" }]} />
          <Select value={status} onChange={reset(setStatus)} allLabel="All statuses" placeholder="Investigation"
            options={["QUEUED", "IN_PROGRESS", "CASED", "DUPLICATE", "FAILED", "PAUSED"].map((v) => ({ value: v, label: v.replace("_", " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()) }))} />
        </div>
        {alerts.error && <div className="p-4"><ErrorNote error={alerts.error} /></div>}
        <Table>
          <THead><tr>
            <SortTH label="Alert" field="alert_ref" sort={sort} onSort={setSort} />
            <TH className="hidden 2xl:table-cell">Transaction</TH>
            <SortTH label="Amount" field="amount" sort={sort} onSort={setSort} className="text-right" />
            <TH>Merchant</TH>
            <SortTH label="Alert time" field="occurred_at" sort={sort} onSort={setSort} />
            <SortTH label="Severity" field="severity" sort={sort} onSort={setSort} />
            <TH>Risk indicators</TH><TH>Correlation</TH><TH>Investigation</TH><TH>Case</TH>
          </tr></THead>
          <tbody>
            {alerts.data?.items.map((al) => (
              <TR key={al.id} onClick={() => setOpenId(al.id)}>
                <TD className="mono font-medium text-ink">{al.alert_ref}</TD>
                <TD className="mono hidden text-ink-muted 2xl:table-cell">{al.transaction_ref}</TD>
                <TD className="text-right tabular">{money(al.amount, al.currency ?? "USD")}</TD>
                <TD className="max-w-[180px] truncate text-ink-muted">{al.merchant_name ?? al.merchant_ref ?? "—"}</TD>
                <TD className="text-ink-muted tabular">{dateTime(al.occurred_at)}</TD>
                <TD><RiskBadge level={al.severity} /></TD>
                <TD><div className="flex max-w-[340px] items-center gap-2"><span className="mono text-xs text-ink">{al.rule_code}</span>
                  <span className="truncate text-xs text-ink-muted">{al.risk_signals.filter((s) => s !== al.rule_code).slice(0, 2).map((s) => s.replace(/_/g, " ").toLowerCase()).join(", ")}</span></div></TD>
                <TD><CorrelationBadge status={al.correlation_status} /></TD>
                <TD><AlertStatusBadge status={al.investigation_status} /></TD>
                <TD className="mono text-xs">{al.case_ref ? <span className="text-brand-700">{al.case_ref}</span> : "—"}</TD>
              </TR>
            ))}
          </tbody>
        </Table>
        {alerts.isLoading && <div className="p-4"><Skeleton className="h-40" /></div>}
        {alerts.data && alerts.data.items.length === 0 && <Empty title="No alerts match these filters" />}
        {alerts.data && <Pagination page={page} pageSize={20} total={alerts.data.total} onPage={setPage} />}
      </Card>

      <DeadLetterPanel canReplay={can("replay_alerts")} />

      <Sheet open={!!openId} onOpenChange={(o) => !o && setOpenId(null)} title={a ? `Alert ${a.alert_ref}` : "Alert"} description={a?.rule_description ?? undefined}
        footer={a && (
          <div className="flex flex-wrap justify-end gap-2">
            {a.case_id && <Button variant="navy" onClick={() => nav(`/cases/${a.case_id}`)}><ExternalLink />Open investigation</Button>}
            {!a.case_id && a.investigation_status !== "DUPLICATE" && can("create_case") && (
              <Button variant="outline" onClick={() => openCase.mutate(a.id)} disabled={openCase.isPending}>Open case manually</Button>)}
            {can("investigate") && (
              <Button onClick={() => reinvestigate.mutate(a.id)} disabled={reinvestigate.isPending}><RefreshCw />{a.case_id ? "Re-run investigation" : "Trigger investigation"}</Button>)}
            {(openCase.error || reinvestigate.error) && <div className="w-full"><ErrorNote error={openCase.error ?? reinvestigate.error} /></div>}
          </div>
        )}>
        {a ? (
          <div className="space-y-5">
            <div className="flex flex-wrap gap-x-4 gap-y-1.5">
              <RiskBadge level={a.severity} /><CorrelationBadge status={a.correlation_status} /><AlertStatusBadge status={a.investigation_status} />
              {a.risk_signals.map((s) => <Badge key={s} tone="blue">{s.replace(/_/g, " ")}</Badge>)}
            </div>
            <dl className="grid grid-cols-2 gap-4">
              <KV label="Rule">{a.rule_code}</KV>
              <KV label="Source">{a.source} · v{a.schema_version}</KV>
              <KV label="Event ID" mono>{a.event_id}</KV>
              <KV label="Account token" mono>{a.account_token}</KV>
              <KV label="Occurred">{dateTime(a.occurred_at)}</KV>
              <KV label="Received">{dateTime(a.received_at)}</KV>
              <KV label="Correlation key" mono>{a.correlation_key}</KV>
              <KV label="Correlation ID" mono>{a.correlation_id}</KV>
            </dl>
            <div>
              <div className="label-xs mb-2">Transaction (Transaction API)</div>
              {a.transaction ? (
                <dl className="grid grid-cols-2 gap-3 rounded-md border border-border bg-surface-muted p-3">
                  <KV label="Reference" mono>{String(a.transaction.transaction_ref)}</KV>
                  <KV label="Amount">{money(String(a.transaction.amount), String(a.transaction.currency))}</KV>
                  <KV label="Merchant" mono>{String(a.transaction.merchant_ref)}</KV>
                  <KV label="Device" mono>{a.transaction.device_ref ? String(a.transaction.device_ref) : "not captured"}</KV>
                  <KV label="Channel">{String(a.transaction.channel).replace(/_/g, " ").toLowerCase()}</KV>
                  <KV label="IP country">{String(a.transaction.ip_country ?? "—")}</KV>
                </dl>
              ) : <p className="text-sm text-ink-muted">Transaction record unavailable.</p>}
            </div>
            <div>
              <div className="label-xs mb-2">{a.case_id ? "Correlated alerts in this case" : "Other alerts for this account"}</div>
              <div className="divide-y divide-border rounded-md border border-border">
                {a.related_alerts.length === 0 && <p className="p-3 text-sm text-ink-muted">None</p>}
                {a.related_alerts.map((r) => (
                  <button key={r.id} onClick={() => setOpenId(r.id)} className="flex w-full items-center justify-between px-3 py-2 text-left text-sm hover:bg-surface-muted">
                    <span><span className="mono">{r.alert_ref}</span> <span className="text-ink-muted">· {r.rule_code} · {money(r.amount)}</span></span>
                    <AlertStatusBadge status={r.investigation_status} />
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : <Skeleton className="h-64" />}
      </Sheet>

      <Modal open={replayOpen} onOpenChange={setReplayOpen} title="Replay a synthetic scenario"
        description="Generates a fresh synthetic customer and transactions, then submits risk-alert events through the standard intake pipeline.">
        <div className="space-y-2">
          {scenarios.data?.map((s) => (
            <button key={s.key} disabled={replay.isPending} onClick={() => replay.mutate(s.key)}
              className="w-full rounded-md border border-border p-3 text-left transition-colors hover:border-brand-500 hover:bg-brand-50/50 disabled:opacity-50">
              <div className="flex items-center justify-between">
                <span className="text-sm font-medium text-ink">{s.title}</span>
                {s.key === "electronics_890" && <Badge tone="blue">Primary demo</Badge>}
              </div>
              <p className="mt-0.5 text-xs text-ink-muted">{s.description}</p>
            </button>
          ))}
          {replay.error && <ErrorNote error={replay.error} />}
        </div>
      </Modal>
    </div>
  );
}
