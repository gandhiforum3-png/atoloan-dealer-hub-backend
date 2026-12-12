from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field

Role = Literal["owner", "manager", "staff"]


class DealershipUserOut(BaseModel):
    user_id: str
    email: str
    name: str
    role: Role
    active: bool
    must_change_password: bool
    last_login_at: datetime | None
    # From atoloans-auth (auth plan step 5b); None when it can't say right now
    passkeys: int | None = None
    passkey_deadline: datetime | None = None


class CreatedDealershipUserOut(DealershipUserOut):
    # Shown to the owner exactly once; the user must change it at first sign-in.
    temporary_password: str


class CreateDealershipUserRequest(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=200)
    role: Role


class UpdateDealershipUserRequest(BaseModel):
    role: Role | None = None
    active: bool | None = None


class TemporaryPasswordOut(BaseModel):
    temporary_password: str
