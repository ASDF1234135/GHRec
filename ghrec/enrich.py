"""Repo metadata enrichment via the GitHub GraphQL API.
Usage: GITHUB_TOKEN=... python -m ghrec.enrich --root data [--min-events 3] [--limit 5000]
Writes <root>/repo_meta/repo_meta.parquet as an append-only history (one row per fetch), so training can look up
what was known at a past date. Repos fetched within 7 days are skipped; on a rate limit, or a temporary error that
outlasts the retries, the job saves what it has and stops, so the next run resumes. Missing/deleted repos are cached
as null rows (not refetched). Exits with NOTHING_FETCHED if repos were due but none could be fetched."""
import argparse, http.client, json, os, re, time, urllib.error, urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl

API = "https://api.github.com/graphql"
NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")  # also keeps untrusted names out of the query text
BATCH, TTL_DAYS = 50, 7
RETRY_WAITS = (5, 15, 45)  # seconds before each retry of a temporary error
NOTHING_FETCHED = 3  # exit code; the daily job (infra/modules/data_platform) finishes its other steps, then fails with it
FIELDS = ('primaryLanguage { name } repositoryTopics(first: 10) { nodes { topic { name } } } description createdAt '
          'readme: object(expression: "HEAD:README.md") { ... on Blob { text } }')
SCHEMA = {"repo": pl.String, "language": pl.String, "topics": pl.List(pl.String), "description": pl.String,
          "created_at": pl.Datetime("us"), "readme_head": pl.String, "fetched_at": pl.Datetime("us")}


class RateLimited(Exception):
    """GitHub is not answering for now: a rate limit, or a temporary error that outlasted the retries."""


def post(query: str) -> dict:
    token = os.environ["GITHUB_TOKEN"]
    req = urllib.request.Request(API, json.dumps({"query": query}).encode(), {
        "Authorization": f"bearer {token}", "User-Agent": "ghrec-enrich", "Content-Type": "application/json"})
    for wait in (*RETRY_WAITS, None):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            after, left = e.headers.get("Retry-After"), e.headers.get("X-RateLimit-Remaining")
            err = f"HTTP {e.code} {e.reason} (Retry-After: {after}, X-RateLimit-Remaining: {left})"
            if e.code in (403, 429):  # the hourly limit outlasts any retry; only a short Retry-After is worth waiting for
                wait = int(after) if wait and after and after.isdigit() and int(after) <= 60 else None
            elif e.code not in (502, 503, 504):
                raise
        except (OSError, http.client.HTTPException) as e:  # timeout, DNS, dropped connection
            err = repr(e)
        print(f"GitHub request failed: {err}; " + ("giving up" if wait is None else f"retrying in {wait}s"), flush=True)
        if wait is None:
            raise RateLimited(err)
        time.sleep(wait)


def _fetch(chunk: list[str], post_fn, now) -> tuple[list[dict], int | None]:
    body = " ".join(f"r{j}: repository(owner: {json.dumps(r.split('/')[0])}, name: {json.dumps(r.split('/')[1])}) {{ {FIELDS} }}"
                    for j, r in enumerate(chunk))
    resp = post_fn(f"query {{ rateLimit {{ remaining }} {body} }}")
    errs = resp.get("errors") or []
    if any(e.get("type") == "RATE_LIMITED" for e in errs):
        raise RateLimited("rate limited")
    data = resp.get("data")
    if data is None:
        raise RuntimeError(f"GraphQL error: {errs}")
    # a null row means "gone" and drop_spam() removes the repo, so a temporary error must not produce one
    failed = {e["path"][0] for e in errs if e.get("path") and e.get("type") != "NOT_FOUND"}
    if failed:
        print(f"{len(failed)} repos had temporary errors: {dict(Counter(e.get('type') for e in errs if e.get('type') != 'NOT_FOUND'))}")
    rows = []
    for j, repo in enumerate(chunk):
        n = data.get(f"r{j}")  # None = deleted/private repo (NOT_FOUND)
        if n is None and f"r{j}" in failed:
            continue  # retried on the next run
        row = dict.fromkeys(SCHEMA)
        row.update(repo=repo, fetched_at=now)
        if n:
            row.update(
                language=(n.get("primaryLanguage") or {}).get("name"),
                topics=[t["topic"]["name"] for t in n["repositoryTopics"]["nodes"]],
                description=n.get("description"),
                created_at=datetime.fromisoformat(n["createdAt"].replace("Z", "+00:00")).replace(tzinfo=None),
                readme_head=((n.get("readme") or {}).get("text") or "")[:500])
        rows.append(row)
    return rows, (data.get("rateLimit") or {}).get("remaining")


def _save(old: pl.DataFrame, rows: list[dict], path: Path) -> None:
    new = pl.DataFrame(rows, schema=SCHEMA)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.concat([old, new]).write_parquet(path)  # append: keep earlier fetches for as-of lookups


def enrich(repos: list[str], path: Path, post_fn=post, now: datetime | None = None, limit: int | None = None,
           batch: int = BATCH) -> dict:
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    old = pl.read_parquet(path) if path.exists() else pl.DataFrame(schema=SCHEMA)
    last = old.group_by("repo").agg(pl.col("fetched_at").max())
    fresh = set(last.filter(pl.col("fetched_at") > now - timedelta(days=TTL_DAYS))["repo"])
    todo = [r for r in dict.fromkeys(repos) if r not in fresh and NAME.match(r)][:limit]
    done = 0
    try:
        for i in range(0, len(todo), batch):
            rows, remaining = _fetch(todo[i:i + batch], post_fn, now)
            _save(pl.read_parquet(path) if path.exists() else old, rows, path)  # save per batch = resume point
            done += len(rows)
            if remaining is not None and remaining < batch:
                break
    except RateLimited as e:
        print(f"stopped early: {e}")  # progress is already saved after every batch
    return {"requested": len(todo), "fetched": done, "remaining": len(todo) - done}


def select_repos(root: Path, min_events: int) -> list[str]:
    ev = pl.read_parquet(root / "raw_events/date=*/events.parquet")  # QA tolerates a few null repo rows; dropped below
    return ev.drop_nulls("repo").group_by("repo").len().filter(pl.col("len") >= min_events).sort("len", descending=True)["repo"].to_list()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="data"); ap.add_argument("--min-events", type=int, default=3)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--snapshot", help="snapshot dir: enrich only the repos the model actually uses")
    a = ap.parse_args()
    root = Path(a.root)
    repos = (pl.concat([pl.read_parquet(f) for f in Path(a.snapshot).glob("*.parquet")])["repo"].unique().to_list()
             if a.snapshot else select_repos(root, a.min_events))
    r = enrich(repos, root / "repo_meta/repo_meta.parquet", limit=a.limit)
    print(r)
    if r["requested"] and not r["fetched"]:
        raise SystemExit(NOTHING_FETCHED)
