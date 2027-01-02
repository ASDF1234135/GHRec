"""Daily data and model health check, run after the job's last s3sync push:
python -m ghrec.monitor --root data   -> <root>/reports/monitor/<latest day>.json
With DATA_BUCKET set (the ECS job) it also uploads that report and publishes CloudWatch metrics (namespace GHRec, dimension Env).
The model age is that of the model the API at SITE_URL serves, not of the newest one in S3, which may still wait for its PR."""
import argparse, json, os, time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

import numpy as np
import polars as pl

# Drift is not reported when either week has fewer days than this: on prod history (2026-09 to 12) sparser weeks
# scored up to 0.12, the rest stayed under 0.05. The alarm threshold (0.1) is in infra/modules/data_platform.
MIN_DAYS = 4


def psi(a: pl.Series, b: pl.Series) -> float | None:
    """Population stability index of two categorical samples (0 = same mix; 0.1 is usually read as a moderate shift)."""
    a, b = a.drop_nulls(), b.drop_nulls()
    if not len(a) or not len(b):
        return None
    n = a.alias("x").value_counts(name="a").join(b.alias("x").value_counts(name="b"), on="x", how="full").select(
        pl.col("a", "b").fill_null(0) + 0.5).to_numpy()  # +0.5: a category missing from one side must not give log(0)
    p, q = (n / n.sum(axis=0)).T
    return float(((p - q) * np.log(p / q)).sum())


def _mix(s: pl.Series) -> dict:
    s = s.drop_nulls()
    return {k: round(n / len(s), 4) for k, n in s.value_counts(sort=True).head(20).iter_rows()}


def report(root: Path) -> dict | None:
    """None if there are no events at all; a single metric is None when its history is missing."""
    files = {date.fromisoformat(p.parent.name[5:]): p for p in root.glob("raw_events/date=*/events.parquet")}
    if not files:
        return None
    day = max(files)

    def load(first: int, last: int) -> tuple[int, pl.DataFrame]:
        """Days present and their events, from `first` to `last` days before the latest day (inclusive)."""
        fs = [files[d] for n in range(last, first + 1) if (d := day - timedelta(days=n)) in files]
        ev = pl.concat([pl.read_parquet(f, columns=["repo", "type"]) for f in fs]) if fs else pl.DataFrame(schema={"repo": pl.String, "type": pl.String})
        return len(fs), ev.join(lang, on="repo", how="left")

    meta = root / "repo_meta/repo_meta.parquet"
    lang = (pl.read_parquet(meta, columns=["repo", "language", "fetched_at"]).sort("fetched_at").unique("repo", keep="last").select("repo", "language")
            if meta.exists() else pl.DataFrame(schema={"repo": pl.String, "language": pl.String}))
    _, today = load(0, 0)
    n_prior, prior = load(7, 1)
    n_cur, cur = load(6, 0)
    n_prev, prev = load(13, 7)

    repos = today.select("repo").drop_nulls().unique()
    older = [f for d, f in files.items() if d < day]
    new = repos.lazy().join(pl.scan_parquet(older).select("repo"), on="repo", how="anti").collect().height if older else None
    drift = {c: psi(cur[c], prev[c]) if min(n_cur, n_prev) >= MIN_DAYS else None for c in ("type", "language")}
    mean = prior.height / n_prior if n_prior else None
    return {
        "date": str(day),
        "events": today.height,
        "events_prior_7d_mean": mean,
        "events_ratio": today.height / mean if mean else None,
        "new_repo_share": new / repos.height if new is not None and repos.height else None,
        "history_days": len(older),
        "type_mix": _mix(today["type"]),
        "language_mix": _mix(today["language"]),
        "language_coverage": today["language"].is_not_null().mean(),
        "drift_days": [n_cur, n_prev],
        "drift": drift,
        "drift_score": max((v for v in drift.values() if v is not None), default=None),
    }


def model_age(site: str, now: datetime, tries=3, wait=15) -> float:
    """Days since the model behind <site>/api/health was trained. Retries, because a cold start can outlast one request."""
    for left in reversed(range(tries)):
        try:
            with urlopen(f"{site}/api/health", timeout=60) as r:
                return (now - datetime.fromisoformat(json.load(r)["artifact_time"])).total_seconds() / 86400
        except OSError:
            if not left:
                raise
            time.sleep(wait)


def metric_data(r: dict, env: str) -> list[dict]:
    names = {"EventCount": "events", "EventRatio7d": "events_ratio", "NewRepoShare": "new_repo_share",
             "DriftScore": "drift_score", "ModelAgeDays": "model_age_days"}
    return [{"MetricName": m, "Dimensions": [{"Name": "Env", "Value": env}], "Value": float(r[k])}
            for m, k in names.items() if r.get(k) is not None]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="data")
    root = Path(ap.parse_args().root)
    r = report(root)
    if r is None:
        raise SystemExit("no events to monitor")  # non-zero, so the task-failed alert fires
    failed = None
    key, bucket = f"reports/monitor/{r['date']}.json", os.environ.get("DATA_BUCKET")
    if bucket:
        import boto3  # imported here so local runs need no AWS SDK

        s3 = boto3.resource("s3").Bucket(bucket)
        try:
            r["model_age_days"] = model_age(os.environ["SITE_URL"], datetime.now(timezone.utc))
        except Exception as e:  # publish the other metrics first, then fail below so the alert fires
            failed = e
    text = json.dumps(r, indent=1)
    (root / key).parent.mkdir(parents=True, exist_ok=True)
    (root / key).write_text(text)
    print(text)
    if bucket:
        s3.put_object(Key=key, Body=text.encode(), ContentType="application/json")
        boto3.client("cloudwatch").put_metric_data(Namespace="GHRec", MetricData=metric_data(r, os.environ["GHREC_ENV"]))
    if failed:
        raise SystemExit(f"model age unknown: {failed!r}")
