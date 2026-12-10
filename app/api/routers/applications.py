"""
Dealer-facing application status: the dealer's own submitted soft-pull
applications, scoped server-side to their own dealer_id.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from app.core.dependencies import get_current_user
from app.models.auth import DealerUserOut
from app.services.applications_service import (
    ApplicationsUnavailableError,
    applications_summary,
    list_applications,
)
from app.services.soft_pull_service import SoftPullUnavailableError, get_credit_report_link

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/applications", tags=["applications"])

_UNAVAILABLE = "applications service is currently unavailable"


@router.get("")
async def get_my_applications(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: DealerUserOut = Depends(get_current_user),
) -> dict:
    try:
        return await list_applications(current_user.dealer_id, limit, offset)
    except ApplicationsUnavailableError as exc:
        raise HTTPException(status_code=502, detail=_UNAVAILABLE) from exc


@router.get("/summary")
async def get_my_summary(current_user: DealerUserOut = Depends(get_current_user)) -> dict:
    try:
        return await applications_summary(current_user.dealer_id)
    except ApplicationsUnavailableError as exc:
        raise HTTPException(status_code=502, detail=_UNAVAILABLE) from exc


@router.get("/{application_id}/credit-report")
async def get_credit_report(
    response: Response,
    application_id: int = Path(..., ge=1),
    current_user: DealerUserOut = Depends(get_current_user),
) -> dict:
    """A short-lived signed URL for the 700Credit credit report iFrame. Scoped to
    the signed-in dealer's own applications; never cache it."""
    response.headers["Cache-Control"] = "no-store"
    try:
        status_code, body = await get_credit_report_link(application_id, current_user.dealer_id)
    except SoftPullUnavailableError as exc:
        raise HTTPException(status_code=502, detail="credit report is currently unavailable") from exc

    if status_code == 404:
        raise HTTPException(status_code=404, detail="no credit report is available for this application")
    if status_code >= 400 or not isinstance(body, dict) or not body.get("url"):
        logger.error("bank finder credit report returned %s", status_code)
        raise HTTPException(status_code=502, detail="credit report is currently unavailable")

    # FCRA audit trail: which dealer user opened which applicant's report
    logger.info(
        "credit report opened application_id=%s dealer_id=%s user=%s",
        application_id, current_user.dealer_id, current_user.email,
    )
    return {"url": body["url"], "expires_at": body.get("expires_at")}
