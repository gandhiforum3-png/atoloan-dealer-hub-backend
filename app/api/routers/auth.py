"""
The signed-in dealership user: who they are, and changing their password. Signing in and out
happens at atoloans-auth through the gateway (/oauth2/start, /oauth2/sign_out).
"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dependencies import get_conn, get_current_user, session_revocations
from app.models.auth import ChangePasswordRequest, DealerUserOut
from app.models.dealer_user_table import dealer_user_table
from app.services.auth_service import hash_password, verify_password

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/change-password", response_model=DealerUserOut)
async def change_password(
    payload: ChangePasswordRequest,
    # First: ends the dealer's Hydra sessions only after the new password is committed
    revoke: list[str] = Depends(session_revocations),
    current_user: DealerUserOut = Depends(get_current_user),
    conn: AsyncConnection = Depends(get_conn),
) -> DealerUserOut:
    current_hash = await conn.scalar(
        select(dealer_user_table.c.password_hash).where(dealer_user_table.c.user_id == current_user.user_id)
    )
    if not await run_in_threadpool(verify_password, payload.current_password, current_hash):
        raise HTTPException(status_code=401, detail="current password is incorrect")
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=422, detail="new password must differ from the current one")

    new_hash = await run_in_threadpool(hash_password, payload.new_password)
    await conn.execute(
        update(dealer_user_table)
        .where(dealer_user_table.c.user_id == current_user.user_id)
        .values(password_hash=new_hash, must_change_password=False)
    )
    # Every gateway sign-in of this user ends, this browser's too: they sign in again
    revoke.append(current_user.user_id)
    return current_user.model_copy(update={"must_change_password": False})


@router.get("/me", response_model=DealerUserOut)
async def me(current_user: DealerUserOut = Depends(get_current_user)) -> DealerUserOut:
    return current_user
