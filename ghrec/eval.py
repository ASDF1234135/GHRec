import time
from collections import Counter
from datetime import timedelta

import numpy as np
import polars as pl

LOW_HISTORY = 1  # "new user": at most this many repos in history (on 2026-12 data: ~10% of test users)
NEW_REPO_DAYS = 30  # "new repo": first seen within this many days of the end of history, or never
HEAD_LANGS = 5  # languages outside the top N by history interactions are "cold / long tail"


def _ndcg(ranked, rel_n, rel, k=10) -> float:
    dcg = sum(1 / np.log2(r + 2) for r, x in enumerate(ranked[:k]) if x in rel)
    return dcg / sum(1 / np.log2(r + 2) for r in range(min(rel_n, k)))


def _ci(d, n=1000, seed=0):
    """95% bootstrap interval of the mean of d."""
    if len(d) < 2:
        return 0.0, 0.0
    means = np.random.default_rng(seed).choice(d, (n, len(d))).mean(1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def evaluate(pipe, hist_df, test_df, lang: dict | None = None, per_user: dict | None = None) -> dict:
    """hist_df/test_df have user, repo columns. Relevant = test repos not already in history.
    Repos unknown to the model still count as misses, so champion/challenger are compared fairly.
    Segments (<name>_ndcg@10, <name>_n users) depend only on the data and `lang` (repo -> language), never on
    the model, so champion and challenger are scored on the same users. new_repo needs hist_df["ts"] and
    tail_lang needs `lang`; otherwise their n is 0. Segment NDCG counts only that segment's relevant repos.
    per_user, if given, receives each segment's NDCG list; the user order is the same for every model, so lists can be paired."""
    hist = {u: set(g["repo"]) for (u,), g in hist_df.group_by("user")}
    extra = pipe.retrievers[2:]  # owner, and als when enabled: reported standalone too
    out = {"e2e": [], "pop": [], "knn": [], "recall": [], **{r.name: [] for r in extra}}
    lat = []
    old = None  # repos that are not new
    if "ts" in hist_df.columns and hist_df.height:
        first = hist_df.group_by("repo").agg(pl.col("ts").min())
        old = set(first.filter(pl.col("ts") < hist_df["ts"].max() - timedelta(days=NEW_REPO_DAYS))["repo"])
    lang = {r: l for r, l in (lang or {}).items() if l}
    head = {l for l, _ in Counter(lang[r] for r in hist_df["repo"] if r in lang).most_common(HEAD_LANGS)}
    segs = {"new_user": [], "new_repo": [], "tail_lang": []}
    knn, trend = pipe.retrievers[:2]  # the two standalone baselines
    for (u,), g in test_df.group_by("user", maintain_order=True):
        h = hist.get(u, set())
        rel = set(g["repo"]) - h
        if not rel:
            continue
        t0 = time.perf_counter()
        recs = [r["repo"] for r in pipe.recommend(h, 10)]
        ms = (time.perf_counter() - t0) * 1000
        if len(h) <= LOW_HISTORY:
            segs["new_user"].append(_ndcg(recs, len(rel), rel))
        if not h:  # cold start counts only in new_user, so the headline metrics keep their population
            continue
        lat.append(ms)
        for name, part in (("new_repo", rel - old if old is not None else set()),
                           ("tail_lang", {r for r in rel if r in lang and lang[r] not in head})):
            if part:
                segs[name].append(_ndcg(recs, len(part), part))
        hi = pipe.hist_idx(h)
        top = lambda r: [pipe.repos[i] for i in r.retrieve(hi, 10)]  # dict order = score order
        out["e2e"].append(_ndcg(recs, len(rel), rel))
        out["knn"].append(_ndcg(top(knn), len(rel), rel))
        out["pop"].append(_ndcg(top(trend), len(rel), rel))
        for r in extra:
            out[r.name].append(_ndcg(top(r), len(rel), rel))
        out["recall"].append(len({pipe.repos[i] for i in pipe.candidates(hi)} & rel) / len(rel))
    m = lambda k: float(np.mean(out[k])) if out[k] else 0.0
    d = np.array(out["e2e"]) - np.array(out["knn"])  # per-user paired difference, bootstrapped over users
    lo, hi = _ci(d)
    vs = {}  # paired e2e minus each extra retriever (ALS), same bootstrap
    for r in extra:
        dr = np.array(out["e2e"]) - np.array(out[r.name]); l, h = _ci(dr)
        vs |= {f"e2e_minus_{r.name}": float(dr.mean()) if len(dr) else 0.0, f"e2e_minus_{r.name}_lo": l, f"e2e_minus_{r.name}_hi": h}
    if per_user is not None:
        per_user.update(segs)
    for name, v in segs.items():
        vs |= {f"{name}_ndcg@10": float(np.mean(v)) if v else 0.0, f"{name}_n": len(v)}
    return {**vs, "e2e_minus_knn": float(d.mean()) if len(d) else 0.0, "e2e_minus_knn_lo": lo, "e2e_minus_knn_hi": hi,
            **{f"{r.name}_ndcg@10": m(r.name) for r in extra}, "e2e_ndcg@10": m("e2e"), "popularity_ndcg@10": m("pop"), "item_knn_ndcg@10": m("knn"),
            "candidate_recall": m("recall"), "n_users": len(lat),
            "p99_ms": float(np.percentile(lat, 99)) if lat else 0.0}
