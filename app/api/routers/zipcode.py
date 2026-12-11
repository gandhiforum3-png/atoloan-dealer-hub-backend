"""
ZIP code lookup for the dealer's forms: a 5-digit ZIP fills in city and state.

Proxies atoloan-backend's POST /validate-zipcode (the zipcode table lives
there) and returns the same shape, so the dealer UI follows the customer
site's lookup flow.
"""
import logging
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.dependencies import get_current_user
from app.models.auth import DealerUserOut
from app.services.backend_client import BackendUnavailableError, backend_request

logger = logging.getLogger(__name__)

router = APIRouter(tags=["zipcode"])

_ZIP = re.compile(r"^\d{5}$")


class ZipLookupIn(BaseModel):
    zipcode: str


class ZipLookupOut(BaseModel):
    zipcode: str
    valid: bool
    city: str | None = None
    state: str | None = None


@router.post("/validate-zipcode", response_model=ZipLookupOut)
async def validate_zipcode(
    body: ZipLookupIn,
    _current_user: DealerUserOut = Depends(get_current_user),
) -> ZipLookupOut:
    zipcode = body.zipcode.strip()
    if not _ZIP.match(zipcode):
        raise HTTPException(status_code=400, detail="zipcode must be 5 digits")

    try:
        # A public atoloan-backend route: no token
        data = await backend_request("POST", "/validate-zipcode", scopes=(), json={"zipcode": zipcode})
    except BackendUnavailableError as exc:
        raise HTTPException(status_code=502, detail="ZIP code lookup is currently unavailable") from exc

    return ZipLookupOut(
        zipcode=zipcode,
        valid=bool(data.get("valid")),
        city=data.get("city"),
        state=data.get("state"),
    )
