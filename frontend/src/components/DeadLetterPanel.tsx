import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Inbox, RotateCcw } from "lucide-react";
import { api } from "@/services/api";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Pagination, Table, TD, TH, THead, TR } from "@/components/ui/table";
import { Empty, ErrorNote, Skeleton } from "@/components/ui/misc";
import { Badge } from "@/components/ui/badge";
import { dateTime } from "@/lib/utils";
import type { ReplayResponse } from "@/types/api";

/** Events rejected at intake or by workflow validation. Replaying re-validates the stored (redacted) payload;
 *  a replay that fails again updates the same dead letter instead of creating a new one. */
export function DeadLetterPanel({ canReplay }: { canReplay: boolean }) {
  const qc = useQueryClient();
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [result, setResult] = useState<ReplayResponse | null>(null);
  const list = useQuery({
    queryKey: ["dead-letters", page],
    queryFn: () => api.deadLetters({ page, page_size: 10 }),
    placeholderData: keepPreviousData,
    refetchInterval: 10000,
  });
  const replay = useMutation({
    mutationFn: (ids: string[]) => api.replayDeadLetters(ids),
    onSuccess: (r) => { setResult(r); setSelected(new Set()); qc.invalidateQueries(); },
  });
  const toggle = (id: string) => setSelected((s) => {
    const n = new Set(s);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });
  const rows = list.data?.items ?? [];

  return (
    <Card className="mt-6">
      <CardHeader className="flex flex-row items-start justify-between gap-4">
        <div>
          <CardTitle>Rejected events (dead letters)</CardTitle>
          <CardDescription>Events that failed schema, card-data or workflow validation. Payloads are stored redacted.</CardDescription>
        </div>
        {canReplay && (
          <Button size="sm" variant="outline" disabled={selected.size === 0 || replay.isPending} onClick={() => replay.mutate([...selected])}>
            <RotateCcw />Replay selected{selected.size ? ` (${selected.size})` : ""}
          </Button>
        )}
      </CardHeader>
      {result && (
        <div className="mx-4 mb-3 rounded-md border border-brand-200 bg-brand-50 px-3 py-2 text-sm text-brand-700" role="status">
          Replayed {result.submitted}: {result.accepted} accepted, {result.duplicate_events} duplicate, {result.rejected} still rejected.
        </div>
      )}
      {(list.error || replay.error) && <div className="mx-4 mb-3"><ErrorNote error={list.error ?? replay.error} /></div>}
      {list.isLoading ? (
        <div className="space-y-2 p-4"><Skeleton className="h-8" /><Skeleton className="h-8" /></div>
      ) : rows.length === 0 ? (
        <Empty title="No rejected events" hint="Invalid or card-data events land here instead of being processed." icon={<Inbox />} />
      ) : (
        <>
          <Table>
            <THead>
              <tr>
                {canReplay && <TH className="w-8"><span className="sr-only">Select</span></TH>}
                <TH>Received</TH><TH>Reason</TH><TH>Source</TH><TH>Errors</TH><TH>Status</TH>
              </tr>
            </THead>
            <tbody>
              {rows.map((d) => (
                <TR key={d.id}>
                  {canReplay && (
                    <TD>
                      <input type="checkbox" aria-label={`Select dead letter ${d.id}`} disabled={d.replayed}
                        checked={selected.has(d.id)} onChange={() => toggle(d.id)} />
                    </TD>
                  )}
                  <TD className="whitespace-nowrap text-xs">{dateTime(d.created_at)}</TD>
                  <TD className="mono text-2xs">{d.reason}</TD>
                  <TD className="text-xs">{d.source ?? "—"}{d.event_type ? <span className="text-ink-faint"> · {d.event_type}</span> : null}</TD>
                  <TD className="max-w-md text-xs">
                    {d.errors.slice(0, 3).map((e, i) => <div key={i} className="truncate" title={e.msg}>{e.loc ? <span className="mono text-ink-faint">{e.loc}: </span> : null}{e.msg}</div>)}
                    {d.errors.length > 3 && <div className="text-ink-faint">+{d.errors.length - 3} more</div>}
                  </TD>
                  <TD>{d.replayed ? <Badge tone="neutral">Replayed</Badge> : <Badge tone="amber">Rejected</Badge>}</TD>
                </TR>
              ))}
            </tbody>
          </Table>
          <Pagination page={page} pageSize={10} total={list.data?.total ?? 0} onPage={setPage} />
        </>
      )}
    </Card>
  );
}
