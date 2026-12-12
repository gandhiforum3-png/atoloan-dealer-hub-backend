"""
A dealership's users, managed by its owners. Owner ⊃ manager ⊃ staff:
  owner    everything, including billing and these users
  manager  credit pulls, applications, the bank network, rate sheets and the QR code
  staff    credit pulls and applications

GET   /dealership/users                         the dealership's users
POST  /dealership/users                         {email, name, role} -> the user + a one-time password
PATCH /dealership/users/{user_id}               {role?, active?}
POST  /dealership/users/{user_id}/reset-password -> a one-time password

Users of other dealerships are 404. A dealership always keeps an active owner (409).
A role change, deactivation or reset ends that user's sessions: their tokens carry the
old role, and the dealership's other users shouldn't have to wait for them to expire.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dependencies import get_conn, require_owner, session_revocations
from app.models.auth import DealerUserOut
from app.models.dealership_users import (
    CreateDealershipUserRequest,
    CreatedDealershipUserOut,
    DealershipUserOut,
    TemporaryPasswordOut,
    UpdateDealershipUserRequest,
)
from app.services import dealership_users_service as service

router = APIRouter(prefix="/dealership/users", tags=["dealership-users"])


@router.get("", response_model=list[DealershipUserOut])
async def get_users(owner: DealerUserOut = Depends(require_owner), conn: AsyncConnection = Depends(get_conn)) -> list[dict]:
    return await service.list_users(conn, owner.dealer_id)


@router.post("", response_model=CreatedDealershipUserOut, status_code=201)
async def post_user(
    payload: CreateDealershipUserRequest,
    owner: DealerUserOut = Depends(require_owner),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    try:
        return await service.create_user(conn, owner.dealer_id, payload.email, payload.name, payload.role, actor=owner)
    except service.DuplicateEmailError as exc:
        raise HTTPException(status_code=409, detail="a user with this email already exists") from exc


@router.patch("/{user_id}", response_model=DealershipUserOut)
async def patch_user(
    user_id: str,
    payload: UpdateDealershipUserRequest,
    revoke: list[str] = Depends(session_revocations),  # first: runs after the commit
    owner: DealerUserOut = Depends(require_owner),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    try:
        before = await service.get_user(conn, owner.dealer_id, user_id)
        row = await service.update_user(conn, owner.dealer_id, user_id, payload.role, payload.active, actor=owner)
    except service.LastOwnerError as exc:
        raise HTTPException(status_code=409, detail="the dealership must keep an active owner") from exc
    if row is None:
        raise HTTPException(status_code=404, detail="user not found")
    if before and (row["role"] != before["role"] or row["active"] != before["active"]):
        revoke.append(user_id)
    return row


@router.post("/{user_id}/reset-password", response_model=TemporaryPasswordOut)
async def post_reset_password(
    user_id: str,
    revoke: list[str] = Depends(session_revocations),  # first: runs after the commit
    owner: DealerUserOut = Depends(require_owner),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    password = await service.reset_password(conn, owner.dealer_id, user_id, actor=owner)
    if password is None:
        raise HTTPException(status_code=404, detail="user not found")
    revoke.append(user_id)
    return {"temporary_password": password}
