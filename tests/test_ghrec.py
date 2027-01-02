import configparser, gzip, io, json, os, re, runpy, shutil, subprocess, sys, time, urllib.error, urllib.request
from datetime import date
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

import polars as pl
import pytest
from fastapi.testclient import TestClient

from ghrec.data import clean, drop_spam, prepare, snapshot_version, split, synthetic
from ghrec.gate import gate
from ghrec.pipeline import Pipeline
from ghrec.retrieval import Owner
from ghrec import s3sync
from ghrec.features import repo_features, user_features
from ghrec.enrich import RETRY_WAITS, RateLimited, enrich, post
from ghrec.ingest import check, extract
from ghrec.train import run

T = datetime(2026, 11, 8)


def test_extract_keeps_only_real_engagement(tmp_path):
    ev = [("WatchEvent", "started"), ("PushEvent", None), ("ForkEvent", "forked"), ("PullRequestEvent", "opened"),
          ("PullRequestEvent", "closed"), ("IssueCommentEvent", "created"), ("IssueCommentEvent", "deleted"),
          ("PullRequestReviewEvent", "created"), ("PullRequestReviewEvent", "dismissed"), ("ReleaseEvent", "published")]
    rows = [{"type": t, "actor": {"login": "a"}, "repo": {"name": "o/r"}, "created_at": "2026-11-01T01:02:03Z",
             "payload": {"action": a}} for t, a in ev]
    p = tmp_path / "h.json.gz"
    p.write_bytes(gzip.compress("\n".join(map(json.dumps, rows)).encode()))
    df = extract([str(p)])
    assert sorted(df["type"]) == sorted(["WatchEvent", "ForkEvent", "PullRequestEvent", "IssueCommentEvent", "PullRequestReviewEvent"])
    assert df["ts"][0].year == 2026


def test_drop_spam():
    ok, gone, old = datetime(2020, 1, 1), None, datetime(2026, 1, 1)
    meta = pl.DataFrame([("x/real", ["cli"], ok, T), ("x/aria", ["file-download"], ok, T), ("s/ps-desktop", ["photoshop-download"], ok, T),
                         ("s/gone", ["cli"], ok, old), ("s/gone", None, gone, T), ("x/back", None, gone, old), ("x/back", [], ok, T)],
                        schema={"repo": pl.String, "topics": pl.List(pl.String), "created_at": pl.Datetime("us"), "fetched_at": pl.Datetime("us")}, orient="row")
    star = lambda u, *repos: [(u, r, "WatchEvent", T) for r in repos]
    df = pl.DataFrame(star("farm", "s/ps-desktop", "s/gone", "x/real", "n/unknown") + star("fan", "s/gone", "x/real", "x/aria", "x/back")
                      + [("dev", "x/aria", "IssuesEvent", T)], schema=["user", "repo", "type", "ts"], orient="row")
    # the farm account goes entirely; a real user only loses the fake repo; a repo that came back and a real downloader stay
    assert sorted(drop_spam(df, meta).select("user", "repo").rows()) == [("dev", "x/aria"), ("fan", "x/aria"), ("fan", "x/back"), ("fan", "x/real")]


def test_clean_drops_bots_self_and_dupes():
    d = pl.DataFrame({"user": ["a", "a", "b[bot]", "o"], "repo": ["x/y", "x/y", "x/y", "o/z"],
                      "type": ["WatchEvent"] * 4, "ts": [T] * 4})
    assert clean(d, 1, 1).height == 1


def test_split_segments_are_time_ordered():
    s = split(synthetic(T), T)
    assert s["retr"]["ts"].max() < s["rank"]["ts"].min() <= s["rank"]["ts"].max() < s["test"]["ts"].min()


def _no_knn_check(mp):
    """On the tiny synthetic set ItemKNN is near-optimal; lift that check so a champion exists (it has its own test)."""
    mp.setattr("ghrec.train.gate", lambda m, champ=None: gate({**m, "item_knn_ndcg@10": 0}, champ))


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    art = tmp_path_factory.mktemp("art")
    with pytest.MonkeyPatch.context() as mp:
        _no_knn_check(mp)
        return art, run(synthetic(T), T, art)


def test_pipeline_beats_popularity_and_promotes(trained):
    m = trained[1]["challenger"]
    assert trained[1]["promoted"] and m["e2e_ndcg@10"] > m["popularity_ndcg@10"] > 0


def test_production_json_contract(tmp_path, monkeypatch):
    _no_knn_check(monkeypatch)
    res = run(synthetic(T), T, tmp_path, tmp_path / "production.json", models_uri="s3://b/models")
    v = Pipeline.load(tmp_path / "champion.pkl").version
    assert json.loads((tmp_path / "production.json").read_text()) == {
        "version": v, "snapshot": "2026-11-08", "model": f"s3://b/models/{v}/champion.pkl", "metrics": res["challenger"]}


def test_gate_blocks_challenger_not_beating_item_knn():
    m = {"p99_ms": 1, "e2e_ndcg@10": 0.105, "item_knn_ndcg@10": 0.107}
    assert gate(m) == (False, "does not beat ItemKNN")
    assert gate({**m, "e2e_ndcg@10": 0.12}) == (True, "ok")


def test_gate_blocks_equal_challenger(trained, monkeypatch):
    _no_knn_check(monkeypatch)
    assert not run(synthetic(T), T, trained[0])["promoted"]  # same data -> no strict win over champion


@pytest.fixture
def api(trained, monkeypatch):
    """TestClient factory over https (the session cookie is Secure). Each client gets its own app state, so Redis-less store and limits are isolated."""
    for k, v in {"MODEL_PATH": str(trained[0] / "champion.pkl"), "JWT_SECRET": "t" * 40, "GITHUB_CLIENT_ID": "cid",
                 "GITHUB_REDIRECT_URI": "https://x.test/api/auth/github/callback"}.items():
        monkeypatch.setenv(k, v)
    from service.app import app
    return lambda: TestClient(app, base_url="https://testserver")


def _login(c, monkeypatch, uid, login, repos):
    """Run the OAuth round trip against a faked GitHub; returns the callback response."""
    monkeypatch.setattr("service.auth.fetch_github", lambda code: (uid, login, repos))
    state = c.get("/auth/github/login", follow_redirects=False).cookies["ghrec_oauth_state"]
    return c.get(f"/auth/github/callback?code=c&state={state}", follow_redirects=False)


def test_api(api):
    with api() as c:
        body = {"likes": ["owner1/repo1", "owner2/repo2"]}
        assert c.post("/recommend", json=body).status_code == 401  # no session yet
        assert c.post("/auth/session").json() == {"kind": "anon"}
        r = c.post("/recommend", json=body)
        assert r.status_code == 200 and len(r.json()["items"]) == 10 and r.json()["request_id"]
        assert c.post("/recommend", json=body).json()["items"] == r.json()["items"]  # cached
        assert c.get("/health").json()["status"] == "ok"
        t = c.get("/trending")
        assert t.status_code == 200 and t.json()["request_id"]  # public, and feedback on it can be attributed
        assert c.post("/feedback", json={"event": "click", "request_id": r.json()["request_id"], "repo": "owner1/repo1"}).json() == {"ok": True}


def test_api_validates_input(api):
    with api() as c:
        c.post("/auth/session")
        assert c.post("/recommend", json={"likes": ["not a repo"]}).status_code == 422
        assert c.post("/recommend", json={"likes": ["a/b"] * 101}).status_code == 422
        assert c.post("/recommend", json={"k": 0}).status_code == 422
        assert c.get("/trending?k=51").status_code == 422
        assert c.post("/feedback", json={"event": "view", "request_id": "r", "repo": "a/b"}).status_code == 422


def test_session_cookie_is_httponly_secure_and_idempotent(api):
    with api() as c:
        first = c.post("/auth/session")
        flags = first.headers["set-cookie"].lower()
        assert "httponly" in flags and "secure" in flags and "samesite=lax" in flags
        assert "set-cookie" not in c.post("/auth/session").headers  # valid cookie: not re-issued


def test_bad_tokens_are_rejected(api):
    import jwt
    now = int(datetime.now().timestamp())
    forged = {
        "expired": jwt.encode({"sub": "anon:x", "exp": now - 10}, "t" * 40, algorithm="HS256"),
        "wrong key": jwt.encode({"sub": "anon:x", "exp": now + 600}, "other" * 10, algorithm="HS256"),
        "alg none": jwt.encode({"sub": "anon:x", "exp": now + 600}, None, algorithm="none"),
        "no exp": jwt.encode({"sub": "anon:x"}, "t" * 40, algorithm="HS256"),
        "garbage": "not.a.jwt",
    }
    with api() as c:
        for name, token in forged.items():
            c.cookies.clear()
            c.cookies.set("ghrec_session", token)
            assert c.post("/recommend", json={}).status_code == 401, name
            assert c.post("/feedback", json={"event": "click", "request_id": "r", "repo": "a/b"}).status_code == 401, name
            assert c.post("/auth/session").json() == {"kind": "anon"}, name  # recovers with a fresh anonymous session


def test_github_login_flow(api, monkeypatch):
    with api() as c:
        login = c.get("/auth/github/login", follow_redirects=False)
        assert login.status_code == 302 and login.headers["location"].startswith("https://github.com/login/oauth/authorize?")
        assert "scope" not in login.headers["location"] and "state=" in login.headers["location"]
        assert c.get("/auth/github/callback?code=c&state=forged", follow_redirects=False).status_code == 400
        assert c.get("/auth/github/callback?code=c", follow_redirects=False).status_code == 400

        r = _login(c, monkeypatch, 7, "octocat", ["owner3/repo3", "owner4/repo4"])
        assert r.status_code == 302 and r.headers["location"] == "/"
        assert c.post("/auth/session").json() == {"kind": "github", "login": "octocat", "stars": 2}

        assert c.post("/auth/logout").json() == {"ok": True}
        assert c.post("/recommend", json={}).status_code == 401
        assert c.post("/auth/session").json() == {"kind": "anon"}


def test_github_errors(api, monkeypatch):
    import httpx
    with api() as c:
        assert c.get("/auth/github/callback?error=access_denied", follow_redirects=False).headers["location"] == "/"
        state = c.get("/auth/github/login", follow_redirects=False).cookies["ghrec_oauth_state"]
        for exc, code in [(ValueError("bad code"), 400), (httpx.ConnectError("down"), 502)]:
            def boom(_code, exc=exc): raise exc
            monkeypatch.setattr("service.auth.fetch_github", boom)
            assert c.get(f"/auth/github/callback?code=c&state={state}", follow_redirects=False).status_code == code
        monkeypatch.delenv("GITHUB_CLIENT_ID")
        assert c.get("/auth/github/login", follow_redirects=False).status_code == 503


def test_stars_join_history_and_never_share_cache(api, monkeypatch):
    from service.app import app
    with api() as a, api() as b:
        calls = []
        orig = app.state.pipe.recommend
        monkeypatch.setattr(app.state.pipe, "recommend", lambda names, k=10: calls.append(list(names)) or orig(names, k))
        body = {"likes": ["owner1/repo1"]}
        _login(a, monkeypatch, 1, "alice", ["owner3/repo3", "owner1/repo1"])
        _login(b, monkeypatch, 2, "bob", ["owner4/repo4"])
        a.post("/recommend", json=body); b.post("/recommend", json=body)
        a.post("/recommend", json=body)  # same user, same history: served from cache
        assert calls == [["owner1/repo1", "owner3/repo3"], ["owner1/repo1", "owner4/repo4"]]  # typed likes first, deduped; no cross-user cache hit


def test_delete_me(api, monkeypatch):
    with api() as c:
        c.post("/auth/session")
        assert c.delete("/me").status_code == 403  # anonymous has nothing to delete
        _login(c, monkeypatch, 9, "carol", ["owner3/repo3"])
        old = c.cookies["ghrec_session"]
        assert c.delete("/me").json() == {"ok": True}
        assert c.post("/recommend", json={}).status_code == 401  # cookie cleared
        c.cookies.set("ghrec_session", old)
        assert c.post("/recommend", json={}).status_code == 401  # the old JWT itself is revoked
        c.cookies.clear()
        assert c.post("/auth/session").json() == {"kind": "anon"}
        _login(c, monkeypatch, 9, "carol", [])
        assert c.post("/auth/session").json()["stars"] == 0  # stars were removed, not just hidden


def test_rate_limits_dont_reset_with_a_new_session(api, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT", "2")
    with api() as c:
        assert [c.post("/auth/session").status_code for _ in range(3)] == [200, 200, 429]
        assert c.post("/auth/session").headers["retry-after"] == "60"


def test_feedback_is_rate_limited_and_non_ascii_state_is_a_400(api, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT", "1")  # feedback allows 5x
    with api() as c:
        fb = {"event": "impression", "request_id": "r", "repo": "owner1/repo1"}
        c.post("/auth/session")
        assert [c.post("/feedback", json=fb).status_code for _ in range(6)] == [200] * 5 + [429]
        monkeypatch.setenv("RATE_LIMIT", "60")
        assert c.get("/auth/github/callback", params={"code": "c", "state": "é"}, follow_redirects=False).status_code == 400


def test_service_refuses_to_start_without_jwt_secret(api, monkeypatch):
    monkeypatch.delenv("JWT_SECRET")
    with pytest.raises(KeyError):
        with api():
            pass


CUT = T - timedelta(days=7)


def _rows(pairs, ts):
    return pl.DataFrame({"user": [u for u, _ in pairs], "repo": [r for _, r in pairs], "type": ["WatchEvent"] * len(pairs), "ts": [ts] * len(pairs)})


def test_kcore_ignores_test_period_activity():
    early = _rows([(f"u{i}", f"o/r{j}") for i in range(6) for j in range(3)], T - timedelta(days=30))
    # a brand-new repo and user that would pass k-core only thanks to test-period rows
    late = _rows([(f"u{i}", "o/new") for i in range(6)] + [("newbie", f"o/r{j}") for j in range(3)], T - timedelta(days=1))
    out = clean(pl.concat([early, late]), 3, 5, cutoff=CUT)
    assert "o/new" not in out["repo"].to_list() and "newbie" not in out["user"].to_list()
    assert out.filter(pl.col("ts") >= CUT).height == 0  # known users + known repos only; here no such late pair exists


def test_kcore_invariant_on_training_rows():
    out = clean(synthetic(T), 5, 10, cutoff=CUT)
    tr = out.filter(pl.col("ts") < CUT)
    assert tr.group_by("user").len()["len"].min() >= 5 and tr.group_by("repo").len()["len"].min() >= 10


def test_segments_disjoint_and_complete():
    df, _ = prepare(clean(synthetic(T), 5, 10, cutoff=CUT), T)
    seg = split(df, T)
    assert sum(p.height for p in seg.values()) == df.filter(pl.col("ts") >= T - timedelta(days=90)).height
    keys = pl.concat([p.select("user", "repo") for p in seg.values()])
    assert keys.height == keys.unique().height  # no pair in two segments


def test_snapshot_version_is_deterministic_and_order_free():
    df = clean(synthetic(T), 5, 10)
    assert snapshot_version(df, T) == snapshot_version(df.sample(fraction=1.0, shuffle=True, seed=1), T)
    assert snapshot_version(df, T) != snapshot_version(df.head(df.height - 1), T)


def test_features_use_only_training_segment():
    df, repos = prepare(clean(synthetic(T), 5, 10, cutoff=CUT), T)
    seg = split(df, T)
    p = Pipeline(repos)
    p.fit(seg["retr"], seg["rank"])
    assert np.allclose(p.pop, np.log1p(np.bincount(seg["retr"]["i"].to_numpy(), minlength=len(repos))))
    assert seg["retr"]["ts"].max() < T - timedelta(days=21)


def test_owner_retriever_and_refit():
    repos = ["a/1", "a/2", "b/1", "a/3"]
    r = Owner(repos)
    r.fit(pl.DataFrame({"i": [1, 3, 3, 2]}), len(repos))
    assert list(r.retrieve({0}, 10)) == [3, 1]  # same owner only, most popular first, seen repo masked
    assert r.retrieve(set(), 10) == {}
    df, names = prepare(clean(synthetic(T), 5, 10, cutoff=CUT), T)
    seg, p = split(df, T), Pipeline(names)
    p.fit(seg["retr"], seg["rank"])
    allh = pl.concat([seg["retr"], seg["rank"], seg["valid"]])
    p.refit(allh)
    assert np.allclose(p.pop, np.log1p(np.bincount(allh["i"].to_numpy(), minlength=len(names))))


def _fake_post(calls, fail_after=None):
    import re

    def post(q):
        calls.append(q)
        if fail_after is not None and len(calls) > fail_after:
            raise RateLimited("limit")
        data = {"rateLimit": {"remaining": 4000}}
        for j, o, n in re.findall(r'r(\d+): repository\(owner: "(.*?)", name: "(.*?)"\)', q):
            data[f"r{j}"] = None if o == "gone" else {
                "primaryLanguage": {"name": "Python"}, "repositoryTopics": {"nodes": [{"topic": {"name": "ml"}}]},
                "description": "d", "createdAt": "2020-01-01T00:00:00Z", "readme": {"text": "x" * 900}}
        return {"data": data}
    return post


def test_enrich_batches_caches_and_skips_bad_names(tmp_path):
    path, calls = tmp_path / "m.parquet", []
    repos = ["a/1", "a/2", "a/3", "gone/x", "bad name/y", "a/1"]
    assert enrich(repos, path, _fake_post(calls), batch=2)["fetched"] == 4 and len(calls) == 2
    m = pl.read_parquet(path)
    assert sorted(m["repo"]) == ["a/1", "a/2", "a/3", "gone/x"]  # invalid name never queried, duplicate deduped
    assert m.filter(pl.col("repo") == "gone/x")["created_at"][0] is None  # missing repo cached as null
    assert m.filter(pl.col("repo") == "a/1")["readme_head"][0] == "x" * 500
    calls.clear()
    assert enrich(repos, path, _fake_post(calls))["requested"] == 0 and not calls  # fresh cache: no API calls


def test_enrich_does_not_record_a_temporary_error_as_a_removed_repo(tmp_path):
    path = tmp_path / "m.parquet"
    post = lambda q: {"data": {"rateLimit": {"remaining": 5000}, "r0": None, "r1": None},
                      "errors": [{"type": "NOT_FOUND", "path": ["r0"]}, {"type": "SERVICE_UNAVAILABLE", "path": ["r1"]}]}
    assert enrich(["o/gone", "o/busy"], path, post)["fetched"] == 1
    assert pl.read_parquet(path)["repo"].to_list() == ["o/gone"]


def test_enrich_resumes_after_rate_limit_and_refetches_stale(tmp_path):
    path, calls = tmp_path / "m.parquet", []
    repos = [f"a/{i}" for i in range(6)]
    r = enrich(repos, path, _fake_post(calls, fail_after=1), batch=2)
    assert r == {"requested": 6, "fetched": 2, "remaining": 4}
    assert enrich(repos, path, _fake_post([]), batch=2)["fetched"] == 4  # resumes where it stopped
    later = datetime.utcnow() + timedelta(days=8)
    assert enrich(repos, path, _fake_post([]), now=later)["fetched"] == 6  # past the 7-day TTL
    assert pl.read_parquet(path).height == 12  # history is appended, not overwritten


def _github(monkeypatch, *answers):
    """Fake GitHub: each request takes the next answer (an exception is raised); returns the list of sleeps."""
    left, sleeps = list(answers), []

    def urlopen(req, timeout):
        a = left.pop(0)
        if isinstance(a, Exception):
            raise a
        return io.BytesIO(json.dumps(a).encode())
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(time, "sleep", sleeps.append)
    return sleeps


def _http(code, **headers):
    return urllib.error.HTTPError("u", code, "err", {k.replace("_", "-"): v for k, v in headers.items()}, None)


def test_enrich_post_retries_temporary_errors_and_logs_the_code(monkeypatch, capsys):
    sleeps = _github(monkeypatch, _http(502), TimeoutError("slow"), {"data": 1})
    assert post("q") == {"data": 1} and sleeps == list(RETRY_WAITS[:2])
    out = capsys.readouterr().out
    assert "HTTP 502" in out and "TimeoutError" in out
    sleeps = _github(monkeypatch, *[_http(503)] * 4)
    with pytest.raises(RateLimited, match="HTTP 503"):
        post("q")
    assert sleeps == list(RETRY_WAITS)


def test_enrich_post_waits_only_for_a_short_rate_limit(monkeypatch):
    sleeps = _github(monkeypatch, _http(403, Retry_After="30"), {"data": 1})
    assert post("q") == {"data": 1} and sleeps == [30]
    for e in (_http(403, X_RateLimit_Remaining="0"), _http(429, Retry_After="3000")):
        sleeps = _github(monkeypatch, e)
        with pytest.raises(RateLimited):
            post("q")
        assert not sleeps
    _github(monkeypatch, _http(401))
    with pytest.raises(urllib.error.HTTPError):  # a bad token is not temporary
        post("q")


@pytest.mark.filterwarnings("ignore:.*found in sys.modules")
def test_enrich_exits_3_only_when_nothing_was_fetched(tmp_path, monkeypatch):
    day = tmp_path / "raw_events/date=2026-11-01"
    day.mkdir(parents=True)
    pl.DataFrame({"repo": ["a/1"] * 3}).write_parquet(day / "events.parquet")
    monkeypatch.setattr(sys, "argv", ["enrich", "--root", str(tmp_path)])
    _github(monkeypatch, _http(403))
    with pytest.raises(SystemExit) as e:
        runpy.run_module("ghrec.enrich", run_name="__main__")
    assert e.value.code == 3 and not (tmp_path / "repo_meta").exists()
    _github(monkeypatch, _fake_post([])('r0: repository(owner: "a", name: "1")'))
    runpy.run_module("ghrec.enrich", run_name="__main__")  # fetched: no exit
    _github(monkeypatch)
    runpy.run_module("ghrec.enrich", run_name="__main__")  # nothing due: no request, no exit


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
@pytest.mark.parametrize("rc, ran_monitor", [(0, True), (3, True), (1, False)])
def test_daily_job_finishes_then_fails_when_nothing_was_enriched(rc, ran_monitor):
    tf = (Path(__file__).parents[1] / "infra/modules/data_platform/main.tf").read_text(encoding="utf-8")
    cmd = re.search(r'command = \["sh", "-c", "(.*)"\]', tf)[1]
    stub = f'python() {{ echo "$2"; [ "$2" != ghrec.enrich ] || return {rc}; }}\n'
    r = subprocess.run(["sh", "-c", stub + cmd], capture_output=True, text=True)
    assert r.returncode == rc and ("ghrec.monitor" in r.stdout) == ran_monitor


def test_pipeline_uses_metadata_features():
    df, repos = prepare(clean(synthetic(T), 5, 10, cutoff=CUT), T)
    meta = pl.DataFrame({"repo": repos, "language": ["py" if i % 2 else "go" for i in range(len(repos))],
                         "topics": [["t%d" % (i % 3)] for i in range(len(repos))],
                         "created_at": [datetime(2020, 1, 1)] * len(repos), "fetched_at": [datetime(2026, 1, 1)] * len(repos)})
    seg = split(df, T)
    p = Pipeline(repos)
    p.set_meta(meta, T)
    p.fit(seg["retr"], seg["rank"])
    assert p.ranker.n_features_in_ == 3 * 2 + 1 + 4 and p.has_meta.sum() == len(repos)
    assert len(p.recommend(repos[:3], 10)) == 10


def test_metadata_is_as_of_the_cutoff():
    repos = ["a/1", "a/2"]
    meta = pl.DataFrame({"repo": ["a/1", "a/1", "a/2"], "language": ["Go", "Rust", "C"], "topics": [["old"], ["new"], ["x"]],
                         "created_at": [datetime(2020, 1, 1)] * 3,
                         "fetched_at": [datetime(2026, 1, 1), datetime(2026, 12, 1), datetime(2026, 12, 1)]})
    p = Pipeline(repos)
    p.set_meta(meta, T, asof=datetime(2026, 6, 1))
    assert p.topics[0] == {"old"}                      # the later fetch (after asof) is ignored
    assert p.lang[1] == -1 and p.topics[1] == frozenset()  # fetched after asof: language/topics unknown
    assert [p.lang_names[i] for i in p.latest_lang] == ["Rust", "C"]  # the /trending filter uses the latest fetch
    assert p.has_meta.tolist() == [1, 1] and p.age[1] > 6  # immutable created_at still gives age


def test_qa_compares_only_with_earlier_days(tmp_path):
    for d, n in [("2026-11-02", 50000), ("2026-11-03", 52000)]:
        (tmp_path / f"raw_events/date={d}").mkdir(parents=True)
        (tmp_path / f"raw_events/date={d}/manifest.json").write_text(json.dumps({"rows": n}))
    df = lambda n: pl.DataFrame({"user": ["a"] * n, "repo": ["o/r"] * n})
    assert check(df(21000), date(2026, 8, 12), tmp_path)["avg_7d"] is None  # earlier backfill day: nothing before it
    assert check(df(51000), date(2026, 11, 4), tmp_path)["rows"] == 51000
    with pytest.raises(ValueError):
        check(df(10000), date(2026, 11, 4), tmp_path)  # a real drop is still caught


def test_failed_day_is_recorded_so_a_gradual_decline_recovers(tmp_path, monkeypatch):
    from ghrec import ingest as ig
    monkeypatch.setattr(ig, "extract", lambda files: pl.DataFrame({"user": ["a"] * rows[0], "repo": ["o/r"] * rows[0]}))
    monkeypatch.setattr(ig.urllib.request, "urlopen", lambda *a, **k: _Resp())
    rows = [100]
    ig.ingest_day(date(2026, 10, 1), tmp_path)
    rows[0] = 30  # below half of the baseline: fails, but the count is kept and no training file is written
    with pytest.raises(ValueError):
        ig.ingest_day(date(2026, 10, 2), tmp_path)
    assert json.loads((tmp_path / "raw_events/date=2026-10-02/manifest.json").read_text())["failed"] is True
    assert not (tmp_path / "raw_events/date=2026-10-02/events.parquet").exists()
    rows[0] = 40  # next day is compared with 100 and 30 (avg 65), so it passes
    ig.ingest_day(date(2026, 10, 3), tmp_path)


class _Resp:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self, *a): return b""


class _FakeBucket:
    def __init__(self, store):
        self.store = store
        self.objects = self

    def all(self):
        return [type("O", (), {"key": k, "size": len(v)})() for k, v in self.store.items()]

    def download_file(self, key, path):
        open(path, "wb").write(self.store[key])

    def upload_file(self, path, key):
        self.store[key] = open(path, "rb").read()


def test_s3sync_round_trip_and_skips_unchanged(tmp_path, monkeypatch):
    store = {"raw_events/date=2026-11-01/events.parquet": b"abc", "models/abc/champion.pkl": b"m", "reports/retrain/2026-11-01.json": b"r"}
    root = tmp_path / "data"
    monkeypatch.setattr(s3sync, "_bucket", lambda: (_FakeBucket(store), root))
    s3sync.pull()
    assert (root / "raw_events/date=2026-11-01/events.parquet").read_bytes() == b"abc"
    assert not (root / "models").exists() and not (root / "reports").exists()
    (root / "raw_events/date=2026-11-02").mkdir()
    (root / "raw_events/date=2026-11-02/events.parquet").write_bytes(b"new!")
    s3sync.push()
    assert store["raw_events/date=2026-11-02/events.parquet"] == b"new!" and len(store) == 4


def _events(rows):
    return pl.DataFrame(rows, schema=["user", "repo", "type", "ts"], orient="row")


def test_features_are_point_in_time_and_windowed():
    asof = datetime(2026, 11, 10)
    ev = _events([
        ("a", "o/r", "WatchEvent", asof - timedelta(hours=1)),    # inside the 1d window
        ("b", "o/r", "WatchEvent", asof - timedelta(days=3)),     # 7d and 30d only
        ("c", "o/r", "ForkEvent", asof - timedelta(days=20)),     # event, not a star
        ("d", "o/r", "WatchEvent", asof - timedelta(days=40)),    # outside every window
        ("e", "o/r", "WatchEvent", asof),                          # AT asof: the future, must be ignored
        ("f", "o/r", "WatchEvent", asof + timedelta(days=2)),     # after asof: must be ignored
    ])
    r = repo_features(ev, asof).row(0, named=True)
    assert (r["stars_1d"], r["stars_7d"], r["stars_30d"], r["events_30d"], r["users_30d"]) == (1, 2, 2, 3, 3)
    only_past = ev.filter(pl.col("ts") < asof)
    assert repo_features(ev, asof).equals(repo_features(only_past, asof))  # future rows change nothing
    assert user_features(ev, asof).filter(pl.col("user") == "e").height == 0  # a user who only appears at/after asof


def test_user_features_count_distinct_repos():
    asof = datetime(2026, 11, 10)
    ev = _events([("a", "o/1", "WatchEvent", asof - timedelta(days=1)), ("a", "o/1", "ForkEvent", asof - timedelta(days=2)),
                  ("a", "o/2", "IssuesEvent", asof - timedelta(days=9))])
    u = user_features(ev, asof).row(0, named=True)
    assert (u["events_7d"], u["events_30d"], u["repos_30d"], u["stars_30d"]) == (2, 3, 2, 1)


def test_training_logs_to_mlflow(tmp_path, monkeypatch):
    _no_knn_check(monkeypatch)
    mlflow = pytest.importorskip("mlflow")
    monkeypatch.chdir(tmp_path)  # default artifact root is ./mlruns
    monkeypatch.setenv("MLFLOW_TRACKING_URI", (tmp_path / "mlruns").as_uri())
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")  # test-only: skinny client has no SQL backend
    res = run(synthetic(T), T, tmp_path / "art")
    client = mlflow.MlflowClient()
    runs = client.search_runs([client.get_experiment_by_name("ghrec").experiment_id])
    assert len(runs) == 1
    r = runs[0]
    assert r.data.tags["snapshot"] == res["snapshot"] and r.data.tags["promoted"] == "True"
    assert abs(r.data.metrics["challenger_e2e_ndcg_at_10"] - res["challenger"]["e2e_ndcg@10"]) < 1e-9
    assert [a.path for a in client.list_artifacts(r.info.run_id)] == ["champion.pkl"]


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
def test_mlflow_entrypoint_keeps_percent_signs(tmp_path):
    # run the real script with a stub mlflow, then read the ini the way MLflow does
    src = (Path(__file__).parents[1] / "mlflow/entrypoint.sh").read_text().replace("/tmp/", f"{tmp_path.as_posix()}/")
    uri, pw = "postgresql://u:p%40ss@h/db", "pa%ss%%word-long"
    subprocess.run(["sh", "-c", "mlflow() { :; }\n" + src.replace("\nexec mlflow", "\nmlflow")], check=True,
                   env={**os.environ, "BACKEND_STORE_URI": uri, "MLFLOW_ADMIN_PASSWORD": pw, "ARTIFACT_ROOT": "s3://b/a"})
    ini = configparser.ConfigParser()
    ini.read(tmp_path / "basic_auth.ini")
    assert ini["mlflow"]["database_uri"] == uri and ini["mlflow"]["admin_password"] == pw


def test_training_is_reproducible_and_als_learns(tmp_path, monkeypatch):
    _no_knn_check(monkeypatch)
    q = {"item_knn": 1000, "trending": 100, "owner": 200, "als": 300}
    a, b = (run(synthetic(T), T, tmp_path / n, quotas=q)["challenger"] for n in "ab")
    drop = lambda m: {k: v for k, v in m.items() if k != "p99_ms"}
    assert drop(a) == drop(b)
    assert a["als_ndcg@10"] > a["popularity_ndcg@10"] > 0


def test_select_repos_ignores_null_repo_rows(tmp_path):
    d = tmp_path / "raw_events/date=2026-12-17"; d.mkdir(parents=True)
    pl.DataFrame({"user": ["u1", "u2", "u3"], "repo": ["a/b", "a/b", None]}).write_parquet(d / "events.parquet")
    from ghrec.enrich import select_repos
    assert select_repos(tmp_path, 1) == ["a/b"]
