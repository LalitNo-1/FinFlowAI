import * as SelectPrimitive from "@radix-ui/react-select";
import { Check, ChevronDown } from "lucide-react";
import { cn } from "@/lib/utils";

export interface Option { value: string; label: string }

const ALL = "__all__";

export function Select({ value, onChange, options, placeholder, className, allLabel }: {
  value: string; onChange: (v: string) => void; options: Option[]; placeholder?: string; className?: string; allLabel?: string;
}) {
  const opts = allLabel ? [{ value: ALL, label: allLabel }, ...options] : options;
  return (
    <SelectPrimitive.Root value={value === "" && allLabel ? ALL : value} onValueChange={(v) => onChange(v === ALL ? "" : v)}>
      <SelectPrimitive.Trigger className={cn("inline-flex h-9 min-w-[140px] items-center justify-between gap-2 rounded-md border border-border bg-black px-3 text-sm text-ink focus:outline-none focus:ring-1 focus:ring-brand-500", className)} aria-label={placeholder}>
        <SelectPrimitive.Value placeholder={placeholder} />
        <SelectPrimitive.Icon><ChevronDown className="h-4 w-4 text-ink-faint" /></SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectPrimitive.Portal>
        <SelectPrimitive.Content position="popper" sideOffset={4} className="z-50 max-h-72 min-w-[var(--radix-select-trigger-width)] overflow-hidden rounded-md border border-border bg-surface-muted shadow-lg">
          <SelectPrimitive.Viewport className="p-1">
            {opts.map((o) => (
              <SelectPrimitive.Item key={o.value} value={o.value} className="relative flex cursor-pointer select-none items-center rounded py-1.5 pl-7 pr-3 text-sm text-ink outline-none data-[highlighted]:bg-surface-sunken">
                <SelectPrimitive.ItemIndicator className="absolute left-2"><Check className="h-3.5 w-3.5 text-brand-700" /></SelectPrimitive.ItemIndicator>
                <SelectPrimitive.ItemText>{o.label}</SelectPrimitive.ItemText>
              </SelectPrimitive.Item>
            ))}
          </SelectPrimitive.Viewport>
        </SelectPrimitive.Content>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}
