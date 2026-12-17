"""Retrievers: fit(df[u,i,w,t], n_items); retrieve(history_idx, k) -> {item: score}. Seen items are masked."""
import numpy as np
import scipy.sparse as sp


def _top(s: np.ndarray, hist, k) -> dict[int, float]:
    s = s.copy(); s[list(hist)] = 0
    idx = np.flatnonzero(s > 0)
    idx = idx[np.argsort(-s[idx], kind="stable")[:k]]  # stable: ties break by item id
    return {int(i): float(s[i]) for i in idx}


class Trending:
    name = "trending"

    def fit(self, df, n_items):
        recent = df.filter(df["t"] >= df["t"].max() - 7)
        recent = recent if recent.height else df
        self.s = np.bincount(recent["i"].to_numpy(), recent["w"].to_numpy(), n_items).astype(float)

    def retrieve(self, hist, k):
        return _top(self.s, hist, k)


class ItemKNN:
    name = "item_knn"

    def fit(self, df, n_items):
        u = df["u"].to_numpy()
        X = sp.csr_matrix((np.ones(len(u)), (u, df["i"].to_numpy())), shape=(u.max() + 1, n_items))
        X.data[:] = 1  # duplicates -> binary
        C = (X.T @ X).tocsr(); C.setdiag(0); C.eliminate_zeros()
        d = sp.diags(1 / np.sqrt(np.maximum(np.asarray(X.sum(0)).ravel(), 1)))
        # shortcut: full cosine matrix kept in memory; truncate to top-N neighbours per item at million-repo scale
        self.S = (d @ C @ d).tocsr()

    def retrieve(self, hist, k):
        if not hist:
            return {}
        return _top(np.asarray(self.S[sorted(hist)].sum(0)).ravel(), hist, k)


class Owner:
    """Other repos by owners in the user's history, most popular first. Reaches repos with no co-occurrence path."""
    name = "owner"

    def __init__(self, repos: list[str]):
        self.owner = np.unique([r.split("/")[0] for r in repos], return_inverse=True)[1]

    def fit(self, df, n_items):
        self.s = np.bincount(df["i"].to_numpy(), minlength=n_items).astype(float)

    def retrieve(self, hist, k):
        mine = np.isin(self.owner, self.owner[list(hist)])
        return _top(np.where(mine, self.s, 0), hist, k)


class ALS:
    """Implicit-feedback ALS (Hu et al.): binary interactions, confidence 1+alpha. Users are folded in from their history at
    retrieve time, so new users need no refit. Pure numpy; seeded, so a refit on the same data gives the same factors."""
    name = "als"

    def __init__(self, factors=128, reg=0.1, alpha=500.0, iters=10, seed=0):  # tuned on the validation segment, see devlog
        self.f, self.reg, self.alpha, self.iters, self.seed = factors, reg, alpha, iters, seed

    def _gram(self, F):
        return F.T @ F + self.reg * np.eye(self.f)

    def _solve(self, X: sp.csr_matrix, F: np.ndarray, FtF=None) -> np.ndarray:
        """Row factors for each row of X given the other side's factors F (FtF: precomputed _gram(F))."""
        FtF = self._gram(F) if FtF is None else FtF
        out = np.zeros((X.shape[0], self.f))
        for r in range(X.shape[0]):
            idx = X.indices[X.indptr[r]:X.indptr[r + 1]]
            if len(idx):
                Fi = F[idx]
                out[r] = np.linalg.solve(FtF + self.alpha * Fi.T @ Fi, (1 + self.alpha) * Fi.sum(0))
        return out

    def fit(self, df, n_items):
        u = df["u"].to_numpy()
        X = sp.csr_matrix((np.ones(len(u)), (u, df["i"].to_numpy())), shape=(u.max() + 1, n_items))
        X.data[:] = 1
        XT = X.T.tocsr()
        self.Y = np.random.default_rng(self.seed).normal(0, 0.01, (n_items, self.f))
        for _ in range(self.iters):
            self.Y = self._solve(XT, self._solve(X, self.Y))
        self.G = self._gram(self.Y)  # fixed after fit; folding a user in must not rescan every item

    def retrieve(self, hist, k):
        if not hist:
            return {}
        h = np.array(sorted(hist))
        x = sp.csr_matrix((np.ones(len(h)), (np.zeros(len(h), int), h)), shape=(1, len(self.Y)))
        return _top(self.Y @ self._solve(x, self.Y, self.G)[0], hist, k)
