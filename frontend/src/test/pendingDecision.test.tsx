import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PendingDecision } from "@/components/case/PendingDecision";
import type { CaseDetail } from "@/types/api";

const auth = vi.hoisted(() => ({ id: "boss", perms: ["approve_disposition"] as string[] }));
vi.mock("@/hooks/useAuth", () => ({ useAuth: () => ({ user: { id: auth.id }, can: (p: string) => auth.perms.includes(p) }) }));

const c = { id: "c1", pending_disposition: { approval_id: "a1", disposition: "CONFIRMED_SUSPICIOUS", note: "not theirs", proposed_by_id: "ana", proposed_by: "Ana",
  proposed_at: "2026-12-23T10:00:00Z", expires_at: "2026-12-24T10:00:00Z" } } as unknown as CaseDetail;
const show = () => render(<QueryClientProvider client={new QueryClient()}><PendingDecision c={c} onResult={() => {}} /></QueryClientProvider>);

describe("second-person approval", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lets a different supervisor approve", async () => {
    Object.assign(auth, { id: "boss", perms: ["approve_disposition"] });
    const fn = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ checks: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fn);
    show();
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(fn).toHaveBeenCalled());
    expect(fn.mock.calls[0][0]).toBe("/api/v1/cases/c1/disposition/approvals/a1");
    expect(JSON.parse(fn.mock.calls[0][1].body)).toEqual({ decision: "approve", note: null });
  });

  it("offers the proposer only a withdrawal, whatever their role", () => {
    Object.assign(auth, { id: "ana", perms: ["approve_disposition"] });
    show();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.getByRole("button", { name: "Withdraw" })).toBeTruthy();
  });

  it("offers nothing without the approval permission", () => {
    Object.assign(auth, { id: "peer", perms: [] });
    show();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });
});
