"""
Shared FastAPI dependency injections.
"""
import logging
from typing import AsyncGenerator

from atoloans_auth_client import AuthError, AuthUnavailable, TokenVerifier
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import get_settings
from app.db import get_engine
from app.services.auth_client import end_dealer_sessions
from app.models.auth import DealerUserOut
from app.models.dealer_user_table import dealer_user_table

settings = get_settings()
logger = logging.getLogger(__name__)
_verifier: TokenVerifier | None = None


def token_verifier() -> TokenVerifier:
    global _verifier
    if _verifier is None:
        if not settings.auth_issuer:
            raise RuntimeError("AUTH_ISSUER must be set: dealers sign in through the gateway")
        _verifier = TokenVerifier(issuer=settings.auth_issuer, audience=settings.auth_audience)
    return _verifier


def _gateway_token(request: Request) -> str | None:
    scheme, _, credentials = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() == "bearer" and credentials.strip():
        return credentials.strip()
    return (request.headers.get("x-auth-request-access-token") or "").strip() or None


async def _dealer_from_gateway(request: Request) -> str:
    """The dealer_id from a valid dealer gateway token; 401 without one or for a bad
    one, 503 if the signing keys are unreachable."""
    access_token = _gateway_token(request)
    if not access_token:
        raise HTTPException(status_code=401, detail="not authenticated")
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

_ALLOWED_WHILE_PASSWORD_CHANGE_REQUIRED = {"/auth/me", "/auth/change-password"}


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
    """Resolve the signed-in dealer from the gateway's access token. The row is re-read
    every request. A password change, reset or deactivation also ends the dealer's
    Hydra sessions (session_revocations), so no new tokens are issued afterwards."""
    dealer_id = await _dealer_from_gateway(request)

    row = (
        await conn.execute(
            select(
                dealer_user_table.c.dealer_id,
                dealer_user_table.c.email,
                dealer_user_table.c.name,
                dealer_user_table.c.dealership_name,
                dealer_user_table.c.is_admin,
                dealer_user_table.c.is_active,
                dealer_user_table.c.must_change_password,
            ).where(dealer_user_table.c.dealer_id == dealer_id)
        )
    ).mappings().first()

    # Unknown or deactivated
    if row is None or not row["is_active"]:
        raise HTTPException(status_code=401, detail="invalid or expired session")

    # A temporary (admin-issued) password only unlocks changing it.
    if row["must_change_password"] and request.url.path not in _ALLOWED_WHILE_PASSWORD_CHANGE_REQUIRED:
        raise HTTPException(status_code=403, detail="password change required")

    return DealerUserOut(**{k: v for k, v in row.items() if k != "is_active"})


async def require_admin(current_user: DealerUserOut = Depends(get_current_user)) -> DealerUserOut:
    """Admin rights come from the database row on every request, never the token."""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="admin access required")
    return current_user
