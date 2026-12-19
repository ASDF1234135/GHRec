import type { Identity, RecResponse } from "./types";

const BASE = "/api";

export class RateLimitError extends Error {}
export class HttpError extends Error {
  constructor(public status: number) {
    super(`HTTP ${status}`);
  }
}

function send(path: string, init: RequestInit = {}): Promise<Response> {
  return fetch(BASE + path, {
    credentials: "same-origin",
    ...init,
    headers: { "Content-Type": "application/json", ...init.headers },
  });
}

async function parse<T>(r: Response): Promise<T> {
  if (r.status === 429) throw new RateLimitError();
  if (!r.ok) throw new HttpError(r.status);
  return r.json();
}

// One memoized call so the first request waits for the cookie and later ones reuse it.
let sessionP: Promise<Identity> | null = null;
export function session(): Promise<Identity> {
  sessionP ??= send("/auth/session", { method: "POST" })
    .then((r) => parse<Identity>(r))
    .catch((e) => {
      sessionP = null;
      throw e;
    });
  return sessionP;
}

export async function logout(): Promise<Identity> {
  await send("/auth/logout", { method: "POST" });
  sessionP = null;
  return session();
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  await session();
  let r = await send(path, init);
  if (r.status === 401) {
    sessionP = null; // expired or tampered cookie: get a fresh one and retry once
    await session();
    r = await send(path, init);
  }
  return parse<T>(r);
}

export function recommend(likes: string[], signal?: AbortSignal, k = 10): Promise<RecResponse> {
  return request("/recommend", { method: "POST", body: JSON.stringify({ likes, k }), signal });
}

export function trending(signal?: AbortSignal, k = 10): Promise<RecResponse> {
  return request(`/trending?k=${k}`, { signal });
}

// Fire and forget: keepalive lets a click still go out while the page navigates away.
export function sendFeedback(event: "impression" | "click", requestId: string, repo: string): void {
  session()
    .then(() =>
      send("/feedback", { method: "POST", body: JSON.stringify({ event, request_id: requestId, repo }), keepalive: true }),
    )
    .catch(() => {});
}
