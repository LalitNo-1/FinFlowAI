import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Octagon, PauseCircle, PlayCircle, Plug } from "lucide-react";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import { PageHeader } from "@/components/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Select } from "@/components/ui/select";
import { ErrorNote, Skeleton } from "@/components/ui/misc";
import { HealthDot } from "@/components/status";
import { relative } from "@/lib/utils";

const FAULTS = [
  { value: "NONE", label: "No fault" }, { value: "DOWN", label: "Down" },
  { value: "TIMEOUT_AFTER_WRITE", label: "Timeout after write" }, { value: "VERIFY_MISMATCH", label: "Lost write (verify mismatch)" },
];

export default function ConnectorsPage() {
  const qc = useQueryClient();
  const { can } = useAuth();
  const conns = useQuery({ queryKey: ["connectors"], queryFn: api.connectors, refetchInterval: 5000 });
  const controls = useQuery({ queryKey: ["controls"], queryFn: api.controls, refetchInterval: 5000 });
  const health = useQuery({ queryKey: ["health"], queryFn: api.health });
  const fault = useMutation({ mutationFn: ({ n, m }: { n: string; m: string }) => api.setFault(n, m), onSuccess: () => qc.invalidateQueries({ queryKey: ["connectors"] }) });
  const control = useMutation({ mutationFn: ({ k, e }: { k: string; e: boolean }) => api.setControl(k, e, e ? "Engaged from console" : "Released from console"),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["controls"] }) });
  const manage = can("manage_system");
  const ks = controls.data?.controls.investigation_kill_switch;
  const qp = controls.data?.controls.queue_paused;

  return (
    <div>
      <PageHeader title="Connector health & operations" description="Status of source systems and platform dependencies. Locally, source connectors are mock adapters backed by synthetic data; fault injection lets you demonstrate resilience scenarios." />
      {(fault.error || control.error) && <div className="mb-4"><ErrorNote error={fault.error ?? control.error} /></div>}
      <div className="mb-4 grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader><div><CardTitle className="flex items-center gap-1.5"><Octagon className="h-4 w-4 text-red-600" />Investigation kill switch</CardTitle>
            <CardDescription>Stops all agent processing; alerts are held as paused and resume on release.</CardDescription></div></CardHeader>
          <CardContent className="flex items-center justify-between">
            <Badge tone={ks?.enabled ? "red" : "green"}>{ks?.enabled ? "Engaged" : "Released"}</Badge>
            {manage && <Button size="sm" variant={ks?.enabled ? "outline" : "destructive"} onClick={() => control.mutate({ k: "investigation_kill_switch", e: !ks?.enabled })}>{ks?.enabled ? "Release" : "Engage"}</Button>}
          </CardContent>
        </Card>
        <Card>
          <CardHeader><div><CardTitle className="flex items-center gap-1.5">{qp?.enabled ? <PauseCircle className="h-4 w-4 text-amber-600" /> : <PlayCircle className="h-4 w-4 text-emerald-600" />}Event queue</CardTitle>
            <CardDescription>Depth {controls.data?.queue_depth ?? "—"} · processed {controls.data?.processed ?? "—"} · failed {controls.data?.failed ?? "—"}</CardDescription></div></CardHeader>
          <CardContent className="flex items-center justify-between">
            <Badge tone={qp?.enabled ? "amber" : "green"}>{qp?.enabled ? "Paused" : "Consuming"}</Badge>
            {manage && <Button size="sm" variant="outline" onClick={() => control.mutate({ k: "queue_paused", e: !qp?.enabled })}>{qp?.enabled ? "Resume" : "Pause"}</Button>}
          </CardContent>
        </Card>
        <Card>
          <CardHeader><div><CardTitle>Runtime</CardTitle><CardDescription>Environment configuration</CardDescription></div></CardHeader>
          <CardContent className="grid grid-cols-2 gap-2 text-xs">
            <div><div className="label-xs">LLM provider</div>{health.data?.llm_provider}</div>
            <div><div className="label-xs">Queue</div>{health.data?.queue_backend}</div>
            <div><div className="label-xs">Checkpoints</div>{health.data?.checkpointer}</div>
            <div><div className="label-xs">Policy</div><span className="mono">{health.data?.policy_version}</span></div>
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        {conns.isLoading && Array.from({ length: 7 }).map((_, i) => <Skeleton key={i} className="h-40" />)}
        {conns.data?.map((c) => (
          <Card key={c.connector_name} className="p-4">
            <div className="flex items-start justify-between">
              <div className="flex items-center gap-2"><Plug className="h-4 w-4 text-ink-faint" /><span className="text-sm font-semibold text-ink">{c.display_name}</span></div>
              {c.is_mock && <Badge>Mock</Badge>}
            </div>
            <div className="mt-3 flex items-center gap-2 text-sm"><HealthDot status={c.status} /><span className="font-medium">{c.status.charAt(0) + c.status.slice(1).toLowerCase()}</span>
              <span className="text-xs text-ink-muted">· {c.latency_ms ?? "—"} ms</span></div>
            <div className="mt-2 grid grid-cols-2 gap-2 text-xs text-ink-muted">
              <div><div className="label-xs">Success</div><span className="tabular text-ink">{c.success_count}</span></div>
              <div><div className="label-xs">Failures</div><span className="tabular text-ink">{c.failure_count}</span></div>
            </div>
            <div className="mt-2 text-2xs text-ink-faint">Checked {relative(c.last_checked_at)}</div>
            {c.last_error && <div className="mt-2 truncate rounded bg-amber-50 px-2 py-1 text-2xs text-amber-800" title={c.last_error}>{c.last_error}</div>}
            {manage && c.connector_name !== "postgresql" && c.connector_name !== "llm_provider" && (
              <div className="mt-3"><div className="label-xs mb-1">Fault injection</div>
                <Select className="h-8 w-full text-xs" value={c.failure_mode} onChange={(m) => fault.mutate({ n: c.connector_name, m })} options={FAULTS} /></div>
            )}
          </Card>
        ))}
      </div>
    </div>
  );
}
