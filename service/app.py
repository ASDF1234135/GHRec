"""FastAPI service: loads the champion pipeline, caches in Redis (in-memory fallback), rate-limits, logs feedback."""
import hashlib, json, logging, os, time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, Query, Request
from pydantic import BaseModel, Field

from ghrec.pipeline import Pipeline
from service import auth

log = logging.getLogger("feedback")
Repo = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)]  # GitHub owner/name
MAX_HISTORY = 100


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
    k: int = Field(10, ge=1, le=50)


class Fb(BaseModel):
    request_id: str = Field(max_length=64)
    repo: Repo
    event: str = Field(pattern="^(impression|click)$")


def request_id(sub: str) -> str:
    return hashlib.sha1(f"{sub}{time.time()}".encode()).hexdigest()[:12]


@app.post("/recommend")
def recommend(req: RecReq, request: Request):
    sub = auth.current(request)["sub"]
    auth.throttle(request, f"rl:s:{sub}", f"rl:ip:{auth.ip(request)}")
    # typed likes first, then GitHub stars (newest first); the cache key must see the merged history or two users would share results
    hist = list(dict.fromkeys(req.likes + auth.stars(request, sub)))[:MAX_HISTORY]
    s = app.state.store
    key = "rec:" + hashlib.sha1(json.dumps([sorted(hist), req.k]).encode()).hexdigest()
    if (hit := s.get(key)) is not None:
        items = json.loads(hit)
    else:
        items = app.state.pipe.recommend(hist, req.k)
        s.set(key, json.dumps(items), 600)
    return {"items": items, "request_id": request_id(sub)}


@app.get("/trending")
def trending(request: Request, k: int = Query(10, ge=1, le=50)):
    c = auth.claims(request)  # public; the id only lets feedback on trending results be attributed
    return {"items": app.state.pipe.recommend([], k), "request_id": request_id(c["sub"] if c else "-")}


@app.post("/feedback")
def feedback(fb: Fb, request: Request):
    sub = auth.current(request)["sub"]
    auth.throttle(request, f"rl:fb:{sub}", f"rl:fb:ip:{auth.ip(request)}", factor=5)  # impressions fire per card, so a looser limit than /recommend
    log.info(json.dumps({**fb.model_dump(), "sub": auth.subject_hash(sub)}))  # shortcut: stdout -> Log Analytics; swap for Event Hubs when analysis needs it
    return {"ok": True}


@app.get("/health")
def health():
    return {"status": "ok", "repos": len(app.state.pipe.repos)}
