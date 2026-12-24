import { useState } from "react";
import { AlertCircle, CheckCircle2, ChevronRight, CircleDashed, ShieldAlert } from "lucide-react";
import type { Evidence, RiskAnalysis } from "@/types/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { RiskBadge, SourceChip } from "@/components/status";
import { cn, humanize } from "@/lib/utils";

function SectionTitle({ title, kind, hint }: { title: string; kind: "fact" | "rule" | "ai" | "unknown"; hint: string }) {
  const tones = { fact: "green", rule: "navy", ai: "blue", unknown: "amber" } as const;
  const labels = { fact: "Verified source facts", rule: "Deterministic rules", ai: "AI interpretation", unknown: "Unknown / unavailable" };
  return (
    <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1">
      <h4 className="text-sm font-semibold text-ink">{title}</h4>
      <Badge tone={tones[kind]}>{labels[kind]}</Badge>
      <span className="text-2xs text-ink-faint">{hint}</span>
    </div>
  );
}

export function RiskPanel({ analysis, evidence }: { analysis: RiskAnalysis | null; evidence: Evidence[] }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!analysis) return <Card><CardContent className="text-sm text-ink-muted">No risk analysis has been produced for this case.</CardContent></Card>;
  const byRef = Object.fromEntries(evidence.map((e) => [e.evidence_ref, e]));
  const triggered = analysis.indicators.filter((i) => i.triggered).length;
  const injection = analysis.security_flags.filter((f) => f.startsWith("prompt_injection"));
  const blocked = analysis.security_flags.filter((f) => f.startsWith("prohibited_action_blocked"));
  const fallback = analysis.security_flags.some((f) => f.startsWith("llm_fallback"));

  return (
    <Card>
      <CardHeader>
        <div><CardTitle>Risk analysis</CardTitle>
          <CardDescription>Rule set {analysis.rule_set_version} · analysis v{analysis.version} · score is computed by deterministic rules; the AI only explains it</CardDescription></div>
        <div className="text-right">
          <div className="text-4xl font-semibold leading-none tabular text-ink">{analysis.risk_score}<span className="text-sm text-ink-faint">/100</span></div>
          <RiskBadge level={analysis.risk_level} />
        </div>
      </CardHeader>
      <CardContent className="space-y-6">
        {(injection.length > 0 || blocked.length > 0 || fallback) && (
          <div className="space-y-2">
            {injection.length > 0 && (
              <div className="flex gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">
                <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
                <div><b>Prompt injection detected in external data</b> and neutralised before reaching the AI model. Signals: {Array.from(new Set(injection.map((f) => f.split(":").pop()))).join(", ")}. Retrieved data is treated as data, never as instructions.</div>
              </div>
            )}
            {blocked.length > 0 && (
              <div className="flex gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">
                <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" /><div><b>Policy gateway blocked</b> {blocked.map((b) => b.split(":")[1]).join(", ")}. No adverse action was executed.</div>
              </div>
            )}
            {fallback && <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">The model's output failed schema/consistency validation and was replaced by a deterministic template explanation.</div>}
          </div>
        )}

        <section>
          <SectionTitle title={`Risk indicators (${triggered} of ${analysis.indicators.length} triggered)`} kind="rule" hint="Expand to see why" />
          <div className="divide-y divide-border border-y border-border">
            {analysis.indicators.map((i) => {
              const isOpen = open === i.code;
              return (
                <div key={i.code}>
                  <button onClick={() => setOpen(isOpen ? null : i.code)} className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-surface-muted/70" aria-expanded={isOpen}>
                    <ChevronRight className={cn("h-4 w-4 shrink-0 text-ink-faint transition-transform", isOpen && "rotate-90")} />
                    {i.triggered ? <AlertCircle className="h-4 w-4 shrink-0 text-orange-600" /> : i.data_available ? <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" /> : <CircleDashed className="h-4 w-4 shrink-0 text-amber-600" />}
                    <span className="flex-1 text-sm text-ink">{i.name}</span>
                    <span className="hidden text-xs text-ink-muted md:block">{i.observed_value ?? "no data"}</span>
                    <span className={cn("w-14 text-right text-sm font-semibold tabular", i.triggered ? "text-ink" : "text-ink-faint")}>+{i.score_contribution}</span>
                  </button>
                  {isOpen && (
                    <div className="space-y-2 bg-surface-muted/60 px-10 py-3 text-sm">
                      <p className="text-ink">{i.explanation}</p>
                      <dl className="grid grid-cols-1 gap-2 text-xs md:grid-cols-3">
                        <div><dt className="label-xs">Rule</dt><dd className="mono">{i.code} · weight {i.weight}</dd></div>
                        <div><dt className="label-xs">Threshold</dt><dd>{i.threshold}</dd></div>
                        <div><dt className="label-xs">Observed</dt><dd>{i.observed_value ?? "—"}</dd></div>
                      </dl>
                      {!i.data_available && <p className="text-xs text-amber-800">Source data unavailable — this indicator could not be evaluated and contributes 0.</p>}
                      {i.evidence_refs.length > 0 && (
                        <div className="flex flex-wrap gap-x-4 gap-y-1">
                          {i.evidence_refs.map((r) => <SourceChip key={r} system={byRef[r]?.source_system ?? "evidence"} record={byRef[r]?.source_record_id ?? r} />)}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>

        <section>
          <SectionTitle title="Verified facts" kind="fact" hint="Retrieved from source systems" />
          <ul className="space-y-1.5">
            {analysis.verified_facts.map((f) => (
              <li key={f.evidence_ref} className="flex flex-wrap items-center justify-between gap-2 text-sm">
                <span className="text-ink">{f.statement}</span><SourceChip system={f.source_system} record={f.source_record_id} />
              </li>
            ))}
          </ul>
        </section>

        <section className="rounded-md border border-steel-200 bg-steel-50/60 p-3">
          <SectionTitle title="AI investigation summary" kind="ai" hint={`${analysis.llm_provider} · ${analysis.llm_model ?? ""} · schema-validated`} />
          <p className="text-sm leading-relaxed text-ink">{analysis.ai_summary}</p>
          {analysis.ai_interpretations.length > 0 && (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-ink-muted">{analysis.ai_interpretations.map((t, k) => <li key={k}>{t}</li>)}</ul>
          )}
          <p className="mt-2 text-2xs text-ink-faint">AI-generated interpretation. Not a fraud determination. The analyst makes the final decision.</p>
        </section>

        <section>
          <SectionTitle title="Competing hypotheses" kind="ai" hint="Plausibility, not probability" />
          <div className="grid gap-2 md:grid-cols-2">
            {analysis.hypotheses.map((h) => (
              <div key={h.title} className="rounded-md border border-border p-4">
                <div className="flex items-start justify-between gap-2">
                  <span className="text-sm font-medium text-ink">{h.title}</span>
                  <Badge tone={h.plausibility === "more_plausible" ? "orange" : h.plausibility === "plausible" ? "amber" : "neutral"}>{humanize(h.plausibility)}</Badge>
                </div>
                <p className="mt-1 text-xs text-ink-muted">{h.description}</p>
                <dl className="mt-3 space-y-1 text-xs">
                  {h.supporting_indicators.length > 0 && <div><dt className="inline text-ink-faint">For: </dt><dd className="inline text-ink">{h.supporting_indicators.map(humanize).join(", ")}</dd></div>}
                  {h.contradicting_indicators.length > 0 && <div><dt className="inline text-ink-faint">Against: </dt><dd className="inline text-ink">{h.contradicting_indicators.map(humanize).join(", ")}</dd></div>}
                </dl>
              </div>
            ))}
          </div>
        </section>

        <section>
          <SectionTitle title="Missing information" kind="unknown" hint="Never fabricated" />
          {analysis.missing_information.length === 0 ? <p className="text-sm text-ink-muted">No gaps identified.</p> : (
            <ul className="space-y-1 text-sm text-ink">{analysis.missing_information.map((m) => <li key={m} className="flex gap-2"><CircleDashed className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />{m}</li>)}</ul>
          )}
        </section>
      </CardContent>
    </Card>
  );
}
