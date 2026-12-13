import { Database } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { cn, humanize } from "@/lib/utils";

type Tone = "neutral" | "blue" | "navy" | "green" | "amber" | "orange" | "red" | "violet";

const CASE_TONE: Record<string, Tone> = {
  RECEIVED: "neutral", VALIDATED: "neutral", PLANNED: "blue", AWAITING_APPROVAL: "amber", EXECUTING: "violet", VERIFIED: "green", ESCALATED: "red",
};
const CASE_LABEL: Record<string, string> = { AWAITING_APPROVAL: "Awaiting review" };
export function CaseStatusBadge({ status }: { status: string }) {
  return <Badge tone={CASE_TONE[status] ?? "neutral"}>{CASE_LABEL[status] ?? humanize(status)}</Badge>;
}

const RISK_TONE: Record<string, Tone> = { LOW: "neutral", MEDIUM: "amber", HIGH: "orange", CRITICAL: "red" };
export function RiskBadge({ level }: { level: string | null }) {
  if (!level) return <span className="text-ink-faint">—</span>;
  return <Badge tone={RISK_TONE[level] ?? "neutral"}>{level}</Badge>;
}

export function RiskScore({ score, level }: { score: number | null; level: string | null }) {
  if (score === null) return <span className="text-ink-faint">—</span>;
  const color = { LOW: "bg-slate-400", MEDIUM: "bg-amber-500", HIGH: "bg-orange-500", CRITICAL: "bg-red-600" }[level ?? "LOW"] ?? "bg-slate-400";
  return (
    <div className="flex items-center gap-2">
      <span className="w-7 text-right font-semibold tabular">{score}</span>
      <div className="h-1.5 w-16 overflow-hidden rounded-full bg-surface-sunken"><div className={cn("h-full rounded-full", color)} style={{ width: `${score}%` }} /></div>
    </div>
  );
}

const ALERT_TONE: Record<string, Tone> = { QUEUED: "neutral", IN_PROGRESS: "blue", CASED: "green", DUPLICATE: "violet", FAILED: "red", PAUSED: "amber" };
export function AlertStatusBadge({ status }: { status: string }) {
  return <Badge tone={ALERT_TONE[status] ?? "neutral"}>{humanize(status)}</Badge>;
}
const CORR_TONE: Record<string, Tone> = { PENDING: "neutral", CORRELATED: "blue", DUPLICATE: "violet" };
export function CorrelationBadge({ status }: { status: string }) {
  return <Badge tone={CORR_TONE[status] ?? "neutral"}>{humanize(status)}</Badge>;
}

const RET_TONE: Record<string, Tone> = { RETRIEVED: "green", PARTIAL: "amber", UNAVAILABLE: "orange", FAILED: "red" };
export function RetrievalBadge({ status }: { status: string }) {
  return <Badge tone={RET_TONE[status] ?? "neutral"}>{humanize(status)}</Badge>;
}

const EXEC_TONE: Record<string, Tone> = { RUNNING: "blue", SUCCEEDED: "green", FAILED: "red", SKIPPED: "neutral", BLOCKED: "orange" };
export function ExecStatusBadge({ status }: { status: string }) {
  return <Badge tone={EXEC_TONE[status] ?? "neutral"}>{humanize(status)}</Badge>;
}

const RESULT_TONE: Record<string, Tone> = { SUCCESS: "green", FAILURE: "amber", BLOCKED: "red", REJECTED: "orange" };
export function ResultBadge({ result }: { result: string }) {
  return <Badge tone={RESULT_TONE[result] ?? "neutral"}>{humanize(result)}</Badge>;
}

const CONN_DOT: Record<string, string> = { HEALTHY: "bg-emerald-500", DEGRADED: "bg-amber-500", DOWN: "bg-red-600" };
export function HealthDot({ status, className }: { status: string; className?: string }) {
  return <span className={cn("inline-block h-2 w-2 rounded-full", CONN_DOT[status] ?? "bg-slate-400", className)} />;
}

const DISP_TONE: Record<string, Tone> = { CONFIRMED_SUSPICIOUS: "red", FALSE_POSITIVE: "green", NEEDS_FURTHER_INVESTIGATION: "amber", ESCALATED: "orange" };
export function DispositionBadge({ value }: { value: string | null }) {
  if (!value) return <span className="text-ink-faint">—</span>;
  return <Badge tone={DISP_TONE[value] ?? "neutral"}>{humanize(value)}</Badge>;
}

export function SourceChip({ system, record }: { system: string; record?: string | null }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1 rounded border border-border bg-surface-muted px-1.5 py-0.5 font-mono text-2xs text-ink-muted" title={`Source: ${system}${record ? ` / ${record}` : ""}`}>
      <Database className="h-3 w-3 shrink-0" />
      <span className="truncate">{system}{record ? ` · ${record}` : ""}</span>
    </span>
  );
}

export function CompletenessBar({ value, complete }: { value: string | number; complete?: boolean }) {
  const n = Math.round(Number(value) * 100);
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 w-14 overflow-hidden rounded-full bg-surface-sunken">
        <div className={cn("h-full rounded-full", complete || n === 100 ? "bg-emerald-500" : n >= 70 ? "bg-amber-500" : "bg-red-500")} style={{ width: `${n}%` }} />
      </div>
      <span className="text-xs tabular text-ink-muted">{n}%</span>
    </div>
  );
}
