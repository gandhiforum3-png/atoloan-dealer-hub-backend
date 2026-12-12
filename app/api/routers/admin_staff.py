"""
The admin site's own account and Atoloan staff management (auth plan step 5c). Staff
accounts live in atoloans-auth; these routes pass the change on with dealer-hub's
service token (scopes staff:read / staff:manage) and the acting staff member's id, and
audit it here. atoloans-auth refuses what it must (409: the last active staff member,
a duplicate email); those answers come through as they are.
"""
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dependencies import get_conn, require_staff
from app.models.staff import StaffIn, StaffPrincipal, StaffUpdate
from app.services import auth_client
from app.services.audit_service import record_admin_action

router = APIRouter(prefix="/admin", tags=["admin-staff"])


def _unavailable(exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail="staff accounts are unavailable, try again shortly")


def _refused(exc: auth_client.StaffServiceError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get("/me", response_model=StaffPrincipal)
async def me(staff: StaffPrincipal = Depends(require_staff)) -> StaffPrincipal:
    """Who is signed in to the admin site, from their token."""
    return staff


@router.get("/staff")
async def get_staff(_staff: StaffPrincipal = Depends(require_staff)) -> list[dict]:
    try:
        return await auth_client.list_staff()
    except auth_client.StaffServiceError as exc:
        raise _refused(exc) from exc
    except auth_client.PasskeysUnavailable as exc:
        raise _unavailable(exc) from exc


@router.post("/staff", status_code=201)
async def post_staff(
    payload: StaffIn,
    staff: StaffPrincipal = Depends(require_staff),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    try:
        created = await auth_client.create_staff(payload.email, payload.name, actor=staff.staff_id)
    except auth_client.StaffServiceError as exc:
        raise _refused(exc) from exc
    except auth_client.PasskeysUnavailable as exc:
        raise _unavailable(exc) from exc
    await record_admin_action(conn, staff, "create_staff", "staff", created.get("staff_id", payload.email),
                              {"email": payload.email.lower()})
    return created


@router.patch("/staff/{staff_id}")
async def patch_staff(
    staff_id: str,
    payload: StaffUpdate,
    staff: StaffPrincipal = Depends(require_staff),
    conn: AsyncConnection = Depends(get_conn),
) -> dict:
    if staff_id == staff.staff_id and payload.active is False:
        raise HTTPException(status_code=409, detail="you cannot deactivate yourself: ask another staff member")
    try:
        updated = await auth_client.update_staff(staff_id, payload.active, actor=staff.staff_id)
    except auth_client.StaffServiceError as exc:
        raise _refused(exc) from exc
    except auth_client.PasskeysUnavailable as exc:
        raise _unavailable(exc) from exc
    await record_admin_action(conn, staff, "activate_staff" if payload.active else "deactivate_staff", "staff", staff_id)
    return updated


@router.post("/staff/{staff_id}/reset", status_code=204)
async def post_reset_staff(
    staff_id: str,
    staff: StaffPrincipal = Depends(require_staff),
    conn: AsyncConnection = Depends(get_conn),
) -> Response:
    """Their passkeys are deleted and a new invite emailed; they register again from it."""
    if staff_id == staff.staff_id:
        raise HTTPException(status_code=409, detail="you cannot reset your own passkeys: ask another staff member")
    try:
        await auth_client.reset_staff(staff_id, actor=staff.staff_id)
    except auth_client.StaffServiceError as exc:
        raise _refused(exc) from exc
    except auth_client.PasskeysUnavailable as exc:
        raise _unavailable(exc) from exc
    await record_admin_action(conn, staff, "reset_staff", "staff", staff_id)
    return Response(status_code=204)
