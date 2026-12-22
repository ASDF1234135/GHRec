// Load test for the three traffic groups in docs/spec.md. Usage: loadtest/README.md
import http from "k6/http";
import { Rate, Trend } from "k6/metrics";

const env = (name, fallback) => Number(__ENV[name] || fallback);
const BASE = (__ENV.BASE_URL || "").replace(/\/+$/, "");
if (!BASE) throw new Error("BASE_URL is required, e.g. http://host.docker.internal:8000 or https://<site>/api");
const RATE = env("RATE", 1); // requests per second; the default stays under the service's 60 per minute per IP
const SHARES = { history: env("SHARE_HISTORY", 50), new_user: env("SHARE_NEW", 30), public: env("SHARE_PUBLIC", 20) };

// 429 is the limiter doing its job, not a service error, and its fast replies would flatter p99: it gets its own metric.
const latency = new Trend("latency", true);
const errors = new Rate("errors");
const limited = new Rate("rate_limited");

const thresholds = {
  latency: ["p(99)<200"],
  errors: ["rate<0.001"],
  rate_limited: ["rate<0.01"], // above this the run measured the limiter, not the service
};
for (const g in SHARES) if (SHARES[g] > 0) thresholds[`latency{group_name:${g}}`] = ["p(99)<200"];

// Few enough users that each sends at least every ~2 s: uvicorn closes connections idle for 5 s, and a POST that meets the close fails.
const VUS = RATE + 1;

export const options = {
  scenarios: {
    mix: { executor: "constant-arrival-rate", rate: RATE, timeUnit: "1s", duration: __ENV.DURATION || "1m", preAllocatedVUs: VUS },
  },
  noCookiesReset: true, // one VU = one user: keep its session cookie between iterations
  summaryTrendStats: ["avg", "p(50)", "p(95)", "p(99)", "max"],
  thresholds,
};

function send(method, path, group_name, body) {
  const r = http.request(method, BASE + path, body && JSON.stringify(body), {
    headers: body ? { "Content-Type": "application/json" } : {},
    tags: { group_name, name: path.replace(/^\/similar\/.*/, "/similar") }, // one series per route, not per repo
  });
  limited.add(r.status === 429);
  if (r.status !== 429) {
    errors.add(r.status !== 200, { group_name });
    latency.add(r.timings.duration, { group_name });
  }
  return r;
}

// Repo names the model knows; unknown ones are ignored by /recommend and would only exercise the trending fallback.
export function setup() {
  const items = (path) => {
    const r = http.get(BASE + path, { tags: { name: "setup" } });
    if (r.status !== 200) throw new Error(`setup: GET ${path} returned ${r.status} ${r.error}`);
    return r.json("items").map((i) => i.repo);
  };
  const seeds = items("/trending?k=50");
  if (!seeds.length) throw new Error("setup: /trending is empty");
  return [...new Set(seeds.concat(...seeds.slice(0, 10).map((s) => items(`/similar/${s}?k=50`))))];
}

const pick = (list, n) => Array.from({ length: n }, () => list[Math.floor(Math.random() * list.length)]);
const between = (lo, hi) => lo + Math.floor(Math.random() * (hi - lo + 1));
let signedIn = false;

function recommend(group, repos, n) {
  if (!signedIn) signedIn = send("POST", "/auth/session", "session").status === 200;
  if (signedIn) send("POST", "/recommend", group, { likes: [...new Set(pick(repos, n))], k: 10 });
}

export default function (repos) {
  const x = Math.random() * (SHARES.history + SHARES.new_user + SHARES.public);
  if (x < SHARES.history) recommend("history", repos, between(20, 50));
  else if (x < SHARES.history + SHARES.new_user) recommend("new_user", repos, between(1, 3));
  else send("GET", Math.random() < 0.5 ? "/trending" : `/similar/${pick(repos, 1)[0]}`, "public");
}
