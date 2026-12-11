"""
Shared FastAPI dependency injections.
"""
from typing import AsyncGenerator

import hmac

import logging

import jwt
from atoloans_auth_client import AuthError, AuthUnavailable, TokenVerifier
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import get_settings
from app.db import get_engine
from app.services.auth_client import end_dealer_sessions
from app.models.auth import DealerUserOut
from app.models.dealer_user_table import dealer_user_table
from app.services.auth_service import decode_access_token, password_version

settings = get_settings()
logger = logging.getLogger(__name__)
_MODES = ("cookie", "both", "token")
_verifier: TokenVerifier | None = None


def token_verifier() -> TokenVerifier:
    global _verifier
    if _verifier is None:
        if not settings.auth_issuer:
            raise RuntimeError("AUTH_ISSUER must be set when AUTH_MODE is both or token")
        _verifier = TokenVerifier(issuer=settings.auth_issuer, audience=settings.auth_audience)
    return _verifier


def _gateway_token(request: Request) -> str | None:
    scheme, _, credentials = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() == "bearer" and credentials.strip():
        return credentials.strip()
    return (request.headers.get("x-auth-request-access-token") or "").strip() or None


async def _dealer_from_gateway(request: Request) -> str | None:
    """The dealer_id from a valid dealer gateway token, None if there's no token;
    401 for a bad one (never rescued by a cookie), 503 if the keys are unreachable."""
    access_token = _gateway_token(request)
    if not access_token:
        return None
    try:
        principal = await token_verifier().verify(access_token)
    except AuthError as exc:
        logger.info("gateway token refused: %s", exc.reason)
        raise HTTPException(status_code=401, detail="invalid or expired session") from exc
    except AuthUnavailable as exc:
        raise HTTPException(status_code=503, detail="sign-in check unavailable") from exc
    if principal.typ != "dealer" or not principal.dealer_id or principal.dealer_id != principal.sub:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    return principal.dealer_id

_ALLOWED_WHILE_PASSWORD_CHANGE_REQUIRED = {"/auth/me", "/auth/change-password", "/auth/logout"}


async def session_revocations() -> AsyncGenerator[list[str], None]:
    """Dealers whose Hydra sessions end once this request has succeeded: append a
    dealer_id. List it as the route's FIRST dependency, so it is entered before
    get_conn and exits after get_conn has committed. An error anywhere in the request
    (rolled back) never gets here, so nothing is revoked for a change that wasn't saved."""
    pending: list[str] = []
    yield pending
    for dealer_id in dict.fromkeys(pending):
        await end_dealer_sessions(dealer_id)


async def get_conn() -> AsyncGenerator[AsyncConnection, None]:
    """Yield a transactional async DB connection for use in route handlers."""
    async with get_engine().begin() as conn:
        yield conn


async def get_current_user(
    request: Request,
    conn: AsyncConnection = Depends(get_conn),
) -> DealerUserOut:
    """Resolve the signed-in dealer user: the gateway's access token and/or the
    session cookie, per AUTH_MODE (config.py). The row is re-read every request."""
    if settings.auth_mode not in _MODES:
        raise RuntimeError(f"AUTH_MODE must be one of {_MODES}")
    dealer_id = await _dealer_from_gateway(request) if settings.auth_mode in ("both", "token") else None
    token_pwv = None  # gateway tokens: Hydra's session is the credential (no password version in it)
    if dealer_id is None:
        token = request.cookies.get(settings.auth_cookie_name) if settings.auth_mode != "token" else None
        if not token:
            raise HTTPException(status_code=401, detail="not authenticated")
        try:
            payload = decode_access_token(token)
            dealer_id = payload["sub"]
            token_pwv = payload["pwv"]
        except (jwt.InvalidTokenError, KeyError) as exc:
            raise HTTPException(status_code=401, detail="invalid or expired session") from exc

    row = (
        await conn.execute(
            select(
                dealer_user_table.c.dealer_id,
                dealer_user_table.c.email,
                dealer_user_table.c.name,
                dealer_user_table.c.dealership_name,
                dealer_user_table.c.password_hash,
                dealer_user_table.c.is_admin,
                dealer_user_table.c.is_active,
                dealer_user_table.c.must_change_password,
            ).where(dealer_user_table.c.dealer_id == dealer_id)
        )
    ).mappings().first()

    # Unknown, deactivated, or token minted before the latest password change → revoked.
    if (
        row is None
        or not row["is_active"]
        or (token_pwv is not None and not hmac.compare_digest(password_version(row["password_hash"]), token_pwv))
    ):
        raise HTTPException(status_code=401, detail="invalid or expired session")

    # A temporary (admin-issued) password only unlocks changing it.
    if row["must_change_password"] and request.url.path not in _ALLOWED_WHILE_PASSWORD_CHANGE_REQUIRED:
        raise HTTPException(status_code=403, detail="password change required")

    return DealerUserOut(**{k: v for k, v in row.items() if k not in ("password_hash", "is_active")})


async def require_admin(current_user: DealerUserOut = Depends(get_current_user)) -> DealerUserOut:
    """Admin rights come from the database row on every request, never the token."""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="admin access required")
    return current_user
