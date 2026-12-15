import hashlib
import secrets

from fastapi import Header, HTTPException, Request
from sqlalchemy import select

from ..models import ApiKey


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_key() -> str:
    return "gw-" + secrets.token_urlsafe(32)


async def authenticate(request: Request, authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    raw = authorization[7:].strip()
    async with request.app.state.db.session_factory() as s:
        key = (
            await s.execute(select(ApiKey).where(ApiKey.key_hash == hash_key(raw)))
        ).scalar_one_or_none()
    if key is None or not key.is_active:
        raise HTTPException(401, "Invalid API key")
    return {"key_id": key.id, "team_id": key.team_id, "rpm_limit": key.rpm_limit}


async def require_admin(request: Request, x_admin_token: str | None = Header(default=None)) -> None:
    expected = request.app.state.settings.admin_token
    if not x_admin_token or not secrets.compare_digest(x_admin_token, expected):
        raise HTTPException(401, "Invalid admin token")
