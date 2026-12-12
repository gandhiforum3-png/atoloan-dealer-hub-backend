"""
Dealership user sign-in checks for atoloans-auth, the only dealer login page once the
gateway is in place. atoloans-auth calls these with its own service token
(scope dealers:authenticate); no other service may.

Dealer passwords stay here; a second factor (passkeys) is auth plan step 5b.

POST /internal/auth/dealer-login   {email, password, client_ip} -> the user, or 401 / 429
GET  /internal/auth/users/{user_id}  the user if they and their dealership are active, else
                                      404 (re-checked at every token issue, so deactivation
                                      shuts sign-in at once)

Both answer {user_id, dealer_id, email, name, dealership_name, role, is_admin,
must_change_password}: atoloans-auth puts sub = user_id, dealer_id, dealer_role and
roles (dealer, plus admin) in the tokens.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dependencies import get_conn
from app.core.service_tokens import require_service
from app.models.auth import DealerUserOut, _bcrypt_sized
from app.services.auth_service import active_user, check_dealer_credentials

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
