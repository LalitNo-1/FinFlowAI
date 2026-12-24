import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/services/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input, Label } from "@/components/ui/input";
import { ErrorNote } from "@/components/ui/misc";
import { relative } from "@/lib/utils";

/** Credentials that let a bank system send raw transactions (administrators only). */
export function FeedClientsPanel() {
  const qc = useQueryClient();
  const clients = useQuery({ queryKey: ["feedClients"], queryFn: api.feedClients });
  const [name, setName] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["feedClients"] });
  const create = useMutation({ mutationFn: () => api.createFeedClient(name), onSuccess: () => { setName(""); refresh(); } });
  const revoke = useMutation({ mutationFn: api.revokeFeedClient, onSuccess: refresh });
  const error = clients.error ?? create.error ?? revoke.error;
  return (
    <Card className="mt-4">
      <CardHeader><div><CardTitle>Transaction feed credentials</CardTitle>
        <CardDescription>Each bank system that sends raw transactions gets its own credential.</CardDescription></div></CardHeader>
      <CardContent className="space-y-3">
        {error && <ErrorNote error={error} />}
        {create.data && (
          <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900" role="status">
            <b>Copy the credential for {create.data.name} now. It will not be shown again.</b>
            <code className="mt-1 block break-all rounded bg-black px-2 py-1 font-mono text-xs">{create.data.token}</code>
            <Button size="sm" variant="outline" className="mt-2" onClick={() => create.reset()}>I have stored it</Button>
          </div>)}
        {clients.data?.length === 0 && <p className="text-sm text-ink-muted">No system can send transactions yet.</p>}
        <ul className="divide-y divide-border">
          {clients.data?.map((c) => (
            <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
              <span className="mono">{c.name}</span>
              <span className="flex items-center gap-3 text-xs text-ink-muted">{c.last_used_at ? `Last used ${relative(c.last_used_at)}` : "Never used"}
                {c.is_active ? <Button size="sm" variant="outline" disabled={revoke.isPending} onClick={() => revoke.mutate(c.id)}>Revoke</Button> : <Badge>Revoked</Badge>}</span>
            </li>))}
        </ul>
        <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
          <div className="flex-1"><Label htmlFor="feed-name">System name</Label><Input id="feed-name" value={name} onChange={(e) => setName(e.target.value)} pattern="[a-z0-9][a-z0-9\-]{2,60}" title="Lowercase letters, digits and hyphens" placeholder="core-banking" required /></div>
          <Button type="submit" disabled={create.isPending}>Issue credential</Button>
        </form>
      </CardContent>
    </Card>
  );
}
