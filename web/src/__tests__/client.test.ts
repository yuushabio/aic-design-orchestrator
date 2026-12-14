import { ApiError, buildUrl, createClient } from "../api/client";

function mockFetch(status: number, body: unknown) {
  return vi.fn(async (_u: RequestInfo | URL, _i?: RequestInit) =>
    new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
}

describe("client", () => {
  it("builds relative urls and query strings", () => {
    expect(buildUrl(undefined, "backends", { probe: "true" })).toBe("./api/v1/backends?probe=true");
    expect(buildUrl("http://h:1/", "ops", { domain: undefined })).toBe("http://h:1/api/v1/ops");
  });

  it("sends bearer token and json body, omits empty params", async () => {
    const f = mockFetch(200, { id: "j1" });
    const c = createClient({ fetchImpl: f as unknown as typeof fetch, getToken: () => "sek" });
    await c.submit("verify.drc", { layout_path: "a" }, "klayout");
    const [url, init] = f.mock.calls[0]!;
    expect(url).toBe("./api/v1/ops/verify.drc?backend=klayout");
    expect(init?.method).toBe("POST");
    expect((init?.headers as Record<string, string>)["Authorization"]).toBe("Bearer sek");
    expect(init?.body).toBe('{"layout_path":"a"}');
    await c.submit("verify.drc", {});
    expect(f.mock.calls[1]![0]).toBe("./api/v1/ops/verify.drc");
  });

  it("raises ApiError with formatted validation detail", async () => {
    const f = mockFetch(422, { detail: [{ loc: ["body", "layout_path"], msg: "Field required" }] });
    const c = createClient({ fetchImpl: f as unknown as typeof fetch });
    const e = await c.submit("x", {}).catch((x: unknown) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect((e as ApiError).status).toBe(422);
    expect((e as ApiError).message).toBe("body.layout_path: Field required");
  });

  it("string detail and no-auth header", async () => {
    const f = mockFetch(409, { detail: "cannot route" });
    const c = createClient({ fetchImpl: f as unknown as typeof fetch });
    await expect(c.explain("x", "magic")).rejects.toThrow("cannot route");
    expect((f.mock.calls[0]![1]?.headers as Record<string, string>)["Authorization"]).toBeUndefined();
    expect(f.mock.calls[0]![0]).toBe("./api/v1/explain/x?backend=magic");
  });

  it("builds ws urls with token and from_seq", () => {
    const c = createClient({ getToken: () => "t", locationHref: () => "https://ex.com/ui/index.html" });
    expect(c.eventsUrl("j1", 4)).toBe("wss://ex.com/ui/api/v1/jobs/j1/events?from_seq=4&token=t");
    const d = createClient({ locationHref: () => "http://localhost:5173/" });
    expect(d.eventsUrl("j1")).toBe("ws://localhost:5173/api/v1/jobs/j1/events?from_seq=0");
  });

  it("encodes artifact paths", () => {
    const c = createClient();
    expect(c.artifactUrl("j", "out/a b.png")).toBe("./api/v1/jobs/j/artifacts/out/a%20b.png");
  });
});
