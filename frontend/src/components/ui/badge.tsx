import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva("inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-2xs font-semibold uppercase tracking-wide ring-1 ring-inset whitespace-nowrap", {
  variants: {
    tone: {
      neutral: "bg-slate-50 text-slate-600 ring-slate-200",
      blue: "bg-brand-50 text-brand-700 ring-brand-200",
      navy: "bg-navy-900 text-white ring-navy-900",
      green: "bg-emerald-50 text-emerald-700 ring-emerald-200",
      amber: "bg-amber-50 text-amber-800 ring-amber-200",
      orange: "bg-orange-50 text-orange-700 ring-orange-200",
      red: "bg-red-50 text-red-700 ring-red-200",
      violet: "bg-violet-50 text-violet-700 ring-violet-200",
    },
  },
  defaultVariants: { tone: "neutral" },
});

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}
export function Badge({ className, tone, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ tone }), className)} {...props} />;
}
