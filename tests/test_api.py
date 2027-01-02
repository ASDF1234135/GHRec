"""Public read endpoints and model versioning (docs/api.md). Small hand-built pipeline, no ranker training."""
import json, os, pickle, subprocess, sys
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

from ghrec.pipeline import Pipeline

T = datetime(2026, 11, 8)
REPOS = ["a/1", "a/2", "a/3", "b/1", "c/1", "d/lonely"]


class Ranker:  # stands in for LightGBM: score = trending score (first trending column)
    def predict(self, X):
        return X[:, 2]


def build(with_meta=True):
    p = Pipeline(REPOS)
    if with_meta:
        p.set_meta(pl.DataFrame({"repo": REPOS, "language": ["Python", "Python", "Go", "C++", "Python", None],
                                 "topics": [[]] * 6, "created_at": [datetime(2020, 1, 1)] * 6,
                                 "fetched_at": [datetime(2026, 1, 1)] * 6}), T)
    # users 0..2 star a/1, a/2, a/3, b/1; user 0 also c/1; d/lonely has a user of its own
    pairs = [(u, i) for u in range(3) for i in range(4)] + [(0, 4), (3, 5)]
    p.refit(pl.DataFrame({"u": [u for u, _ in pairs], "i": [i for _, i in pairs], "w": [1.0] * len(pairs), "t": [1] * len(pairs)}))
    p.ranker = Ranker()
    return p


@pytest.fixture
def client(tmp_path, monkeypatch):
    def make(pipe):
        path = tmp_path / "champion.pkl"
        pipe.save(path)
        monkeypatch.setenv("MODEL_PATH", str(path))
        monkeypatch.setenv("JWT_SECRET", "t" * 40)
        from service.app import app
        return TestClient(app, base_url="https://testserver")
    return make


def names(r):
    return [i["repo"] for i in r.json()["items"]]


def test_similar(client):
    with client(build()) as c:
        r = c.get("/similar/a/1")  # public: no session
        assert r.status_code == 200 and r.json()["request_id"]
        assert names(r) == ["a/2", "a/3", "b/1", "c/1"]  # itself and the unrelated repo are absent
        assert names(c.get("/similar/b/1")) == ["a/1", "a/2", "c/1"]  # at most 2 per owner
        assert names(c.get("/similar/a/1?k=1")) == ["a/2"]
        assert names(c.get("/similar/d/lonely")) == []
        assert c.get("/similar/no/such").status_code == 404
        assert c.get("/similar/a/bad%20name").status_code == 422
        assert c.get(f"/similar/a/{'x' * 101}").status_code == 422
        assert c.get("/similar/a/1?k=51").status_code == 422
        from service.app import app
        assert not any("no/such" in key for key in app.state.store.d)


def test_trending_by_language_is_filtered_and_cached(client, monkeypatch):
    with client(build()) as c:
        from service.app import app
        calls, orig = [], app.state.pipe.trending_in
        monkeypatch.setattr(app.state.pipe, "trending_in", lambda code, k: calls.append(code) or orig(code, k))
        assert names(c.get("/trending?language=python")) == ["a/1", "a/2", "c/1"]
        assert names(c.get("/trending", params={"language": "Python", "k": 1})) == ["a/1"]
        assert len(calls) == 1
        assert names(c.get("/trending", params={"language": "C++"})) == ["b/1"]
        assert names(c.get("/trending?language=cobol")) == []
        assert c.get("/trending?language=").status_code == 422
        assert c.get(f"/trending?language={'x' * 51}").status_code == 422
        assert len(names(c.get("/trending?k=3"))) == 3


def test_versions(client):
    with client(build()) as c:
        h = c.get("/health").json()
        assert len(h["version"]) == 12 and datetime.fromisoformat(h["artifact_time"])
        c.post("/auth/session")
        assert c.post("/recommend", json={"likes": ["a/1"]}).json()["pipeline_version"] == h["version"]


def test_older_artifact_still_loads(client):
    old = build(with_meta=False)
    del old.lang_names, old.latest_lang
    with client(old) as c:
        from service.app import app
        path = os.environ["MODEL_PATH"]
        del old.built_at
        with open(path, "wb") as f:
            pickle.dump(old, f)
        app.state.pipe = Pipeline.load(path)
        assert c.get("/health").json()["artifact_time"]
        assert c.get("/trending?language=python").status_code == 503
        assert c.get("/trending").status_code == 200 and c.get("/similar/a/1").status_code == 200


def test_public_endpoints_are_rate_limited(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT", "2")
    with client(build()) as c:
        assert [c.get(u).status_code for u in ("/trending", "/similar/a/1", "/similar/no/such")] == [200, 200, 429]


def test_feedback_events_reach_stdout():
    # a fresh interpreter: pytest's own log capture would hide a missing handler
    code = """
from fastapi.testclient import TestClient
from service.app import app, Store
app.state.store = Store()  # no lifespan: /feedback needs no model
c = TestClient(app, base_url="https://testserver")
c.post("/auth/session")
c.post("/feedback", json={"event": "click", "request_id": "r1", "repo": "a/b"}).raise_for_status()
"""
    env = {**os.environ, "JWT_SECRET": "t" * 40}
    env.pop("REDIS_URL", None)
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], env=env, capture_output=True, text=True, check=True).stdout
    event = json.loads(out)
    assert (event["event"], event["request_id"], event["repo"]) == ("click", "r1", "a/b") and event["sub"]


class _Table:  # the four DynamoDB calls the store makes
    def __init__(self):
        self.d = {}

    def get_item(self, Key, ConsistentRead):
        return {"Item": self.d[Key["k"]]} if Key["k"] in self.d else {}

    def put_item(self, Item):
        self.d[Item["k"]] = Item

    def delete_item(self, Key):
        self.d.pop(Key["k"], None)

    def update_item(self, Key, ExpressionAttributeValues, **_):
        item = self.d.setdefault(Key["k"], {"n": 0})
        item["n"] += ExpressionAttributeValues[":one"]
        return {"Attributes": {"n": item["n"]}}


def test_dynamo_store(monkeypatch):
    import service.app as m
    now = [1_000_000.0]
    monkeypatch.setattr(m.time, "time", lambda: now[0])
    s = object.__new__(m.DynamoStore)
    s.t = _Table()
    s.set("a", "1", 10)
    assert s.get("a") == "1" and s.get("missing") is None
    assert [s.incr("c", 60), s.incr("c", 60)] == [1, 2]
    now[0] += 60
    assert s.get("a") is None  # expired although DynamoDB has not deleted it
    assert s.incr("c", 60) == 1  # new window
    s.set("a", "2", 10); s.delete("a")
    assert s.get("a") is None


def test_only_the_cdn_gets_in_and_names_the_viewer(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT", "1")
    viewer = lambda ip, secret="s": {"x-origin-secret": secret, "x-viewer-ip": ip}
    with client(build()) as c:
        # not behind a CDN: the header is only a claim, so it must not dodge the limit
        assert [c.get("/trending", headers={"x-viewer-ip": ip}).status_code for ip in ("1.1.1.1", "2.2.2.2")] == [200, 429]
        monkeypatch.setenv("ORIGIN_SECRET", "s")
        assert c.get("/trending").status_code == c.get("/trending", headers=viewer("3.3.3.3", "x")).status_code == 403
        assert c.get("/health").status_code == 200
        assert [c.get("/trending", headers=viewer(ip)).status_code for ip in ("1.1.1.1", "1.1.1.1", "2.2.2.2")] == [200, 429, 200]
