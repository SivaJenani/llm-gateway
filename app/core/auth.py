import hashlib
import secrets

from fastapi import Header, HTTPException, Request


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_key() -> str:
    return "gw-" + secrets.token_urlsafe(32)


async def authenticate(request: Request, authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    raw = authorization[7:].strip()
    key = await request.app.state.repo.active_key(hash_key(raw))
    if key is None or not key.is_active:
        raise HTTPException(401, "Invalid API key")
    return {
        "key_id": key.id,
        "team_id": key.team_id,
        "rpm_limit": key.rpm_limit,
        "tpm_limit": key.tpm_limit,
    }


async def require_admin(request: Request, x_admin_token: str | None = Header(default=None)) -> None:
    settings = request.app.state.settings
    if (
        x_admin_token
        and settings.audit_token
        and secrets.compare_digest(x_admin_token.encode(), settings.audit_token.encode())
    ):
        if request.method != "GET":
            raise HTTPException(403, "Read-only admin credential")
        return
    expected = settings.admin_token
    if not x_admin_token or not secrets.compare_digest(x_admin_token.encode(), expected.encode()):
        raise HTTPException(401, "Invalid admin token")
