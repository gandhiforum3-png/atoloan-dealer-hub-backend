"""
Dealership user sign-in checks for atoloans-auth, the only dealer login page once the
gateway is in place. atoloans-auth calls these with its own service token
(scope dealers:authenticate); no other service may.

Dealer passwords stay here; the second factor (passkeys) lives in atoloans-auth.

POST /internal/auth/dealer-login   {email, password, client_ip} -> the user, or 401 / 429
GET  /internal/auth/users/{user_id}  the user if they and their dealership are active, else
                                      404 (re-checked at every token issue, so deactivation
                                      shuts sign-in at once)

Both answer {user_id, dealer_id, email, name, dealership_name, role,
must_change_password}: atoloans-auth puts sub = user_id, dealer_id, dealer_role and
roles (dealer) in the tokens. Atoloan staff aren't dealer users (step 5c).

Password reset (auth plan step 5b; atoloans-auth sends the emailed code and ends sessions):
POST /internal/auth/users/lookup           {email} -> {user_id, email, name} for an active
                                            user of an active dealership, else 404
POST /internal/auth/users/{user_id}/password {new_password} -> 204; 422 when it breaks the
                                            password rules; 404 if unknown or inactive
"""
import logging
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dependencies import get_conn
from app.core.service_tokens import require_service
from app.models.auth import DealerUserOut, _bcrypt_sized, password_problem
from app.models.dealer_user_table import dealer_user_table as users
from app.services.audit_service import record_admin_action
from app.services.auth_service import active_user, active_user_by_email, check_dealer_credentials, hash_password

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/auth", tags=["internal-auth"], dependencies=[Depends(require_service("dealers:authenticate", "atoloans-auth"))])


class DealerLoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)
    # The browser's address as atoloans-auth saw it: the login throttle's key
    client_ip: str | None = Field(None, max_length=64)

    _size = field_validator("password")(_bcrypt_sized)


@router.post("/dealer-login", response_model=DealerUserOut)
async def dealer_login(payload: DealerLoginIn, conn: AsyncConnection = Depends(get_conn)) -> DealerUserOut:
    row = await check_dealer_credentials(conn, payload.email, payload.password, payload.client_ip or "unknown")
    if row is None:
        raise HTTPException(status_code=401, detail="invalid email or password")
    return DealerUserOut(**row)


@router.get("/users/{user_id}", response_model=DealerUserOut)
async def user(user_id: str, conn: AsyncConnection = Depends(get_conn)) -> DealerUserOut:
    row = await active_user(conn, user_id[:20])
    if row is None:
        raise HTTPException(status_code=404, detail="no active user")
    return DealerUserOut(**row)


class LookupIn(BaseModel):
    email: EmailStr


class LookupOut(BaseModel):
    user_id: str
    email: str
    name: str


@router.post("/users/lookup", response_model=LookupOut)
async def lookup(payload: LookupIn, conn: AsyncConnection = Depends(get_conn)) -> LookupOut:
    """Who a password-reset email is for. atoloans-auth throttles and answers the browser
    the same way either way, so a 404 here reveals nothing to it."""
    row = await active_user_by_email(conn, payload.email)
    if row is None:
        logger.info("password reset lookup: no active user")  # never the email
        raise HTTPException(status_code=404, detail="no active user")
    return LookupOut(user_id=row["user_id"], email=row["email"], name=row["name"])


class SetPasswordIn(BaseModel):
    # Checked by hand (password_problem) so a broken rule is a plain-English 422 detail
    new_password: str = Field(max_length=1000)


@router.post("/users/{user_id}/password", status_code=204)
async def set_password(user_id: str, payload: SetPasswordIn, conn: AsyncConnection = Depends(get_conn)) -> Response:
    """A reset password, once atoloans-auth has checked the emailed code. Ends no sessions
    itself: atoloans-auth does that, and calling it back would loop."""
    problem = password_problem(payload.new_password)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    user = await active_user(conn, user_id[:20])
    if user is None:
        raise HTTPException(status_code=404, detail="no active user")
    new_hash = await run_in_threadpool(hash_password, payload.new_password)
    await conn.execute(
        update(users).where(users.c.user_id == user["user_id"]).values(password_hash=new_hash, must_change_password=False)
    )
    # The user did it themself, by email code at atoloans-auth
    await record_admin_action(conn, SimpleNamespace(dealer_id=user["dealer_id"], user_id=user["user_id"]),
                              "password_reset_by_email", "dealer_user", user["user_id"])
    logger.info("password reset for user %s", user_id)
    return Response(status_code=204)
