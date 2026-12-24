import * as React from "react";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { cn } from "@/lib/utils";

export function Table({ className, ...p }: React.TableHTMLAttributes<HTMLTableElement>) {
  return <div className="w-full overflow-x-auto"><table className={cn("w-full border-collapse text-sm", className)} {...p} /></div>;
}
export function THead(p: React.HTMLAttributes<HTMLTableSectionElement>) {
  return <thead className="border-t border-border bg-surface-muted/60" {...p} />;
}
export function TH({ className, ...p }: React.ThHTMLAttributes<HTMLTableCellElement>) {
  return <th className={cn("h-9 whitespace-nowrap border-b border-border px-3 text-left first:pl-5 last:pr-5 text-xs font-medium text-ink-faint", className)} {...p} />;
}
export function TR({ className, onClick, onKeyDown, ...p }: React.HTMLAttributes<HTMLTableRowElement>) {
  // Clickable rows are focusable and open with Enter/Space, so keyboard users can reach row details.
  const keyHandler = onClick
    ? (e: React.KeyboardEvent<HTMLTableRowElement>) => {
        onKeyDown?.(e);
        if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
          e.preventDefault();
          onClick(e as unknown as React.MouseEvent<HTMLTableRowElement>);
        }
      }
    : onKeyDown;
  return (
    <tr
      className={cn("border-b border-border/70 last:border-0 transition-colors", onClick && "cursor-pointer hover:bg-surface-muted focus-visible:bg-surface-muted focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-500", className)}
      tabIndex={onClick ? 0 : undefined}
      onClick={onClick}
      onKeyDown={keyHandler}
      {...p}
    />
  );
}
export function TD({ className, ...p }: React.TdHTMLAttributes<HTMLTableCellElement>) {
  return <td className={cn("h-11 whitespace-nowrap px-3 first:pl-5 last:pr-5 align-middle text-ink", className)} {...p} />;
}

export function SortTH({ label, field, sort, onSort, className }: { label: string; field: string; sort: string; onSort: (s: string) => void; className?: string }) {
  const active = sort.replace("-", "") === field;
  const desc = sort.startsWith("-");
  const Icon = !active ? ArrowUpDown : desc ? ArrowDown : ArrowUp;
  return (
    <TH className={className} aria-sort={active ? (desc ? "descending" : "ascending") : "none"}>
      <button className={cn("inline-flex items-center gap-1 ", active && "text-ink")} onClick={() => onSort(active && desc ? field : `-${field}`)}>
        {label}<Icon className="h-3 w-3" />
      </button>
    </TH>
  );
}

export function Pagination({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  return (
    <div className="flex items-center justify-between border-t border-border px-5 py-3 text-xs text-ink-muted">
      <span className="tabular">{from}–{Math.min(page * pageSize, total)} of {total}</span>
      <div className="flex items-center gap-1">
        <button className="bg-surface-sunken px-2.5 py-1 text-ink hover:bg-border disabled:opacity-40" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</button>
        <span className="px-2 tabular">Page {page} / {pages}</span>
        <button className="bg-surface-sunken px-2.5 py-1 text-ink hover:bg-border disabled:opacity-40" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
      </div>
    </div>
  );
}
