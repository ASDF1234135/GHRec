"""Three-stage pipeline: multi-route recall -> LightGBM LambdaRank -> rule rerank."""
import hashlib, os, pickle
from datetime import datetime, timezone

import numpy as np
from lightgbm import LGBMRanker

from .neural import LightGCN, TwoTower
from .rerank import owner_dedup
from .retrieval import ALS, ItemKNN, Owner, Trending, _top


class Pipeline:
    def __init__(self, repos: list[str], quotas=None):
        self.repos, self.r2i = repos, {r: i for i, r in enumerate(repos)}
        self.quotas = quotas or {"item_knn": 1000, "trending": 100, "owner": 200}
        self.retrievers = [ItemKNN(), Trending(), Owner(repos)] + ([ALS()] if "als" in self.quotas else [])
        self.retrievers += ([LightGCN()] if "lightgcn" in self.quotas else []) + ([TwoTower(repos)] if "two_tower" in self.quotas else [])
        self.ranker = None
        n = len(repos)  # repo metadata (see set_meta); zeros/empty when not enriched
        self.lang, self.topics, self.age, self.has_meta = np.full(n, -1), [frozenset()] * n, np.zeros(n), np.zeros(n)
        self.latest_lang = self.lang.copy()  # only filters /trending?language=; never a ranker feature, so it ignores `asof`
        self.lang_names = []  # lang code -> GitHub language name

    def set_meta(self, meta, T, asof=None):
        """meta: ghrec.enrich history. created_at never changes, so age is always safe; language and topics do
        change, so only fetches made at or before `asof` (default T) are used. Star counts are never used."""
        asof, langs = asof or T, {}
        for r in meta.sort("fetched_at").iter_rows(named=True):
            i = self.r2i.get(r["repo"])
            if i is None or r["created_at"] is None:
                continue
            self.age[i], self.has_meta[i] = max(0, (T - r["created_at"]).days) / 365, 1
            code = langs.setdefault(r["language"], len(langs)) if r["language"] else -1
            self.latest_lang[i] = code
            if r["fetched_at"] <= asof:
                self.lang[i] = code
                self.topics[i] = frozenset(r["topics"] or [])
        self.lang_names = list(langs)

    def hist_idx(self, names) -> set[int]:
        return {self.r2i[n] for n in names if n in self.r2i}  # unknown repos are ignored

    def candidates(self, hist) -> dict:
        c = {}
        for r in self.retrievers:
            sc = sorted(r.retrieve(hist, self.quotas[r.name]).items(), key=lambda x: -x[1])
            for rank, (i, s) in enumerate(sc):
                c.setdefault(i, {})[r.name] = (s, rank)
        return c

    def _feats(self, c, hist):
        ids = list(c)
        hl = [self.lang[h] for h in hist if self.lang[h] >= 0]
        ht = set().union(*(self.topics[h] for h in hist)) if hist else set()
        X = [[v for r in self.retrievers for v in c[i].get(r.name, (0.0, self.quotas[r.name]))] + [self.pop[i]]
             + [hl.count(self.lang[i]) / len(hl) if hl and self.lang[i] >= 0 else 0.0,  # language match
                len(self.topics[i] & ht) / max(1, len(self.topics[i])),                  # topic overlap
                self.age[i], self.has_meta[i]] for i in ids]
        return ids, np.array(X)

    def refit(self, df):
        """(Re)fit retrievers and popularity only. After fit(), call with all history so serving sees recent events."""
        n = len(self.repos)
        for r in self.retrievers:
            r.fit(df, n)
        self.pop = np.log1p(np.bincount(df["i"].to_numpy(), minlength=n))

    def fit(self, retr, rank):
        self.refit(retr)
        hist = {u: set(g["i"]) for (u,), g in retr.group_by("u", maintain_order=True)}
        Xs, ys, groups = [], [], []
        for (u,), g in rank.group_by("u", maintain_order=True):  # fixed group order: training must not depend on hash order
            if u not in hist:
                continue
            pos = set(g["i"])
            ids, X = self._feats(self.candidates(hist[u]), hist[u])
            y = [int(i in pos) for i in ids]
            if 0 < sum(y) < len(y):
                Xs.append(X); ys += y; groups.append(len(y))
        if not groups:
            raise ValueError("no ranker training groups")
        # Small, regularised trees: with about 1,400 training users, LightGBM's default tree size overfits
        # (12-2026 validation week NDCG@10: 0.122 with 31 leaves and min_child_samples=5, 0.131 with these).
        # 200 trees, not 100: 0.118 vs 0.115 on the validation week before 2026-12-21 (100 underfits).
        self.ranker = LGBMRanker(objective="lambdarank", n_estimators=200, num_leaves=7, min_child_samples=500,
                                  learning_rate=0.05, reg_lambda=10, verbose=-1,
                                  random_state=0, deterministic=True, force_row_wise=True)
        self.ranker.fit(np.vstack(Xs), ys, group=groups)

    def recommend(self, names, k=10) -> list[dict]:
        hi = self.hist_idx(names)
        return self._rank(self.candidates(hi), hi, k)

    def language_code(self, language: str) -> int | None:
        """Case-insensitive; None if the model has no repo in that language."""
        return next((i for i, n in enumerate(self.lang_names) if n.lower() == language.lower()), None)

    def trending_in(self, code: int, k=10) -> list[dict]:
        t = next(r for r in self.retrievers if r.name == "trending")
        top = _top(np.where(self.latest_lang == code, t.s, 0), (), self.quotas["trending"])  # filter before the quota cut
        return self._rank({i: {"trending": (s, rank)} for rank, (i, s) in enumerate(top.items())}, set(), k)

    def similar(self, name: str, k=10) -> list[dict] | None:
        """Item-to-item neighbours by ItemKNN cosine; None if the repo is not in the model."""
        if (i := self.r2i.get(name)) is None:
            return None
        knn = next(r for r in self.retrievers if r.name == "item_knn")
        sc = knn.retrieve({i}, self.quotas["item_knn"])
        return [{"repo": self.repos[j], "score": sc[j], "sources": ["item_knn"]} for j in owner_dedup(list(sc), self.repos, k)]

    def _rank(self, c, hi, k) -> list[dict]:
        if not c:
            return []
        ids, X = self._feats(c, hi)
        s = self.ranker.predict(X)
        scores = dict(zip(ids, s))
        top = owner_dedup([ids[j] for j in np.argsort(-s)], self.repos, k)
        return [{"repo": self.repos[i], "score": float(scores[i]), "sources": list(c[i])} for i in top]

    def save(self, path):
        self.built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with open(path, "wb") as f:
            pickle.dump(self, f)

    @staticmethod
    def load(path) -> "Pipeline":
        with open(path, "rb") as f:  # internal artifact only; never load untrusted pickles
            digest = hashlib.sha1()
            while chunk := f.read(1 << 20):
                digest.update(chunk)
            f.seek(0)
            p = pickle.load(f)
        p.version = digest.hexdigest()[:12]  # content hash: same file, same version
        # files saved before these attributes existed
        p.lang_names = getattr(p, "lang_names", [])
        p.latest_lang = getattr(p, "latest_lang", p.lang)
        p.built_at = getattr(p, "built_at", None) or datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat(timespec="seconds")
        return p
