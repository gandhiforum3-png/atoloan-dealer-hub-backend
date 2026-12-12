"""
Admin-only endpoints for managing dealerships as they're onboarded: each with its
owner, who manages the dealership's other users (/dealership/users).
"""
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dependencies import get_conn, require_admin, session_revocations
from app.models.auth import DealerUserOut
from app.models.dealer_admin import (
    CreateDealerRequest,
    CreatedDealerOut,
    DealerAdminOut,
    ResetPasswordOut,
    UpdateDealerRequest,
)
from app.services import auth_client
from app.services.dealership_users_service import with_passkeys
from app.services.dealer_admin_service import (
    DuplicateEmailError,
    create_dealer,
    list_dealers,
    reset_dealer_password,
    reset_owner_passkeys,
    dealership_user_ids,
    update_dealer,
)

router = APIRouter(prefix="/admin/dealers", tags=["dealer-admin"])


@router.get("", response_model=list[DealerAdminOut])
async def get_dealers(
    q: str | None = None,
    _admin: DealerUserOut = Depends(require_admin),
    conn: AsyncConnection = Depends(get_conn),
) -> list[dict]:
    rows = await list_dealers(conn, q)
    owners = [r["owner_user_id"] for r in rows if r.get("owner_user_id")]
    status = await auth_client.passkey_status(owners) if owners else {}
    return with_passkeys(rows, status, key="owner_user_id", count_field="owner_passkeys",
                         deadline_field="owner_passkey_deadline")


@router.post("", response_model=CreatedDealerOut, status_code=201)
async def post_dealer(
    payload: CreateDealerRequest,
    admin: DealerUserOut = Depends(require_admin),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    try:
        return await create_dealer(conn, payload, actor=admin)
    except DuplicateEmailError as exc:
        raise HTTPException(status_code=409, detail="a dealer with this email already exists") from exc


@router.patch("/{dealer_id}", response_model=DealerAdminOut)
async def patch_dealer(
    dealer_id: str,
    payload: UpdateDealerRequest,
    revoke: list[str] = Depends(session_revocations),  # first: runs after the commit
    admin: DealerUserOut = Depends(require_admin),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    # Guards against an admin locking everyone (including themselves) out
    if dealer_id == admin.dealer_id and payload.is_active is False:
        raise HTTPException(status_code=422, detail="you cannot deactivate your own account")
    if dealer_id == admin.dealer_id and payload.is_admin is False:
        raise HTTPException(status_code=422, detail="you cannot remove your own admin access")
    try:
        row = await update_dealer(conn, dealer_id, payload, actor=admin)
    except DuplicateEmailError as exc:
        raise HTTPException(status_code=409, detail="a dealer with this email already exists") from exc
    if row is None:
        raise HTTPException(status_code=404, detail="dealer not found")
    if payload.is_active is False:
        # The dealership is closed: every one of its users signs out
        revoke.extend(await dealership_user_ids(conn, dealer_id))
    elif payload.is_admin is not None and row["owner_user_id"]:
        revoke.append(row["owner_user_id"])  # their tokens carry the old roles
    return row


@router.post("/{dealer_id}/reset-password", response_model=ResetPasswordOut)
async def post_reset_password(
    dealer_id: str,
    revoke: list[str] = Depends(session_revocations),  # first: runs after the commit
    admin: DealerUserOut = Depends(require_admin),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    """Resets the dealership owner's password (the oldest owner if there are several)."""
    reset = await reset_dealer_password(conn, dealer_id, actor=admin)
    if reset is None:
        raise HTTPException(status_code=404, detail="dealer not found")
    user_id, temporary_password = reset
    revoke.append(user_id)
    return {"temporary_password": temporary_password}


@router.post("/{dealer_id}/reset-passkeys", status_code=204)
async def post_reset_passkeys(
    dealer_id: str,
    admin: DealerUserOut = Depends(require_admin),
    conn: AsyncConnection = Depends(get_conn),
) -> Response:
    """Deletes the dealership owner's passkeys (the oldest owner, as for the password
    reset); atoloans-auth ends their sessions and they set one up at their next sign-in."""
    try:
        user_id = await reset_owner_passkeys(conn, dealer_id, actor=admin)
    except auth_client.PasskeysUnavailable as exc:
        raise HTTPException(status_code=503, detail="passkey reset unavailable, try again shortly") from exc
    if user_id is None:
        raise HTTPException(status_code=404, detail="dealer not found")
    return Response(status_code=204)
