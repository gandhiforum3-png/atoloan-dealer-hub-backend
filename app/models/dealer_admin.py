from datetime import datetime

from pydantic import BaseModel, EmailStr


class DealerAdminOut(BaseModel):
    """A dealership as admins see it: its own fields, and its owner's (the oldest owner)."""
    dealer_id: str
    email: str  # the owner's
    name: str  # the owner's
    dealership_name: str
    is_admin: bool  # the owner's
    is_active: bool  # the dealership's
    must_change_password: bool  # the owner's
    created_at: datetime
    last_login_at: datetime | None  # any of its users'
    owner_user_id: str | None = None
    user_count: int = 0
    # The owner's passkeys, from atoloans-auth (auth plan step 5b); None when it can't say
    owner_passkeys: int | None = None
    owner_passkey_deadline: datetime | None = None


class CreatedDealerOut(DealerAdminOut):
    # Shown to the admin exactly once; the dealer must change it at first sign-in.
    temporary_password: str


class CreateDealerRequest(BaseModel):
    email: EmailStr
    name: str
    dealership_name: str
    is_admin: bool = False


class UpdateDealerRequest(BaseModel):
    name: str | None = None
    dealership_name: str | None = None
    email: EmailStr | None = None
    is_active: bool | None = None
    is_admin: bool | None = None


class ResetPasswordOut(BaseModel):
    temporary_password: str
