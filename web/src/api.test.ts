import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const ok = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

let api: typeof import("./api");
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(async () => {
  vi.resetModules(); // the module memoizes the session promise
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  api = await import("./api");
});
afterEach(() => vi.unstubAllGlobals());

const paths = () => fetchMock.mock.calls.map((c) => c[0]);

describe("api", () => {
  it("gets a session once, then retries a 401 with a fresh session", async () => {
    fetchMock
      .mockResolvedValueOnce(ok({ kind: "anon" })) // /auth/session
      .mockResolvedValueOnce(new Response("", { status: 401 })) // /recommend
      .mockResolvedValueOnce(ok({ kind: "anon" })) // /auth/session again
      .mockResolvedValueOnce(ok({ items: [], request_id: "r1" })); // /recommend retry
    const r = await api.recommend(["a/b"]);
    expect(r.request_id).toBe("r1");
    expect(paths()).toEqual(["/api/auth/session", "/api/recommend", "/api/auth/session", "/api/recommend"]);
  });

  it("does not loop on a second 401", async () => {
    fetchMock
      .mockResolvedValueOnce(ok({ kind: "anon" }))
      .mockResolvedValueOnce(new Response("", { status: 401 }))
      .mockResolvedValueOnce(ok({ kind: "anon" }))
      .mockResolvedValueOnce(new Response("", { status: 401 }));
    await expect(api.recommend([])).rejects.toBeInstanceOf(api.HttpError);
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("maps 429 to RateLimitError", async () => {
    fetchMock.mockResolvedValueOnce(ok({ kind: "anon" })).mockResolvedValueOnce(new Response("", { status: 429 }));
    await expect(api.trending()).rejects.toBeInstanceOf(api.RateLimitError);
  });
});
