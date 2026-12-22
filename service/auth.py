"""Session cookie (JWT, anonymous or GitHub) and GitHub OAuth login. Contract: docs/api.md."""
import hashlib, json, os, secrets, time, uuid
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

COOKIE, STATE_COOKIE = "ghrec_session", "ghrec_oauth_state"
TTL = 7 * 24 * 3600  # session cookie and the cached star list live equally long, else logged-in users silently lose their stars
router = APIRouter()


def secret() -> str:
    return os.environ["JWT_SECRET"]  # KeyError at startup (see lifespan) beats signing with a default


def ip(request: Request) -> str:
    # the CDN overwrites x-viewer-ip with the real client; without ORIGIN_SECRET anyone could send that header, so it is ignored
    if os.environ.get("ORIGIN_SECRET") and (viewer := request.headers.get("x-viewer-ip")):
        return viewer
    return request.client.host if request.client else "?"


def throttle(request: Request, *keys: str, factor: int = 1):
    limit = int(os.environ.get("RATE_LIMIT", "60")) * factor
    s = request.app.state.store
    if max(s.incr(k, 60) for k in keys) > limit:
        raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": "60"})


def subject_hash(sub: str) -> str:
    """What the event log stores instead of the subject; GitHub ids are enumerable, hence the salt."""
    return hashlib.sha256(f"{os.environ.get('SUB_SALT') or secret()}{sub}".encode()).hexdigest()[:16]


def _cookie(resp: Response, key: str, value: str, max_age: int):
    # Lax, not Strict: the OAuth state cookie must come back on GitHub's cross-site redirect
    resp.set_cookie(key, value, max_age=max_age, httponly=True, secure=os.environ.get("COOKIE_SECURE", "1") != "0",
                    samesite="lax", path="/")


def _issue(resp: Response, sub: str, login: str | None = None):
    now = int(time.time())
    claims = {"sub": sub, "iat": now, "exp": now + TTL, "ts": time.time_ns(), **({"login": login} if login else {})}
    _cookie(resp, COOKIE, jwt.encode(claims, secret(), algorithm="HS256"), TTL)


def claims(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    try:  # algorithms is pinned so a forged alg=none token is rejected
        c = jwt.decode(token, secret(), algorithms=["HS256"], options={"require": ["exp", "sub", "ts"]})
    except jwt.PyJWTError:
        return None
    # DELETE /me revokes every token issued before it (a JWT is stateless, so clearing the cookie alone revokes nothing)
    if c["sub"].startswith("gh:") and (r := request.app.state.store.get(f"revoked:{c['sub']}")) and c["ts"] <= int(r):
        return None
    return c


def current(request: Request) -> dict:
    if (c := claims(request)) is None:
        raise HTTPException(401, "unauthorized")
    return c


def stars(request: Request, sub: str) -> list[str]:
    raw = request.app.state.store.get(f"stars:{sub}")
    return json.loads(raw) if raw else []


@router.post("/auth/session")
def session(request: Request, response: Response):
    throttle(request, f"rl:auth:{ip(request)}")  # without this, minting fresh sessions would dodge the per-session limit
    c = claims(request)
    if c is None:
        c = {"sub": f"anon:{uuid.uuid4()}"}
        _issue(response, c["sub"])
    if c["sub"].startswith("gh:"):
        return {"kind": "github", "login": c.get("login"), "stars": len(stars(request, c["sub"]))}
    return {"kind": "anon"}


@router.get("/auth/github/login")
def github_login(request: Request):
    throttle(request, f"rl:auth:{ip(request)}")
    cid, redirect = os.environ.get("GITHUB_CLIENT_ID"), os.environ.get("GITHUB_REDIRECT_URI")
    if not cid or not redirect:
        raise HTTPException(503, "github login not configured")
    state = secrets.token_urlsafe(24)
    # no scope: public data only
    r = RedirectResponse("https://github.com/login/oauth/authorize?" + urlencode(
        {"client_id": cid, "redirect_uri": redirect, "state": state}), 302)
    _cookie(r, STATE_COOKIE, state, 600)
    return r


def fetch_github(code: str) -> tuple[int, str, list[str]]:
    """code -> (user id, login, most recent starred repos). The access token never leaves this function."""
    h = {"Accept": "application/json"}
    with httpx.Client(timeout=10) as c:
        t = c.post("https://github.com/login/oauth/access_token", headers=h, data={
            "client_id": os.environ["GITHUB_CLIENT_ID"], "client_secret": os.environ["GITHUB_CLIENT_SECRET"],
            "code": code, "redirect_uri": os.environ["GITHUB_REDIRECT_URI"]}).json().get("access_token")
        if not t:
            raise ValueError("bad code")
        auth = {"Authorization": f"Bearer {t}", "Accept": "application/vnd.github+json"}
        u = c.get("https://api.github.com/user", headers=auth)
        s = c.get("https://api.github.com/user/starred", params={"per_page": 100}, headers=auth)  # newest star first
        u.raise_for_status(); s.raise_for_status()
        return u.json()["id"], u.json()["login"], [x["full_name"] for x in s.json()]


@router.get("/auth/github/callback")
def github_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    throttle(request, f"rl:auth:{ip(request)}")
    if error:  # user pressed "cancel" on GitHub: keep the current identity
        return RedirectResponse("/", 302)
    # bytes: comparing str raises TypeError on non-ASCII input
    if not state or not secrets.compare_digest(state.encode(), request.cookies.get(STATE_COOKIE, "").encode()):
        raise HTTPException(400, "invalid state")
    try:
        uid, login, repos = fetch_github(code)
    except ValueError:
        raise HTTPException(400, "invalid code")
    except (httpx.HTTPError, KeyError):
        raise HTTPException(502, "github unavailable")
    sub = f"gh:{uid}"
    request.app.state.store.set(f"stars:{sub}", json.dumps(repos), TTL)
    r = RedirectResponse("/", 302)
    _issue(r, sub, login)
    r.delete_cookie(STATE_COOKIE, path="/")
    return r


@router.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.delete("/me")
def delete_me(request: Request, response: Response):
    c = current(request)
    if not c["sub"].startswith("gh:"):
        raise HTTPException(403, "github login required")
    request.app.state.store.delete(f"stars:{c['sub']}")
    request.app.state.store.set(f"revoked:{c['sub']}", str(time.time_ns()), TTL)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}
