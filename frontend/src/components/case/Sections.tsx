import { Bot, Check, Cpu, Store, User as UserIcon, X } from "lucide-react";
import type { AuditEntry, CaseDetail, StatusHistoryEntry } from "@/types/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { KV } from "@/components/ui/misc";
import { AlertStatusBadge, ExecStatusBadge, ResultBadge, RetrievalBadge, RiskBadge, SourceChip } from "@/components/status";
import { cn, dateTime, duration, humanize, money } from "@/lib/utils";

const LIFECYCLE = ["RECEIVED", "VALIDATED", "PLANNED", "AWAITING_APPROVAL", "EXECUTING", "VERIFIED"];

export function Lifecycle({ history, status }: { history: StatusHistoryEntry[]; status: string }) {
  const reached = new Set(history.map((h) => h.status));
  const escalated = status === "ESCALATED";
  return (
    <div className="flex flex-wrap items-center gap-y-2">
      {LIFECYCLE.map((s, i) => {
        const done = reached.has(s as never);
        const current = s === status;
        const h = [...history].reverse().find((x) => x.status === s);
        return (
          <div key={s} className="flex items-center">
            <div className={cn("flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs",
              current ? "border-brand-600 bg-brand-600 text-white" : done ? "border-brand-200 bg-brand-50 text-brand-700" : "border-border bg-white text-ink-faint")}
              title={h ? `${dateTime(h.at)} · ${h.by}${h.note ? ` — ${h.note}` : ""}` : undefined}>
              {done && !current && <Check className="h-3 w-3" />}{s === "AWAITING_APPROVAL" ? "Awaiting review" : humanize(s)}
            </div>
            {i < LIFECYCLE.length - 1 && <div className={cn("h-px w-5", done ? "bg-brand-200" : "bg-border")} />}
          </div>
        );
      })}
      {escalated && <><div className="h-px w-5 bg-red-200" /><div className="rounded-full border border-red-600 bg-red-600 px-2.5 py-1 text-xs text-white">Escalated</div></>}
    </div>
  );
}

export function TransactionsCard({ c }: { c: CaseDetail }) {
  return (
    <Card>
      <CardHeader><div><CardTitle>Transactions</CardTitle><CardDescription>Source: Transaction API</CardDescription></div></CardHeader>
      <Table>
        <THead><tr><TH>Reference</TH><TH>Time</TH><TH className="text-right">Amount</TH><TH>Merchant</TH><TH>Device</TH><TH>Channel</TH><TH>IP</TH></tr></THead>
        <tbody>
          {c.transactions.map((t) => (
            <TR key={t.transaction_ref as string}>
              <TD className="mono">{t.transaction_ref}</TD><TD className="tabular text-ink-muted">{dateTime(t.occurred_at)}</TD>
              <TD className="text-right font-medium tabular">{money(t.amount, t.currency ?? "USD")}</TD>
              <TD className="mono text-ink-muted">{t.merchant_ref}</TD><TD className="mono text-ink-muted">{t.device_ref ?? <span className="text-amber-700">not captured</span>}</TD>
              <TD className="text-ink-muted">{humanize(t.channel)}</TD><TD className="text-ink-muted">{t.ip_country ?? "—"}</TD>
            </TR>
          ))}
        </tbody>
      </Table>
    </Card>
  );
}

export function AlertsCard({ c }: { c: CaseDetail }) {
  return (
    <Card>
      <CardHeader><div><CardTitle>Correlated alerts ({c.alerts.length})</CardTitle>
        <CardDescription>Correlation key <span className="mono">{c.correlation_key}</span> · window {dateTime(c.window_start)} – {dateTime(c.window_end)}</CardDescription></div></CardHeader>
      <Table>
        <THead><tr><TH>Alert</TH><TH>Rule</TH><TH>Severity</TH><TH>Transaction</TH><TH>Time</TH><TH>Status</TH></tr></THead>
        <tbody>
          {c.alerts.map((a) => (
            <TR key={a.id} className={a.investigation_status === "DUPLICATE" ? "opacity-70" : undefined}>
              <TD className="mono">{a.alert_ref}</TD><TD className="mono text-xs">{a.rule_code}</TD><TD><RiskBadge level={a.severity} /></TD>
              <TD className="mono text-ink-muted">{a.transaction_ref}</TD><TD className="tabular text-ink-muted">{dateTime(a.occurred_at)}</TD>
              <TD><AlertStatusBadge status={a.investigation_status} />{a.duplicate_of_id && <span className="ml-1 text-2xs text-ink-faint">deduplicated</span>}</TD>
            </TR>
          ))}
        </tbody>
      </Table>
    </Card>
  );
}

export function EvidenceTimeline({ c }: { c: CaseDetail }) {
  // Compare instants, not strings: timestamps arrive with mixed fractional-second precision.
  const items = [...c.evidence].sort((a, b) => Date.parse(a.observed_at) - Date.parse(b.observed_at));
  return (
    <Card>
      <CardHeader><div><CardTitle>Evidence timeline ({c.evidence.length})</CardTitle><CardDescription>Every record cites its source system and record ID</CardDescription></div></CardHeader>
      <CardContent>
        <ol className="relative space-y-4 border-l border-border pl-5">
          {items.map((e) => (
            <li key={e.id} className="relative">
              <span className={cn("absolute -left-[25px] top-1 h-2.5 w-2.5 rounded-full ring-4 ring-white",
                e.retrieval_status === "RETRIEVED" ? "bg-emerald-500" : e.retrieval_status === "FAILED" ? "bg-red-500" : "bg-amber-500")} />
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone="navy">{humanize(e.evidence_type)}</Badge><RetrievalBadge status={e.retrieval_status} />
                <span className="text-2xs text-ink-faint tabular">{dateTime(e.observed_at)}</span>
                <span className="mono text-2xs text-ink-faint">{e.evidence_ref}</span>
              </div>
              <p className="mt-1 text-sm text-ink">{e.description}</p>
              {e.error_detail && <p className="text-xs text-red-700">{e.error_detail}</p>}
              <div className="mt-1"><SourceChip system={e.source_system} record={e.source_record_id} /></div>
            </li>
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}

export function EntityCards({ c }: { c: CaseDetail }) {
  const hist = c.history?.account_history as Record<string, unknown> | null;
  const prior = c.history?.prior as { prior_cases?: { case_ref: string; status: string; disposition: string | null }[]; prior_alert_refs?: string[] } | null;
  const missingMerchant = c.evidence.find((e) => e.evidence_type === "MERCHANT" && e.retrieval_status !== "RETRIEVED");
  const missingDevice = c.evidence.find((e) => e.evidence_type === "DEVICE" && e.retrieval_status !== "RETRIEVED");
  return (
    <div className="grid gap-4 md:grid-cols-3">
      <Card>
        <CardHeader><div className="flex items-center gap-2"><Store className="h-4 w-4 text-ink-muted" /><CardTitle>Merchant</CardTitle></div><SourceChip system="merchant_api" /></CardHeader>
        <CardContent className="space-y-3">
          {c.merchants.map((m) => (
            <dl key={m.merchant_ref} className="grid grid-cols-2 gap-2">
              <div className="col-span-2"><KV label="Name">{m.name}</KV></div>
              <KV label="Category">{m.category}</KV><KV label="MCC" mono>{m.mcc}</KV><KV label="Country">{m.country}</KV><KV label="Risk tier">{m.risk_tier}</KV>
            </dl>
          ))}
          {missingMerchant && <p className="text-sm text-amber-800">{missingMerchant.description}</p>}
        </CardContent>
      </Card>
      <Card>
        <CardHeader><div className="flex items-center gap-2"><Cpu className="h-4 w-4 text-ink-muted" /><CardTitle>Device</CardTitle></div><SourceChip system="device_intel_api" /></CardHeader>
        <CardContent className="space-y-3">
          {c.devices.map((d) => (
            <dl key={String(d.device_ref)} className="grid grid-cols-2 gap-2">
              <KV label="Device" mono>{String(d.device_ref)}</KV>
              <KV label="Trust">{d.is_trusted ? <Badge tone="green">Trusted</Badge> : <Badge tone="orange">Not trusted</Badge>}</KV>
              <KV label="Type">{String(d.device_type)} · {String(d.os)}</KV><KV label="Country">{String(d.geo_country)}</KV>
              <div className="col-span-2"><KV label="First seen">{dateTime(String(d.first_seen_at))}</KV></div>
            </dl>
          ))}
          {missingDevice && <p className="text-sm text-amber-800">{missingDevice.description}</p>}
        </CardContent>
      </Card>
      <Card>
        <CardHeader><div className="flex items-center gap-2"><UserIcon className="h-4 w-4 text-ink-muted" /><CardTitle>Historical activity</CardTitle></div><SourceChip system="transaction_api" /></CardHeader>
        <CardContent className="space-y-3">
          {hist ? (
            <dl className="grid grid-cols-2 gap-2">
              <KV label="90-day txns">{String(hist.transaction_count ?? 0)}</KV><KV label="Median amount">{hist.median_amount ? money(String(hist.median_amount)) : "—"}</KV>
              <KV label="Max amount">{hist.max_amount ? money(String(hist.max_amount)) : "—"}</KV>
              <KV label="Known devices" mono>{((hist.known_device_refs as string[]) ?? []).join(", ") || "none"}</KV>
            </dl>
          ) : <p className="text-sm text-ink-muted">Account history unavailable.</p>}
          <div>
            <div className="label-xs mb-1">Prior cases</div>
            {prior?.prior_cases?.length ? prior.prior_cases.map((p) => (
              <div key={p.case_ref} className="flex items-center justify-between text-xs"><span className="mono">{p.case_ref}</span><span className="text-ink-muted">{humanize(p.disposition ?? p.status)}</span></div>
            )) : <p className="text-xs text-ink-muted">None on record</p>}
            {!!prior?.prior_alert_refs?.length && <p className="mt-1 text-xs text-ink-muted">{prior.prior_alert_refs.length} alert(s) in the previous 30 days</p>}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

export function ExecutionTimeline({ c }: { c: CaseDetail }) {
  return (
    <Table>
      <THead><tr><TH>Agent</TH><TH>Step</TH><TH>Status</TH><TH>Started</TH><TH className="text-right">Duration</TH><TH className="text-center">Retries</TH><TH>Output</TH></tr></THead>
      <tbody>
        {c.executions.map((e) => (
          <TR key={e.id}>
            <TD><span className="flex items-center gap-2"><Bot className="h-3.5 w-3.5 text-ink-faint" />{e.agent_name}</span></TD>
            <TD className="mono text-xs">{e.node_name}</TD><TD><ExecStatusBadge status={e.status} /></TD>
            <TD className="tabular text-ink-muted">{dateTime(e.started_at)}</TD><TD className="text-right tabular">{duration(e.duration_ms)}</TD>
            <TD className="text-center tabular">{e.retry_count}</TD>
            <TD className="max-w-[360px] truncate font-mono text-2xs text-ink-muted" title={e.error ?? JSON.stringify(e.output_summary)}>
              {e.error ? <span className="text-red-700">{e.error}</span> : JSON.stringify(e.output_summary)}
            </TD>
          </TR>
        ))}
      </tbody>
    </Table>
  );
}

export function AuditTrail({ entries }: { entries: AuditEntry[] }) {
  return (
    <Table>
      <THead><tr><TH>Time</TH><TH>Actor</TH><TH>Action</TH><TH>Previous</TH><TH>New</TH><TH>Result</TH></tr></THead>
      <tbody>
        {entries.map((a) => (
          <TR key={a.id}>
            <TD className="tabular text-ink-muted">{dateTime(a.occurred_at)}</TD>
            <TD><span className="flex items-center gap-1.5">{a.actor_type === "AGENT" ? <Bot className="h-3.5 w-3.5 text-violet-600" /> : a.actor_type === "USER" ? <UserIcon className="h-3.5 w-3.5 text-brand-600" /> : <Cpu className="h-3.5 w-3.5 text-ink-faint" />}{a.actor_name}</span></TD>
            <TD className="mono text-xs">{a.action}</TD>
            <TD className="max-w-[180px] truncate font-mono text-2xs text-ink-muted">{a.previous_state ? JSON.stringify(a.previous_state) : "—"}</TD>
            <TD className="max-w-[220px] truncate font-mono text-2xs text-ink-muted" title={JSON.stringify(a.new_state ?? a.detail)}>{a.new_state ? JSON.stringify(a.new_state) : a.detail ? JSON.stringify(a.detail) : "—"}</TD>
            <TD><ResultBadge result={a.result} /></TD>
          </TR>
        ))}
      </tbody>
    </Table>
  );
}

export function PolicyDecisions({ c }: { c: CaseDetail }) {
  return (
    <Table>
      <THead><tr><TH>Action</TH><TH>Proposed by</TH><TH>Decision</TH><TH>Reason</TH><TH>Policy</TH></tr></THead>
      <tbody>
        {c.approvals.map((a) => (
          <TR key={a.id}>
            <TD className="mono text-xs">{a.action_type}</TD><TD className="text-ink-muted">{a.proposed_by}</TD>
            <TD>{a.status === "APPROVED" ? <Badge tone="green"><Check className="h-3 w-3" />Allowed</Badge>
              : a.status === "BLOCKED" || a.status === "REJECTED" ? <Badge tone="red"><X className="h-3 w-3" />{humanize(a.status)}</Badge>
              : <Badge tone="amber">{humanize(a.status)}</Badge>}</TD>
            <TD className="max-w-[420px] truncate text-xs text-ink-muted" title={a.reason ?? ""}>{a.reason}</TD>
            <TD className="mono text-2xs text-ink-faint">{a.policy_version}</TD>
          </TR>
        ))}
      </tbody>
    </Table>
  );
}
