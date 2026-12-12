from pydantic import BaseModel


class StaffPrincipal(BaseModel):
    """An Atoloan staff member signed in to the admin site (auth plan step 5c), from their
    access token: typ "staff", sub STF-…, audience atoloans-admin-api. Staff accounts live
    in atoloans-auth, not here; no dealership."""
    staff_id: str
    email: str | None = None
    name: str | None = None


class StaffIn(BaseModel):
    email: str
    name: str


class StaffUpdate(BaseModel):
    active: bool
