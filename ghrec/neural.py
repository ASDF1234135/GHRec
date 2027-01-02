"""Neural retrievers, trained with PyTorch on CPU (pip install ".[neural]"). fit() leaves only numpy arrays, so serving needs no torch.

Both score a repo i for a history h as Y[i] . sum(Z[h]) / sqrt(|h|) + b[i]. There is no per-user parameter, so new users need no refit.
Training predicts each interaction from the user's OTHER repos (else a repo would simply predict itself)."""
import numpy as np
import polars as pl
import scipy.sparse as sp

from .retrieval import _top


def _csr(torch, M):
    return torch.sparse_csr_tensor(torch.from_numpy(M.indptr.astype(np.int64)), torch.from_numpy(M.indices.astype(np.int64)),
                                   torch.from_numpy(M.data), M.shape)


class _HistoryModel:
    dim, lr, decay, dropout, epochs, batch, negatives, seed = 128, 3e-3, 1e-2, 0.3, 10, 1024, 2048, 0

    def __init__(self, **params):
        for k, v in params.items():
            if not hasattr(type(self), k):
                raise TypeError(f"unknown parameter {k}")
            setattr(self, k, v)

    def fit(self, df, n_items, each_epoch=None):
        """each_epoch(self, epoch), if given, runs after every epoch (used to pick `epochs` on the validation week)."""
        import torch
        torch.manual_seed(self.seed)
        rng = np.random.default_rng(self.seed)
        u = np.unique(df["u"].to_numpy(), return_inverse=True)[1]
        X = sp.csr_matrix((np.ones(len(u), np.float32), (u, df["i"].to_numpy())), shape=(u.max() + 1, n_items))
        X.data[:] = 1  # duplicates -> binary
        X = X[np.diff(X.indptr) >= 2] if (np.diff(X.indptr) >= 2).any() else X  # one repo: nothing left to predict it from
        n, (rows, cols) = np.diff(X.indptr), X.nonzero()
        params, encode = self._build(torch, X, n_items)
        bias = torch.nn.Parameter(torch.zeros(n_items))
        opt = torch.optim.AdamW([{"params": params, "weight_decay": self.decay}, {"params": [bias], "weight_decay": 0.0}], lr=self.lr)
        # Sampled softmax: each batch is scored against its own targets plus random repos. logQ removes the sampling bias.
        neg = min(self.negatives, n_items)
        p = 1 - (1 - np.bincount(cols, minlength=n_items) / len(cols)) ** self.batch * (1 - neg / n_items)  # P(repo is in a batch)
        logq = torch.from_numpy(np.log(p).astype(np.float32))
        for epoch in range(1, self.epochs + 1):
            order = rng.permutation(len(rows))
            for s in range(0, len(order), self.batch):
                r, c = rows[order[s:s + self.batch]], cols[order[s:s + self.batch]]
                Y, Z = encode()
                H = X[r]
                row = np.repeat(np.arange(len(r)), np.diff(H.indptr))
                H.data = np.where(H.indices == c[row], 0, 1 / np.sqrt(np.maximum(n[r] - 1, 1))[row]).astype(np.float32)
                H.eliminate_zeros()  # now the user's other repos only
                q = torch.nn.functional.dropout(_csr(torch, H) @ Z, self.dropout)
                cand = np.union1d(c, rng.choice(n_items, neg, replace=False))
                ct = torch.from_numpy(cand)
                logits = q @ Y.index_select(0, ct).T + bias[ct] - logq[ct]
                logits[H[:, cand].nonzero()] = -1e9  # the user's other repos are not wrong answers
                t = torch.from_numpy(np.searchsorted(cand, c))
                loss = torch.nn.functional.cross_entropy(logits, t)
                opt.zero_grad(); loss.backward(); opt.step()
            if each_epoch or epoch == self.epochs:
                with torch.no_grad():
                    self.Y, self.Z = (a.numpy().copy() for a in encode())
                    self.b = bias.numpy().copy()
                if each_epoch:
                    each_epoch(self, epoch)

    def retrieve(self, hist, k):
        if not hist:
            return {}
        s = self.Y @ (self.Z[sorted(hist)].sum(0) / np.sqrt(len(hist))) + self.b
        return _top(s - s.min() + 1e-6, hist, k)  # _top drops scores <= 0


class LightGCN(_HistoryModel):
    """LightGCN (He et al.) with learned vectors for repos only; a user is the propagated sum of their repos."""
    name = "lightgcn"
    dim, epochs = 256, 8  # tuned on the validation week, see devlog
    hops = 1  # repo -> user -> repo steps

    def _build(self, torch, X, n_items):
        d = np.maximum(np.asarray(X.sum(0)).ravel(), 1)
        A = (sp.diags(1 / np.sqrt(np.diff(X.indptr))) @ X @ sp.diags(1 / np.sqrt(d))).tocsr().astype(np.float32)
        A, AT = _csr(torch, A), _csr(torch, A.T.tocsr())
        E = torch.nn.Parameter(torch.randn(n_items, self.dim) * 0.1)
        inv = torch.from_numpy((1 / np.sqrt(d)).astype(np.float32))[:, None]

        def encode():
            layers = [E]
            for _ in range(self.hops):
                layers.append(AT @ (A @ layers[-1]))
            Y = sum(layers) / len(layers)
            return Y, Y * inv

        return [E], encode


class TwoTower(_HistoryModel):
    """Repo tower: MLP over text (name, language, topics, description, README start), plus a learned id vector when use_id.
    User tower: a second MLP over the same input, pooled over the history."""
    name = "two_tower"
    use_id, hidden, text_dim = True, 256, 256
    dropout = 0.5  # tuned on the validation week, see devlog

    def __init__(self, repos: list[str], **params):
        super().__init__(**params)
        self.repos = repos
        self.set_text(None)

    def set_text(self, meta, asof=None):
        """meta: ghrec.enrich history; only fetches made at or before asof are used. Repos without any still have their name."""
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer
        text = {}
        if meta is not None:
            meta = meta if asof is None else meta.filter(pl.col("fetched_at") <= asof)
            for r in meta.sort("fetched_at").iter_rows(named=True):
                text[r["repo"]] = " ".join([r["language"] or "", *(r["topics"] or []), r["description"] or "", r["readme_head"] or ""])
        docs = [f"{r.replace('/', ' ')} {text.get(r, '')}" for r in self.repos]
        try:
            X = TfidfVectorizer(sublinear_tf=True, min_df=2, max_features=30000, dtype=np.float32).fit_transform(docs)
        except ValueError:  # no word is shared by two repos
            X = sp.csr_matrix((len(docs), 2), dtype=np.float32)
        k = min(self.text_dim, min(X.shape) - 1)
        F = TruncatedSVD(k, random_state=0).fit_transform(X) if k > 0 and X.nnz else np.zeros((len(docs), 1))
        self.F = (F / np.maximum(np.linalg.norm(F, axis=1, keepdims=True), 1e-6)).astype(np.float32)

    def __getstate__(self):
        return {k: v for k, v in self.__dict__.items() if k not in ("F", "repos")}  # training inputs; serving does not need them

    def _build(self, torch, X, n_items):
        nn, F = torch.nn, torch.from_numpy(self.F)
        mlp = lambda: nn.Sequential(nn.Linear(F.shape[1], self.hidden), nn.ReLU(), nn.Linear(self.hidden, self.dim))
        item, user = mlp(), mlp()
        E, H = (nn.Parameter(torch.randn(n_items, self.dim) * 0.1 * self.use_id) for _ in range(2))

        def encode():
            Y, Z = item(F), user(F)
            return (Y + E, Z + H) if self.use_id else (Y, Z)

        return [*item.parameters(), *user.parameters(), *([E, H] if self.use_id else [])], encode
