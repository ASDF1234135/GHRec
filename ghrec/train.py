"""Build snapshot, train challenger, evaluate challenger vs champion on the same snapshot, promote via gate.
Usage: python -m ghrec.train [--root data | --synthetic] [--T 2026-11-08] [--artifacts artifacts]"""
import argparse, json, os, sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from .data import SPANS, clean, drop_spam, prepare, snapshot_version, split, synthetic
from .eval import _ci, evaluate
from .gate import GATED_SEGMENTS, gate
from .pipeline import Pipeline


def run(df: pl.DataFrame, T: datetime, artifacts: Path, prod_json: Path | None = None,
        spans=SPANS, k=(5, 10), snapshots: Path | None = None, meta: pl.DataFrame | None = None, quotas: dict | None = None,
        models_uri: str | None = None) -> dict:
    if meta is not None:
        df = drop_spam(df, meta)
    df = clean(df, *k, cutoff=T - timedelta(days=spans[3]))
    df = df.sort("user", "repo")  # clean() leaves group_by order, which varies per run and changes group and row order downstream
    version = snapshot_version(df, T)
    df, repos = prepare(df, T)
    seg = split(df, T, spans)
    if snapshots:
        out = snapshots / version
        out.mkdir(parents=True, exist_ok=True)
        for name, part in seg.items():
            part.write_parquet(out / f"{name}.parquet")
        (out / "manifest.json").write_text(json.dumps({"version": version, "T": T.isoformat(), "spans": spans,
                                                       "k_core": k, "rows": {n: p.height for n, p in seg.items()}}))
    chal = Pipeline(repos, quotas)
    if meta is not None:
        chal.set_meta(meta, T, asof=T - timedelta(days=spans[1]))  # ranker-segment start
        for r in chal.retrievers:
            if hasattr(r, "set_text"):  # shortcut: text may postdate the ranker segment, never the test week; use spans[1] once metadata goes back that far
                r.set_text(meta, T - timedelta(days=spans[3]))
    chal.fit(seg["retr"], seg["rank"])
    hist = pl.concat([seg["retr"], seg["rank"], seg["valid"]])
    chal.refit(hist)  # ranker learned on retr->rank; serve with everything before the test week
    # segment labels only, not model features, so the latest fetched language is fine
    lang = None if meta is None else dict(meta.sort("fetched_at").select("repo", "language").iter_rows())
    mu, cu = {}, {}  # segment NDCG per user
    m = evaluate(chal, hist, seg["test"], lang, mu)
    champ_path, cm = artifacts / "champion.pkl", None
    if champ_path.exists():
        cm = evaluate(Pipeline.load(champ_path), hist, seg["test"], lang, cu)
        for s in GATED_SEGMENTS:
            lo, hi = _ci(np.array(mu[s]) - np.array(cu[s]))
            m |= {f"{s}_minus_champion_lo": lo, f"{s}_minus_champion_hi": hi}
    ok, why = gate(m, cm)
    if ok:
        artifacts.mkdir(parents=True, exist_ok=True)
        chal.save(champ_path)
        if prod_json:
            prod_json.parent.mkdir(parents=True, exist_ok=True)
            v = Pipeline.load(champ_path).version
            model = f"{models_uri}/{v}/champion.pkl" if models_uri else str(champ_path)
            prod_json.write_text(json.dumps({"version": v, "snapshot": T.date().isoformat(), "model": model, "metrics": m}, indent=2) + "\n")
    res = {"snapshot": version, "n_repos": len(repos), "rows": {n: p.height for n, p in seg.items()}, "promoted": ok, "reason": why, "challenger": m, "champion": cm}
    if os.environ.get("MLFLOW_TRACKING_URI"):
        _log_mlflow(res, T, spans, k, meta is not None, champ_path if ok else None)
    return res


def _log_mlflow(res: dict, T: datetime, spans, k, with_meta: bool, model_path: Path | None) -> None:
    """One run per training; the `snapshot` tag lets the leaderboard compare only runs on the same snapshot."""
    import mlflow  # optional dependency: pip install ".[mlflow]"

    sys.stdout.reconfigure(errors="replace")  # MLflow prints an emoji when a run ends; a cp950/cp1252 Windows console would crash

    mlflow.set_experiment("ghrec")
    with mlflow.start_run(run_name=res["snapshot"]):
        mlflow.set_tags({"snapshot": res["snapshot"], "promoted": str(res["promoted"]), "gate_reason": res["reason"]})
        mlflow.log_params({"T": T.date().isoformat(), "spans": list(spans), "k_core": list(k), "with_meta": with_meta})
        name = lambda prefix, key: f"{prefix}_{key.replace('@', '_at_')}"  # '@' is not allowed in metric names
        mlflow.log_metrics({name("challenger", n): v for n, v in res["challenger"].items()})
        if res["champion"]:
            mlflow.log_metrics({name("champion", n): v for n, v in res["champion"].items()})
        if model_path:
            mlflow.log_artifact(str(model_path))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="data"); ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--T", default=datetime.utcnow().date().isoformat()); ap.add_argument("--artifacts", default="artifacts")
    ap.add_argument("--spans", default="90,21,14,7", help="days before T where retr,rank,valid,test start")
    ap.add_argument("--k", default="5,10", help="k-core: min user, min repo interactions")
    ap.add_argument("--no-meta", action="store_true", help="ignore repo_meta.parquet (for A/B comparison)")
    ap.add_argument("--als", type=int, default=0, help="ALS candidate quota (0 = off)")
    ap.add_argument("--lightgcn", type=int, default=0, help='LightGCN candidate quota (0 = off; needs pip install ".[neural]")')
    ap.add_argument("--two-tower", type=int, default=0, help='two-tower candidate quota (0 = off; needs pip install ".[neural]")')
    ap.add_argument("--models-uri", help="where the caller uploads a promoted model; production.json then points to <uri>/<version>/champion.pkl")
    a = ap.parse_args()
    T = datetime.fromisoformat(a.T)
    mp = Path(a.root) / "repo_meta/repo_meta.parquet"
    meta = pl.read_parquet(mp) if mp.exists() and not a.synthetic and not a.no_meta else None
    df = synthetic(T) if a.synthetic else pl.read_parquet(f"{a.root}/raw_events/date=*/events.parquet")
    res = run(df, T, Path(a.artifacts), Path("deploy/production.json"), tuple(map(int, a.spans.split(","))),
              tuple(map(int, a.k.split(","))), Path("snapshots"), meta,
              {"item_knn": 1000, "trending": 100, "owner": 200, **{n: q for n, q in (("als", a.als), ("lightgcn", a.lightgcn), ("two_tower", a.two_tower)) if q}}, a.models_uri)
    print(json.dumps(res, indent=2))
