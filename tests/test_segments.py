from datetime import datetime, timedelta

import polars as pl

from ghrec.eval import evaluate
from ghrec.gate import gate

T = datetime(2026, 11, 8)


class _R:
    name = "x"

    def retrieve(self, hist, k):
        return {}


class _Pipe:
    """Always recommends the same list, so every segment NDCG is hand-checkable."""

    def __init__(self, recs):
        self.repos, self.recs, self.retrievers = recs, recs, [_R(), _R()]

    def recommend(self, h, k):
        return [{"repo": r} for r in self.recs]

    def hist_idx(self, h):
        return set()

    def candidates(self, hist):
        return {}


def _hist():
    rows = [("heavy", f"o/old{i}", T - timedelta(days=60)) for i in range(11)]
    rows += [("light", "o/old0", T - timedelta(days=60)), ("other", "o/fresh", T - timedelta(days=1))]
    return pl.DataFrame(rows, schema=["user", "repo", "ts"], orient="row")


def test_segments():
    test = pl.DataFrame({"user": ["heavy", "light", "nobody"], "repo": ["o/fresh", "o/rare", "o/rare"]})
    lang = {**{f"o/old{i}": f"L{i % 5}" for i in range(11)}, "o/rare": "COBOL", "o/fresh": None}
    m = evaluate(_Pipe(["o/fresh"]), _hist(), test, lang)
    # new_user: light (1 repo, miss) and the zero-history user (miss); heavy has 11
    assert (m["new_user_n"], m["new_user_ndcg@10"]) == (2, 0.0)
    # new_repo: heavy hits o/fresh; light misses o/rare (never seen in history)
    assert (m["new_repo_n"], m["new_repo_ndcg@10"]) == (2, 0.5)
    assert (m["tail_lang_n"], m["tail_lang_ndcg@10"]) == (1, 0.0)
    assert m["n_users"] == 2 and m["e2e_ndcg@10"] == 0.5  # headline population excludes zero history


def test_segments_without_ts_or_language():
    m = evaluate(_Pipe(["o/fresh"]), _hist().drop("ts"), pl.DataFrame({"user": ["heavy"], "repo": ["o/fresh"]}))
    assert m["new_repo_n"] == m["tail_lang_n"] == 0


BASE = {"p99_ms": 1, "e2e_ndcg@10": 0.2, "item_knn_ndcg@10": 0.1,
        "new_user_ndcg@10": 0.1, "new_user_n": 100, "new_repo_ndcg@10": 0.1, "new_repo_n": 100}
CHAMP = {**BASE, "e2e_ndcg@10": 0.15}


def test_gate_segment_regression():
    for s in ("new_user", "new_repo"):
        assert gate({**BASE, f"{s}_ndcg@10": 0.097}, CHAMP) == (False, f"{s} segment regressed more than 2%")
        assert gate({**BASE, f"{s}_ndcg@10": 0.099}, CHAMP) == (True, "ok")
    drop = {**BASE, "new_user_ndcg@10": 0.05}
    assert gate({**drop, "new_user_minus_champion_hi": 0.01}, CHAMP) == (True, "ok")  # the interval includes "no change"
    assert gate({**drop, "new_user_minus_champion_hi": -0.01}, CHAMP)[0] is False
    assert gate({**BASE, "new_user_ndcg@10": 0.0, "new_user_n": 29}, CHAMP) == (True, "ok")  # too few users
    assert gate({**BASE, "new_user_ndcg@10": 0.0}) == (True, "ok")  # no champion


def test_gate_accepts_old_metrics_json():
    old = {"e2e_ndcg@10": 0.105, "item_knn_ndcg@10": 0.107, "p99_ms": 18.4}  # inline: the retrain PR rewrites deploy/production.json
    assert gate({**BASE, "e2e_ndcg@10": 0.2}, old) == (True, "ok")
