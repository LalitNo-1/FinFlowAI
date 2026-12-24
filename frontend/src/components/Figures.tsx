import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { Skeleton } from "@/components/ui/misc";
import { Button } from "@/components/ui/button";

export interface Figure { label: string; value: ReactNode; note?: ReactNode }

/** The number that needs action, with its button, then the supporting numbers divided by hairlines. */
export function Figures({ lead, items, loading }: { lead: Figure & { to: string; action: string }; items: Figure[]; loading?: boolean }) {
  return (
    <section className="grid overflow-hidden rounded-lg border border-border bg-border lg:grid-cols-[minmax(280px,1fr)_3fr] lg:gap-px">
      <div className="flex flex-col justify-between gap-6 bg-surface p-6">
        <div>
          <div className="text-sm text-ink-muted">{lead.label}</div>
          {loading ? <Skeleton className="mt-3 h-12 w-20" /> : <div className="tabular mt-2 text-5xl font-semibold leading-none text-brand-700">{lead.value ?? "—"}</div>}
          <div className="mt-2 text-xs text-ink-faint">{lead.note}</div>
        </div>
        <Button asChild className="self-start"><Link to={lead.to}>{lead.action}<ArrowRight /></Link></Button>
      </div>
      <dl className="mt-px grid grid-cols-2 gap-px md:grid-cols-3 lg:mt-0">
        {items.map((f) => (
          <div key={f.label} className="bg-surface px-6 py-5">
            <dt className="text-sm text-ink-muted">{f.label}</dt>
            <dd className="tabular mt-2 text-2xl font-semibold leading-7 text-ink">{loading ? <Skeleton className="h-7 w-16" /> : f.value ?? "—"}</dd>
            {f.note && <dd className="mt-1 text-xs text-ink-faint">{f.note}</dd>}
          </div>
        ))}
      </dl>
    </section>
  );
}
