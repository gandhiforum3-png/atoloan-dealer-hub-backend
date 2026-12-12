"""
Dealer sign-in checks for atoloans-auth, the only dealer login page once the
gateway is in place. atoloans-auth calls these with its own service token
(scope dealers:authenticate); no other service may.

Dealer passwords stay here until dealer accounts are redesigned (several users
per dealership, roles, a second factor: auth plan step 5).

POST /internal/auth/dealer-login       {email, password, client_ip} -> the dealer, or 401 / 429
GET  /internal/auth/dealers/{dealer_id}  the dealer if active, else 404 (re-checked at every
                                          token issue, so deactivation shuts sign-in at once)
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dependencies import get_conn
from app.core.service_tokens import require_service
from app.models.auth import DealerUserOut, _bcrypt_sized
from app.services.auth_service import active_dealer, check_dealer_credentials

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
    return DealerUserOut(**{k: v for k, v in row.items() if k != "password_hash"})


@router.get("/dealers/{dealer_id}", response_model=DealerUserOut)
async def dealer(dealer_id: str, conn: AsyncConnection = Depends(get_conn)) -> DealerUserOut:
    row = await active_dealer(conn, dealer_id[:20])
    if row is None:
        raise HTTPException(status_code=404, detail="no active dealer")
    return DealerUserOut(**row)
