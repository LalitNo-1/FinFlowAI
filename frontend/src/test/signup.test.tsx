import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import SignUpPage from "@/pages/SignUpPage";

const auth = vi.hoisted(() => ({ user: null, login: vi.fn() }));
vi.mock("@/hooks/useAuth", () => ({ useAuth: () => auth }));

const PW = "a long test password";
let signups: unknown[] = [];
const show = (first_account: boolean) => {
  signups = [];
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url).endsWith("/auth/signup")) {
      signups.push(JSON.parse(String(init?.body)));
      return new Response(JSON.stringify({ status: first_account ? "active" : "pending" }), { status: 202 });
    }
    return new Response(JSON.stringify({ mode: "local", first_account }), { status: 200 });
  }));
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><SignUpPage /></MemoryRouter></QueryClientProvider>);
};
const fill = (password: string, repeat: string) => {
  const values: Record<string, string> = { "Full name": "A Khan", "Work email": "a@bank.example", Password: password, "Repeat password": repeat };
  Object.entries(values).forEach(([label, value]) => fireEvent.change(screen.getByLabelText(label), { target: { value } }));
  fireEvent.click(screen.getByRole("button", { name: "Create account" }));
};

describe("sign-up page", () => {
  beforeEach(() => auth.login.mockReset().mockResolvedValue(undefined));
  afterEach(() => vi.unstubAllGlobals());

  it("says the account waits for approval and does not sign in", async () => {
    show(false);
    fill(PW, PW);
    expect((await screen.findByRole("status")).textContent).toMatch(/administrator needs to approve/);
    expect(signups).toEqual([{ full_name: "A Khan", email: "a@bank.example", password: PW }]);
    expect(auth.login).not.toHaveBeenCalled();
  });

  it("signs the first administrator straight in", async () => {
    show(true);
    expect(await screen.findByText(/will be the administrator/)).toBeTruthy();
    fill(PW, PW);
    await waitFor(() => expect(auth.login).toHaveBeenCalledWith("a@bank.example", PW));
  });

  it.each([["short", "short", /at least 12/], [PW, "something different", /do not match/]])("refuses a bad password (%s)", async (a, b, message) => {
    show(false);
    fill(a, b);
    expect((await screen.findByRole("alert")).textContent).toMatch(message);
    expect(signups).toEqual([]);
  });
});
