import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/services/api";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty, ErrorNote, Skeleton } from "@/components/ui/misc";
import { Select } from "@/components/ui/select";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { humanize, relative } from "@/lib/utils";
import type { Role } from "@/types/api";

const ROLES: { value: Role; label: string }[] = [
  { value: "ANALYST", label: "Analyst: decides cases" },
  { value: "SUPERVISOR", label: "Supervisor: assigns, approves" },
  { value: "AUDITOR", label: "Auditor: read-only" },
  { value: "ADMIN", label: "Admin: full access" },
];

export default function UsersPage() {
  const qc = useQueryClient();
  const signups = useQuery({ queryKey: ["signups"], queryFn: api.signups, refetchInterval: 15000 });
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });
  const [roles, setRoles] = useState<Record<string, Role>>({});
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["signups"] }); void qc.invalidateQueries({ queryKey: ["users"] }); };
  const approve = useMutation({ mutationFn: (v: { id: string; role: Role }) => api.approveSignup(v.id, v.role), onSettled: refresh });
  const decline = useMutation({ mutationFn: (id: string) => api.declineSignup(id), onSettled: refresh });
  const busy = approve.isPending || decline.isPending;
  const error = signups.error ?? approve.error ?? decline.error;

  return (
    <div>
      <PageHeader title="Users" description="People get access only after an administrator approves their sign-up and chooses a role." />
      {error && <div className="mb-4"><ErrorNote error={error} /></div>}
      <Card>
        <CardHeader><div><CardTitle>Waiting for approval</CardTitle><CardDescription>FinFlow does not check that the email belongs to the person. Confirm with them before you approve.</CardDescription></div></CardHeader>
        {signups.isLoading ? <div className="p-5"><Skeleton className="h-20" /></div> : !signups.data?.length ? <Empty title="No sign-ups waiting" /> : (
          <Table>
            <THead><tr><TH>Name</TH><TH>Email</TH><TH>Requested</TH><TH>Role</TH><TH /></tr></THead>
            <tbody>
              {signups.data.map((s) => (
                <TR key={s.id}>
                  <TD className="font-medium">{s.full_name}</TD>
                  <TD className="text-ink-muted">{s.email}</TD>
                  <TD className="text-ink-muted">{relative(s.created_at)}</TD>
                  <TD className="py-2"><Select className="h-8 w-60 text-xs" placeholder="Choose a role" value={roles[s.id] ?? ""} onChange={(r) => setRoles((x) => ({ ...x, [s.id]: r as Role }))} options={ROLES} /></TD>
                  <TD className="py-2"><div className="flex justify-end gap-2">
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => decline.mutate(s.id)}>Decline</Button>
                    <Button size="sm" disabled={busy || !roles[s.id]} onClick={() => approve.mutate({ id: s.id, role: roles[s.id] })}>Approve</Button>
                  </div></TD>
                </TR>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      <Card className="mt-4">
        <CardHeader><div><CardTitle>Active users</CardTitle><CardDescription>Everyone who can sign in</CardDescription></div></CardHeader>
        <Table>
          <THead><tr><TH>Name</TH><TH>Email</TH><TH>Role</TH></tr></THead>
          <tbody>{users.data?.map((u) => <TR key={u.id}><TD className="font-medium">{u.full_name}</TD><TD className="text-ink-muted">{u.email}</TD><TD>{humanize(u.role)}</TD></TR>)}</tbody>
        </Table>
      </Card>
    </div>
  );
}
