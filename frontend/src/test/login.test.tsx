import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import LoginPage from "@/pages/LoginPage";

const auth = vi.hoisted(() => ({ user: null, login: vi.fn(), loginWithSsoCode: vi.fn() }));
vi.mock("@/hooks/useAuth", () => ({ useAuth: () => auth }));

const show = (mode: "local" | "entra" | "both", hash = "") => {
  window.history.replaceState(null, "", `/login${hash}`);
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response(JSON.stringify({ mode }), { status: 200 })));
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><LoginPage /></MemoryRouter></QueryClientProvider>);
};

describe("sign-in page", () => {
  beforeEach(() => auth.loginWithSsoCode.mockReset().mockResolvedValue(undefined));
  afterEach(() => vi.unstubAllGlobals());

  it("offers only Microsoft sign-in in organisation mode", async () => {
    show("entra");
    expect(await screen.findByRole("button", { name: "Sign in with Microsoft" })).toBeTruthy();
    expect(screen.queryByLabelText("Password")).toBeNull();
    expect(screen.queryByText(/demo account/i)).toBeNull();
  });

  it("offers a password, sign-up and Microsoft when both are on", async () => {
    show("both");
    expect(await screen.findByRole("button", { name: "Sign in with Microsoft" })).toBeTruthy();
    expect(screen.getByLabelText("Password")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Create an account" })).toBeTruthy();
    expect(screen.queryByText(/demo account/i)).toBeNull();
  });

  it("exchanges the hand-off code once and removes it from the address", async () => {
    show("entra", "#sso=one-time");
    await waitFor(() => expect(auth.loginWithSsoCode).toHaveBeenCalledWith("one-time"));
    expect(auth.loginWithSsoCode).toHaveBeenCalledTimes(1);
    expect(window.location.hash).toBe("");
  });

  it("explains an account that is not set up", async () => {
    show("entra", "#sso_error=not_linked");
    expect((await screen.findByRole("alert")).textContent).toMatch(/not set up in FinFlow/);
    expect(auth.loginWithSsoCode).not.toHaveBeenCalled();
  });
});
