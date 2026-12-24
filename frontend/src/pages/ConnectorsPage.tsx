import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/services/api";
import { useAuth } from "@/hooks/useAuth";
import { PageHeader } from "@/components/PageHeader";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Select } from "@/components/ui/select";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { ErrorNote, Skeleton } from "@/components/ui/misc";
import { HealthDot } from "@/components/status";
import { FeedClientsPanel } from "@/components/FeedClientsPanel";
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
      <PageHeader title="Connector health & operations" description="Status of source systems and platform dependencies. Connectors marked Mock read FinFlow's own database, not a bank system." />
      {(fault.error || control.error) && <div className="mb-4"><ErrorNote error={fault.error ?? control.error} /></div>}
      <div className="mb-4 grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader><div><CardTitle>Investigation kill switch</CardTitle>
            <CardDescription>Stops all agent processing; alerts are held as paused and resume on release.</CardDescription></div></CardHeader>
          <CardContent className="flex items-center justify-between">
            <Badge tone={ks?.enabled ? "red" : "green"}>{ks?.enabled ? "Engaged" : "Released"}</Badge>
            {manage && <Button size="sm" variant={ks?.enabled ? "outline" : "destructive"} onClick={() => control.mutate({ k: "investigation_kill_switch", e: !ks?.enabled })}>{ks?.enabled ? "Release" : "Engage"}</Button>}
          </CardContent>
        </Card>
        <Card>
          <CardHeader><div><CardTitle>Event queue</CardTitle>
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
            <div><div className="label-xs">Risk policy</div><span className="mono">{health.data?.risk_policy_version}</span></div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader><div><CardTitle>Connections</CardTitle><CardDescription>Source systems and services FinFlow depends on</CardDescription></div></CardHeader>
        {conns.isLoading ? <div className="p-5"><Skeleton className="h-64" /></div> : (
          <Table>
            <THead><tr><TH>System</TH><TH>Health</TH><TH className="text-right">Response</TH><TH className="text-right">Succeeded</TH><TH className="text-right">Failed</TH><TH>Checked</TH>{manage && <TH>Simulate a fault</TH>}</tr></THead>
            <tbody>
              {conns.data?.map((c) => (
                <TR key={c.connector_name}>
                  <TD className="py-2"><span className="font-medium">{c.display_name}</span>{c.is_mock && <span className="ml-2 text-xs text-ink-faint">Mock</span>}
                    {c.last_error && <div className="max-w-[320px] truncate text-xs text-amber-700" title={c.last_error}>{c.last_error}</div>}</TD>
                  <TD><span className="flex items-center gap-2"><HealthDot status={c.last_checked_at ? c.status : ""} />{c.last_checked_at ? c.status.charAt(0) + c.status.slice(1).toLowerCase() : "Not used yet"}</span></TD>
                  <TD className="tabular text-right text-ink-muted">{c.latency_ms == null ? "—" : `${c.latency_ms} ms`}</TD>
                  <TD className="tabular text-right">{c.success_count}</TD><TD className="tabular text-right">{c.failure_count}</TD>
                  <TD className="text-ink-muted">{relative(c.last_checked_at)}</TD>
                  {manage && <TD>{c.connector_name !== "postgresql" && c.connector_name !== "llm_provider" &&
                    <Select className="h-8 w-56 text-xs" placeholder={`Fault for ${c.display_name}`} value={c.failure_mode} onChange={(m) => fault.mutate({ n: c.connector_name, m })} options={FAULTS} />}</TD>}
                </TR>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      {can("manage_integrations") && <FeedClientsPanel />}
    </div>
  );
}
