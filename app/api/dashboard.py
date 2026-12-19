import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from ..core.auth import generate_key, hash_key

COOKIE = "gateway_session"
TTL = 8 * 3600


def dashboard_request(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if request.headers.get("x-dashboard") != "1":
        raise HTTPException(403, "Dashboard header required")


router = APIRouter(prefix="/account", dependencies=[Depends(dashboard_request)])


class Credentials(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9_.-]{3,40}$")
    password: SecretStr


class Lifetime(BaseModel):
    days: int = Field(default=90, ge=1, le=365)

    def expiry(self):
        return datetime.now(timezone.utc) + timedelta(days=self.days)


def password_hash(password: SecretStr, salt: str) -> str:
    if not 12 <= len(password.get_secret_value()) <= 128:
        raise HTTPException(422, "Use 12–128 characters for your password.")
    digest = hashlib.scrypt(
        password.get_secret_value().encode(),
        salt=bytes.fromhex(salt),
        n=2**15,
        r=8,
        p=3,
        maxmem=64 * 1024 * 1024,
    )
    return salt + "." + digest.hex()


def session_key(request: Request):
    return "dashboard:session:" + hash_key(request.cookies.get(COOKIE, ""))


async def current_team(request: Request):
    team = await request.app.state.redis.get(session_key(request))
    if not team:
        raise HTTPException(401, "Sign in to continue.")
    return int(team)


async def throttle(request: Request):
    ip = request.client.host if request.client else "unknown"
    key = f"dashboard:attempts:{ip}:{int(time.time()) // 60}"
    async with request.app.state.redis.pipeline() as pipe:
        pipe.incr(key)
        pipe.expire(key, 65)
        attempts, _ = await pipe.execute()
    if attempts > 12:
        raise HTTPException(429, "Too many attempts. Try again in a minute.")


async def start_session(request: Request, response: Response, team_id: int):
    token = secrets.token_urlsafe(32)
    redis = request.app.state.redis
    await redis.delete(session_key(request))
    await redis.set("dashboard:session:" + hash_key(token), str(team_id), ex=TTL)
    response.set_cookie(
        COOKIE,
        token,
        max_age=TTL,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/account",
    )
    return {"signed_in": True}


@router.post("/register", dependencies=[Depends(throttle)], status_code=201)
async def register(body: Credentials, request: Request, response: Response):
    state = request.app.state
    budget = state.settings.signup_budget_usd
    if budget is None:
        raise HTTPException(403, "Registration is disabled on this gateway.")
    digest = await run_in_threadpool(password_hash, body.password, secrets.token_hex(16))
    try:
        team_id = await state.repo.register(body.username.lower(), digest, budget)
    except IntegrityError:
        raise HTTPException(409, "Username already taken.") from None
    return await start_session(request, response, team_id)


@router.post("/login", dependencies=[Depends(throttle)])
async def login(body: Credentials, request: Request, response: Response):
    account = await request.app.state.repo.account(body.username.lower())
    salt = account.password_hash.split(".")[0] if account else secrets.token_hex(16)
    digest = await run_in_threadpool(password_hash, body.password, salt)
    if not account or not secrets.compare_digest(account.password_hash, digest):
        raise HTTPException(401, "Incorrect username or password.")
    return await start_session(request, response, account.team_id)


@router.post("/logout")
async def logout(request: Request, response: Response):
    await request.app.state.redis.delete(session_key(request))
    response.delete_cookie(COOKIE, path="/account")
    return {"signed_in": False}


@router.get("/overview")
async def overview(request: Request, team: int = Depends(current_team)):
    return await request.app.state.repo.dashboard(team)


@router.post("/keys", status_code=201)
async def issue(body: Lifetime, request: Request, team: int = Depends(current_team)):
    raw = generate_key()
    key = await request.app.state.repo.issue_key(team, hash_key(raw), raw[:8], 60, body.expiry())
    if key is None:
        raise HTTPException(404, "Account unavailable.")
    return {"api_key": raw}


@router.patch("/keys/{key_id}")
async def expiry(key_id: int, body: Lifetime, request: Request, team: int = Depends(current_team)):
    if not await request.app.state.repo.change_expiry(team, key_id, body.expiry()):
        raise HTTPException(404, "Active key unavailable.")
    return {"updated": True}


@router.delete("/keys/{key_id}")
async def revoke(key_id: int, request: Request, team: int = Depends(current_team)):
    if not await request.app.state.repo.revoke_key(key_id, team):
        raise HTTPException(404, "Key unavailable.")
    return {"revoked": True}
