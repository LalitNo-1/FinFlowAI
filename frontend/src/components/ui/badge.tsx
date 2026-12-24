import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

/** Status as plain words with a small square marker. The words carry the meaning; colour only helps scanning. */
const badgeVariants = cva("inline-flex items-center gap-1.5 whitespace-nowrap text-xs font-medium before:h-1.5 before:w-1.5 before:shrink-0 before:content-['']", {
  variants: {
    tone: {
      neutral: "text-ink-muted before:bg-ink-faint",
      blue: "text-steel-700 before:bg-steel-500",
      navy: "text-ink before:bg-ink",
      green: "text-emerald-700 before:bg-emerald-500",
      amber: "text-amber-700 before:bg-amber-500",
      orange: "text-orange-700 before:bg-orange-500",
      red: "text-red-700 before:bg-red-500",
      violet: "text-ink-muted before:bg-steel-200",
    },
  },
  defaultVariants: { tone: "neutral" },
});

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}
export function Badge({ className, tone, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ tone }), className)} {...props} />;
}
