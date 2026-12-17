import time

import numpy as np


def _ndcg(ranked, rel_n, rel, k=10) -> float:
    dcg = sum(1 / np.log2(r + 2) for r, x in enumerate(ranked[:k]) if x in rel)
    return dcg / sum(1 / np.log2(r + 2) for r in range(min(rel_n, k)))


def _ci(d, n=1000, seed=0):
    """95% bootstrap interval of the mean of d."""
    if len(d) < 2:
        return 0.0, 0.0
    means = np.random.default_rng(seed).choice(d, (n, len(d))).mean(1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def evaluate(pipe, hist_df, test_df) -> dict:
    """hist_df/test_df have user, repo columns. Relevant = test repos not already in history.
    Repos unknown to the model still count as misses, so champion/challenger are compared fairly."""
    hist = {u: set(g["repo"]) for (u,), g in hist_df.group_by("user")}
    extra = pipe.retrievers[2:]  # owner, and als when enabled: reported standalone too
    out = {"e2e": [], "pop": [], "knn": [], "recall": [], **{r.name: [] for r in extra}}
    lat = []
    knn, trend = pipe.retrievers[:2]  # the two standalone baselines
    for (u,), g in test_df.group_by("user", maintain_order=True):
        h = hist.get(u)
        rel = set(g["repo"]) - (h or set())
        if not h or not rel:
            continue
        t0 = time.perf_counter()
        recs = [r["repo"] for r in pipe.recommend(h, 10)]
        lat.append((time.perf_counter() - t0) * 1000)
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
    return {**vs, "e2e_minus_knn": float(d.mean()) if len(d) else 0.0, "e2e_minus_knn_lo": lo, "e2e_minus_knn_hi": hi,
            **{f"{r.name}_ndcg@10": m(r.name) for r in extra}, "e2e_ndcg@10": m("e2e"), "popularity_ndcg@10": m("pop"), "item_knn_ndcg@10": m("knn"),
            "candidate_recall": m("recall"), "n_users": len(lat),
            "p99_ms": float(np.percentile(lat, 99)) if lat else 0.0}
