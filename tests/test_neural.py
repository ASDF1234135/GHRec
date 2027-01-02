import pickle
from datetime import datetime

import numpy as np
import polars as pl
import pytest

from ghrec.data import clean, prepare, split, synthetic
from ghrec.neural import LightGCN, TwoTower
from ghrec.pipeline import Pipeline

T = datetime(2026, 11, 8)


def _toy():
    """Two groups of repos that never share a user."""
    rng = np.random.default_rng(0)
    rows = [(u, int(i)) for u in range(60) for i in rng.choice(10, 4, replace=False) + 10 * (u % 2)]
    return pl.DataFrame(rows, schema=["u", "i"], orient="row")


def _models(**kw):
    return [LightGCN(dim=16, batch=64, **kw), TwoTower([f"o{i}/r{i}" for i in range(20)], dim=16, batch=64, **kw)]


@pytest.mark.parametrize("j", [0, 1])
def test_learns_groups_masks_history_and_is_reproducible(j):
    pytest.importorskip("torch")
    a, b = _models(epochs=60)[j], _models(epochs=60)[j]
    a.fit(_toy(), 20); b.fit(_toy(), 20)
    got = list(a.retrieve({0, 1}, 8))
    assert len(got) == 8 and set(got) <= set(range(2, 10))  # same group, history left out
    assert a.retrieve(set(), 5) == {}
    assert a.retrieve({0, 1}, 8) == b.retrieve({0, 1}, 8)
    assert pickle.loads(pickle.dumps(a)).retrieve({0, 1}, 8) == a.retrieve({0, 1}, 8)


def test_unknown_parameter_is_rejected():
    with pytest.raises(TypeError):
        LightGCN(epoch=3)


def test_two_tower_ignores_text_fetched_after_asof():
    repos = ["a/x", "b/y", "c/z"]
    row = lambda repo, day, desc: {"repo": repo, "language": "Go", "topics": ["cli"], "description": desc, "readme_head": "", "fetched_at": datetime(2026, 11, day)}
    old = [row(r, 1, "tool kit") for r in repos]
    new = [row("a/x", 5, "tool kit web web server"), row("b/y", 5, "web server")]
    m, n = TwoTower(repos), TwoTower(repos)
    m.set_text(pl.DataFrame(old + new), datetime(2026, 11, 2)); n.set_text(pl.DataFrame(old), None)
    assert np.allclose(m.F, n.F)
    n.set_text(pl.DataFrame(old + new), None)
    assert m.F.shape != n.F.shape or not np.allclose(m.F, n.F)


def test_pipeline_uses_neural_candidates():
    pytest.importorskip("torch")
    df, repos = prepare(clean(synthetic(T)), T)
    seg = split(df, T)
    p = Pipeline(repos, {"item_knn": 20, "trending": 20, "owner": 20, "lightgcn": 20, "two_tower": 20})
    for r in p.retrievers[3:]:
        r.epochs = 1
    p.fit(seg["retr"], seg["rank"])
    recs = p.recommend(repos[:3], 10)
    assert recs and any({"lightgcn", "two_tower"} & set(r["sources"]) for r in recs)
