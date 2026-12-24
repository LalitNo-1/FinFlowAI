// Orange and steel blue pass the colour-vision and contrast checks on the panel colour (#0f0e0d). Risk levels use one
// orange ramp that gets brighter with risk.
import { Bar, BarChart, CartesianGrid, Cell, LabelList, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Metrics } from "@/types/api";
import { humanize, shortDate } from "@/lib/utils";

const SERIES_1 = "#d9621b";
const SERIES_2 = "#4f8ac9";
const RISK_RAMP: Record<string, string> = { LOW: "#7d3c13", MEDIUM: "#ad4f16", HIGH: "#e27228", CRITICAL: "#ffb27a" };
const AXIS = { fontSize: 11, fill: "#8d8379" };
const GRID = "#292521";

function TooltipBox({ title, rows }: { title: string; rows: { label: string; value: number | string; color?: string }[] }) {
  return (
    <div className="rounded-md border border-border bg-surface px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium text-ink">{title}</div>
      {rows.map((r) => (
        <div key={r.label} className="flex items-center justify-between gap-4 text-ink-muted">
          <span className="flex items-center gap-1.5">{r.color && <span className="h-2 w-2 rounded-sm" style={{ background: r.color }} />}{r.label}</span>
          <span className="font-semibold text-ink tabular">{r.value}</span>
        </div>
      ))}
    </div>
  );
}

export function AlertTrendChart({ data }: { data: Metrics["alert_trend"] }) {
  const rows = data.map((d) => ({ date: d.date, unique: d.alerts - d.duplicates, duplicates: d.duplicates }));
  const totU = rows.reduce((a, r) => a + r.unique, 0);
  const totD = rows.reduce((a, r) => a + r.duplicates, 0);
  return (
    <ResponsiveContainer width="100%" height={220}>
      <BarChart data={rows} margin={{ top: 8, right: 8, left: -18, bottom: 0 }} barCategoryGap="22%">
        <CartesianGrid vertical={false} stroke={GRID} />
        <XAxis dataKey="date" tickFormatter={(v) => shortDate(`${v}T12:00:00Z`)} tick={AXIS} axisLine={false} tickLine={false} interval="preserveStartEnd" minTickGap={18} />
        <YAxis allowDecimals={false} tick={AXIS} axisLine={false} tickLine={false} />
        <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={({ active, payload, label }) =>
          active && payload?.length ? (
            <TooltipBox title={shortDate(`${label}T12:00:00Z`)} rows={[
              { label: "Unique alerts", value: payload.find((p) => p.dataKey === "unique")?.value as number, color: SERIES_1 },
              { label: "Duplicates", value: payload.find((p) => p.dataKey === "duplicates")?.value as number, color: SERIES_2 },
            ]} />
          ) : null} />
        <Legend iconType="square" iconSize={8} wrapperStyle={{ fontSize: 11, color: "#aaa097" }}
          formatter={(v) => <span style={{ color: "#aaa097" }}>{v === "unique" ? `Unique alerts (${totU})` : `Duplicates (${totD})`}</span>} />
        <Bar dataKey="unique" stackId="a" fill={SERIES_1} stroke="#0f0e0d" strokeWidth={2} isAnimationActive={false} maxBarSize={22} />
        <Bar dataKey="duplicates" stackId="a" fill={SERIES_2} stroke="#0f0e0d" strokeWidth={2} isAnimationActive={false} radius={[2, 2, 0, 0]} maxBarSize={22} />
      </BarChart>
    </ResponsiveContainer>
  );
}

export function RiskDistributionChart({ data }: { data: Metrics["risk_distribution"] }) {
  return (
    <ResponsiveContainer width="100%" height={220}>
      <BarChart data={data} margin={{ top: 18, right: 8, left: -18, bottom: 0 }} barCategoryGap="30%">
        <CartesianGrid vertical={false} stroke={GRID} />
        <XAxis dataKey="level" tickFormatter={humanize} tick={AXIS} axisLine={false} tickLine={false} />
        <YAxis allowDecimals={false} tick={AXIS} axisLine={false} tickLine={false} />
        <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={({ active, payload }) =>
          active && payload?.length ? <TooltipBox title={`${humanize(String(payload[0].payload.level))} risk`} rows={[{ label: "Cases", value: payload[0].value as number }]} /> : null} />
        <Bar dataKey="count" isAnimationActive={false} radius={[2, 2, 0, 0]} maxBarSize={24}>
          {data.map((d) => <Cell key={d.level} fill={RISK_RAMP[d.level]} />)}
          <LabelList dataKey="count" position="top" style={{ fontSize: 11, fill: "#ece7e1", fontWeight: 600 }} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}

export function CaseStatusChart({ data }: { data: Metrics["case_status"] }) {
  const rows = data.filter((d) => d.count > 0 || ["AWAITING_APPROVAL", "VERIFIED", "ESCALATED"].includes(d.status))
    .map((d) => ({ ...d, label: d.status === "AWAITING_APPROVAL" ? "Awaiting review" : humanize(d.status) }));
  return (
    <ResponsiveContainer width="100%" height={220}>
      <BarChart data={rows} layout="vertical" margin={{ top: 4, right: 28, left: 8, bottom: 0 }} barCategoryGap="28%">
        <CartesianGrid horizontal={false} stroke={GRID} />
        <XAxis type="number" allowDecimals={false} tick={AXIS} axisLine={false} tickLine={false} />
        <YAxis type="category" dataKey="label" width={104} tick={{ ...AXIS, fill: "#aaa097" }} axisLine={false} tickLine={false} />
        <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={({ active, payload }) =>
          active && payload?.length ? <TooltipBox title={String(payload[0].payload.label)} rows={[{ label: "Cases", value: payload[0].value as number }]} /> : null} />
        <Bar dataKey="count" fill={SERIES_1} isAnimationActive={false} radius={[0, 2, 2, 0]} maxBarSize={16}>
          <LabelList dataKey="count" position="right" style={{ fontSize: 11, fill: "#ece7e1", fontWeight: 600 }} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
