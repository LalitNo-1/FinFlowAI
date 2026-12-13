import { api, ApiError, tokenStore } from "@/services/api";

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn().mockImplementation(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fn);
  return fn;
}

describe("api client", () => {
  afterEach(() => { vi.unstubAllGlobals(); tokenStore.clear(); });

  it("sends the bearer token and filters empty query params", async () => {
    tokenStore.set("abc");
    const fn = mockFetch(200, { items: [], total: 0, page: 1, page_size: 25 });
    await api.cases({ status: "", risk_level: "HIGH", page: 1 });
    const [url, init] = fn.mock.calls[0];
    expect(url).toBe("/api/v1/cases?risk_level=HIGH&page=1");
    expect((init.headers as Headers).get("Authorization")).toBe("Bearer abc");
  });

  it("raises ApiError with the backend error envelope", async () => {
    mockFetch(403, { error: { code: "forbidden", message: "Missing permission" } });
    await expect(api.me()).rejects.toMatchObject({ status: 403, code: "forbidden", message: "Missing permission" });
    await expect(api.me()).rejects.toBeInstanceOf(ApiError);
  });

  it("clears the session token on 401", async () => {
    tokenStore.set("expired");
    mockFetch(401, { error: { code: "unauthorized", message: "Token expired" } });
    await expect(api.me()).rejects.toBeInstanceOf(ApiError);
    expect(tokenStore.get()).toBeNull();
  });

  it("replays dead letters by id and reads platform info from the authenticated endpoint", async () => {
    const fn = mockFetch(202, { mode: "dead_letters", submitted: 1, accepted: 1, duplicate_events: 0, rejected: 0, alert_ids: [] });
    await api.replayDeadLetters(["dl-1"]);
    const [url, init] = fn.mock.calls[0];
    expect(url).toBe("/api/v1/alerts/replay");
    expect(JSON.parse(init.body as string)).toEqual({ dead_letter_ids: ["dl-1"] });
    mockFetch(200, { llm_provider: "mock" });
    await api.health();
    expect((vi.mocked(fetch).mock.calls[0][0] as string)).toBe("/api/v1/system/info");
  });

  it("surfaces a non-JSON error body as an ApiError instead of a parse crash", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response("<html>Bad Gateway</html>", { status: 502 })));
    await expect(api.me()).rejects.toMatchObject({ status: 502 });
  });
});
