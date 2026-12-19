import type { Plugin } from "vite";

// Dev-only stand-in for the FastAPI service (`npm run dev:mock`), following the contract in docs/spec.md.
// Identity lives in a cookie; /recommend and /feedback answer 401 without one, so the retry path gets exercised.
const REPOS = ["facebook/react", "vuejs/core", "sveltejs/svelte", "vitejs/vite", "denoland/deno", "oven-sh/bun", "microsoft/TypeScript", "tailwindlabs/tailwindcss"];

export function mockApi(): Plugin {
  return {
    name: "mock-api",
    configureServer(server) {
      server.middlewares.use("/api", (req, res) => {
        const path = (req.url ?? "").split("?")[0];
        const cookie = req.headers.cookie ?? "";
        const kind = cookie.includes("mock=gh") ? "github" : cookie.includes("mock=anon") ? "anon" : null;
        const json = (status: number, body: unknown, headers: Record<string, string> = {}) => {
          res.writeHead(status, { "Content-Type": "application/json", ...headers });
          res.end(JSON.stringify(body));
        };
        const identity = (k: string) => (k === "github" ? { kind: k, login: "octocat", stars: 42 } : { kind: k });
        const items = (n: number, seed: number) =>
          REPOS.slice(0, n).map((repo, i) => ({ repo, score: 2 - i * 0.2 + seed * 0.01, sources: i % 2 ? ["item_knn"] : ["trending", "als"] }));

        if (path === "/auth/session") {
          if (kind) return json(200, identity(kind));
          return json(200, identity("anon"), { "Set-Cookie": "mock=anon; Path=/; HttpOnly; SameSite=Lax" });
        }
        if (path === "/auth/github/login") {
          res.writeHead(302, { Location: "/", "Set-Cookie": "mock=gh; Path=/; HttpOnly; SameSite=Lax" });
          return res.end();
        }
        if (path === "/auth/logout") return json(200, { ok: true }, { "Set-Cookie": "mock=; Path=/; Max-Age=0" });
        if (!kind) return json(401, { detail: "unauthorized" });
        if (path === "/trending") return json(200, { items: items(6, 0), request_id: Math.random().toString(16).slice(2, 14) });
        if (path === "/recommend") {
          let body = "";
          req.on("data", (c) => (body += c));
          req.on("end", () => {
            const likes: string[] = JSON.parse(body || "{}").likes ?? [];
            json(200, { items: items(8, likes.length), request_id: Math.random().toString(16).slice(2, 14) });
          });
          return;
        }
        if (path === "/feedback") return json(200, { ok: true });
        json(404, { detail: "not found" });
      });
    },
  };
}
