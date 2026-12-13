import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/misc";
import { cn } from "@/lib/utils";

export function StatCard({ label, value, hint, icon: Icon, accent, loading }: {
  label: string; value: ReactNode; hint?: ReactNode; icon: LucideIcon; accent?: "blue" | "amber" | "green" | "red" | "violet" | "navy"; loading?: boolean;
}) {
  const accents = {
    blue: "text-brand-600 bg-brand-50", amber: "text-amber-700 bg-amber-50", green: "text-emerald-700 bg-emerald-50",
    red: "text-red-700 bg-red-50", violet: "text-violet-700 bg-violet-50", navy: "text-navy-700 bg-slate-100",
  };
  return (
    <Card className="p-4">
      <div className="flex items-start justify-between">
        <span className="label-xs">{label}</span>
        <span className={cn("rounded-md p-1.5", accents[accent ?? "navy"])}><Icon className="h-3.5 w-3.5" /></span>
      </div>
      {loading ? <Skeleton className="mt-3 h-7 w-16" /> : <div className="mt-2 text-2xl font-semibold tracking-tight text-ink tabular">{value}</div>}
      {hint && <div className="mt-1 text-xs text-ink-muted">{hint}</div>}
    </Card>
  );
}
