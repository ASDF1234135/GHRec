import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/auth/session")) return json({ kind: "anon" });
      if (url.includes("/trending")) return json({ items: [{ repo: "trend/one", score: 1, sources: ["trending"] }] });
      if (url.endsWith("/recommend")) return json({ items: [{ repo: "rec/one", score: 2, sources: ["als"] }], request_id: "r1" });
      return json({ ok: true });
    }),
  );
});
afterEach(() => {
  cleanup(); // no vitest globals, so RTL does not auto-cleanup
  vi.unstubAllGlobals();
});

it("shows trending, then personalized results after adding a like", async () => {
  render(<App />);
  await screen.findByText("trend/one", {}, { timeout: 2000 });

  await userEvent.type(screen.getByLabelText("你喜歡的 repo"), "facebook/react");
  await userEvent.click(screen.getByRole("button", { name: "加入" }));

  await screen.findByText("rec/one", {}, { timeout: 2000 });
  expect(screen.getByText("為你推薦")).toBeTruthy();
  await waitFor(() => expect(screen.queryByText("trend/one")).toBeNull());
});

it("uses /recommend for a GitHub user with stars but no typed likes", async () => {
  (fetch as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) => {
    if (url.endsWith("/auth/session")) return json({ kind: "github", login: "octocat", stars: 3 });
    if (url.endsWith("/recommend")) return json({ items: [{ repo: "rec/one", score: 2, sources: ["als"] }], request_id: "r1" });
    return json({ items: [{ repo: "trend/one", score: 1, sources: ["trending"] }] });
  });
  vi.resetModules(); // api.ts memoizes the session at module level; the earlier tests cached an anonymous one
  const { App: Fresh } = await import("./App");
  render(<Fresh />);
  await screen.findByText("rec/one", {}, { timeout: 2000 });
  expect(screen.getByText("為你推薦")).toBeTruthy();
});

it("rejects a malformed repo name", async () => {
  render(<App />);
  await userEvent.type(screen.getByLabelText("你喜歡的 repo"), "nope");
  await userEvent.click(screen.getByRole("button", { name: "加入" }));
  expect(screen.getByRole("alert").textContent).toContain("owner/name");
});
