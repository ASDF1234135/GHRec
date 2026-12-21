"""FastAPI service: loads the champion pipeline, caches in Redis (in-memory fallback), rate-limits, logs feedback."""
import hashlib, json, logging, os, sys, time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field

from ghrec.pipeline import Pipeline
from service import auth

log = logging.getLogger("feedback")
# uvicorn configures only its own loggers, so without a handler INFO events are dropped
log.addHandler(logging.StreamHandler(sys.stdout))
log.setLevel(logging.INFO)
log.propagate = False  # a configured root logger must not record each event twice
Repo = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)]  # GitHub owner/name
MAX_HISTORY = 100
MAX_K = 50
Name = Annotated[str, Path(pattern=r"^[A-Za-z0-9_.-]+$", max_length=100)]  # one half of owner/name


class Store:
    """Redis if REDIS_URL is set, else a process-local dict (single replica / dev only)."""

    def __init__(self):
        url = os.environ.get("REDIS_URL")
        self.r = None
        if url:
            import redis
            self.r = redis.Redis.from_url(url)
        self.d: dict = {}

    def get(self, k):
        if self.r:
            return self.r.get(k)
        v = self.d.get(k)
        return v[1] if v and v[0] > time.time() else None

    def set(self, k, v, ttl):
        if self.r:
            self.r.set(k, v, ex=ttl)
        else:
            self.d[k] = (time.time() + ttl, v)

    def delete(self, k):
        if self.r:
            self.r.delete(k)
        else:
            self.d.pop(k, None)

    def incr(self, k, ttl):
        if self.r:
            n = self.r.incr(k)
            if n == 1 or self.r.ttl(k) < 0:  # a crash between INCR and EXPIRE would leave a counter that never resets
                self.r.expire(k, ttl)
            return n
        exp, n = self.d.get(k, (0, 0))
        if exp <= time.time():
            exp, n = time.time() + ttl, 0
        self.d[k] = (exp, n + 1)
        return n + 1


@asynccontextmanager
async def lifespan(app):
    auth.secret()  # fail at startup, not on the first request, if JWT_SECRET is missing
    app.state.pipe = Pipeline.load(os.environ.get("MODEL_PATH", "artifacts/champion.pkl"))
    app.state.store = Store()
    yield


app = FastAPI(lifespan=lifespan)
app.include_router(auth.router)


class RecReq(BaseModel):
    likes: list[Repo] = Field(default_factory=list, max_length=MAX_HISTORY)
    k: int = Field(10, ge=1, le=MAX_K)


class Fb(BaseModel):
    request_id: str = Field(max_length=64)
    repo: Repo
    event: str = Field(pattern="^(impression|click)$")


def request_id(sub: str) -> str:
    return hashlib.sha1(f"{sub}{time.time()}".encode()).hexdigest()[:12]


def cached(key: str, ttl: int, compute):
    s = app.state.store
    if (hit := s.get(key)) is not None:
        return json.loads(hit)
    value = compute()
    s.set(key, json.dumps(value), ttl)
    return value


def public(request: Request) -> str:
    """Per-IP limit for unauthenticated reads; returns the id that attributes feedback on their results."""
    auth.throttle(request, f"rl:pub:ip:{auth.ip(request)}")
    c = auth.claims(request)
    return request_id(c["sub"] if c else "-")


@app.post("/recommend")
def recommend(req: RecReq, request: Request):
    sub = auth.current(request)["sub"]
    auth.throttle(request, f"rl:s:{sub}", f"rl:ip:{auth.ip(request)}")
    # typed likes first, then GitHub stars (newest first); the cache key must see the merged history or two users would share results
    hist = list(dict.fromkeys(req.likes + auth.stars(request, sub)))[:MAX_HISTORY]
    pipe = app.state.pipe
    # the model version is in every cache key so a new deploy never serves the old model's results from Redis
    key = f"rec:{pipe.version}:" + hashlib.sha1(json.dumps([sorted(hist), req.k]).encode()).hexdigest()
    items = cached(key, 600, lambda: pipe.recommend(hist, req.k))
    return {"items": items, "request_id": request_id(sub), "pipeline_version": pipe.version}


@app.get("/trending")
def trending(request: Request, k: int = Query(10, ge=1, le=MAX_K),
             language: str | None = Query(None, min_length=1, max_length=50)):
    rid, pipe = public(request), app.state.pipe
    # one cache entry per language, holding MAX_K items; smaller k is a prefix
    if language is None:
        items = cached(f"trend:{pipe.version}", 3600, lambda: pipe.recommend([], MAX_K))
    elif not pipe.lang_names:
        raise HTTPException(503, "language data not available")
    elif (code := pipe.language_code(language)) is None:
        items = []  # not cached: arbitrary strings must not create keys
    else:
        items = cached(f"trend:{pipe.version}:{code}", 3600, lambda: pipe.trending_in(code, MAX_K))
    return {"items": items[:k], "request_id": rid}


@app.get("/similar/{owner}/{repo}")
def similar(owner: Name, repo: Name, request: Request, k: int = Query(10, ge=1, le=MAX_K)):
    rid, pipe, name = public(request), app.state.pipe, f"{owner}/{repo}"
    if name not in pipe.r2i:  # checked before caching so unknown names create no keys
        raise HTTPException(404, "unknown repo")
    items = cached(f"sim:{pipe.version}:{name}", 86400, lambda: pipe.similar(name, MAX_K))
    return {"items": items[:k], "request_id": rid}


@app.post("/feedback")
def feedback(fb: Fb, request: Request):
    sub = auth.current(request)["sub"]
    auth.throttle(request, f"rl:fb:{sub}", f"rl:fb:ip:{auth.ip(request)}", factor=5)  # impressions fire per card, so a looser limit than /recommend
    log.info(json.dumps({**fb.model_dump(), "sub": auth.subject_hash(sub)}))  # shortcut: stdout -> Log Analytics; swap for Event Hubs when analysis needs it
    return {"ok": True}


@app.get("/health")
def health():
    p = app.state.pipe
    return {"status": "ok", "repos": len(p.repos), "version": p.version, "artifact_time": p.built_at}
