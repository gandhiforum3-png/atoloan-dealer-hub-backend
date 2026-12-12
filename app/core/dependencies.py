"""
Shared FastAPI dependency injections.
"""
import logging
from typing import AsyncGenerator

from atoloans_auth_client import AuthError, AuthUnavailable
from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core import service_tokens
from app.db import get_engine
from app.services.auth_client import end_user_sessions
from app.services.auth_service import active_user
from app.models.auth import DealerUserOut
from app.models.staff import StaffPrincipal
from app.models.dealer_user_table import ROLE_RANK

logger = logging.getLogger(__name__)


def token_verifier():
    return service_tokens.token_verifier()


def _gateway_token(request: Request) -> str | None:
    scheme, _, credentials = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() == "bearer" and credentials.strip():
        return credentials.strip()
    return (request.headers.get("x-auth-request-access-token") or "").strip() or None


async def _dealer_from_gateway(request: Request) -> tuple[str, str]:
    """(user_id, dealer_id) from a valid dealer gateway token; 401 without one or for a
    bad one, 503 if the signing keys are unreachable."""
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
    # typ "dealer": a service token (no typ) never signs a dealer in
    # Since step 5a: sub is the user (USR-…), dealer_id the dealership. A token minted
    # before (sub = dealer_id) matches no user, so that browser signs in again.
    if principal.typ != "dealer" or not principal.dealer_id or not principal.sub:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    # Forwarded on calls made for this dealer (X-Dealer-Access-Token), this request only
    service_tokens.remember_dealer_token(access_token)
    return principal.sub, principal.dealer_id

_ALLOWED_WHILE_PASSWORD_CHANGE_REQUIRED = {"/auth/me", "/auth/change-password"}


async def session_revocations() -> AsyncGenerator[list[str], None]:
    """Users whose Hydra sessions end once this request has succeeded: append a
    user_id. List it as the route's FIRST dependency, so it is entered before
    get_conn and exits after get_conn has committed. An error anywhere in the request
    (rolled back) never gets here, so nothing is revoked for a change that wasn't saved."""
    pending: list[str] = []
    yield pending
    for user_id in dict.fromkeys(pending):
        await end_user_sessions(user_id)


async def get_conn() -> AsyncGenerator[AsyncConnection, None]:
    """Yield a transactional async DB connection for use in route handlers."""
    async with get_engine().begin() as conn:
        yield conn


async def get_current_user(
    request: Request,
    conn: AsyncConnection = Depends(get_conn),
) -> DealerUserOut:
    """Resolve the signed-in user from the gateway's access token. The row is re-read
    every request, so the database's role and active flags count, never the
    token's. A password change, reset, role change or deactivation also ends the user's
    Hydra sessions (session_revocations), so no new tokens are issued afterwards."""
    user_id, dealer_id = await _dealer_from_gateway(request)

    row = await active_user(conn, user_id)
    # Unknown or deactivated user or dealership, or a token for another dealership
    if row is None or row["dealer_id"] != dealer_id:
        raise HTTPException(status_code=401, detail="invalid or expired session")

    # A temporary (admin-issued) password only unlocks changing it.
    if row["must_change_password"] and request.url.path not in _ALLOWED_WHILE_PASSWORD_CHANGE_REQUIRED:
        raise HTTPException(status_code=403, detail="password change required")

    return DealerUserOut(**row)


def require_role(minimum: str):
    """A route dependency: the signed-in user if their dealership role is `minimum` or
    above (owner ⊃ manager ⊃ staff), else 403."""
    rank = ROLE_RANK[minimum]

    async def dependency(current_user: DealerUserOut = Depends(get_current_user)) -> DealerUserOut:
        if ROLE_RANK.get(current_user.role, -1) < rank:
            raise HTTPException(status_code=403, detail=f"{minimum} role required")
        return current_user

    return dependency


require_manager = require_role("manager")
require_owner = require_role("owner")


def staff_verifier():
    return service_tokens.staff_verifier()


async def require_staff(request: Request) -> StaffPrincipal:
    """An Atoloan staff member signed in through the admin site's gateway (auth plan step
    5c): a token for the admin audience, typ "staff", role "staff". A dealer's token, of
    any role, is for another audience and gets 401 here, as a staff token does on the
    dealer routes. 503 if the signing keys are unreachable."""
    access_token = _gateway_token(request)
    if not access_token:
        raise HTTPException(status_code=401, detail="not authenticated")
    try:
        principal = await staff_verifier().verify(access_token)
    except AuthError as exc:
        logger.info("staff gateway token refused: %s", exc.reason)
        raise HTTPException(status_code=401, detail="invalid or expired session") from exc
    except AuthUnavailable as exc:
        raise HTTPException(status_code=503, detail="sign-in check unavailable") from exc
    if principal.typ != "staff" or "staff" not in principal.roles or not principal.sub:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    # Forwarded on calls made for this staff member (X-Staff-Access-Token), this request only
    service_tokens.remember_staff_token(access_token)
    return StaffPrincipal(staff_id=principal.sub, email=principal.email, name=principal.claims.get("name"))
