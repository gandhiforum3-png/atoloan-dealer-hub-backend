from pydantic import BaseModel, Field, field_validator

# bcrypt only reads the first 72 bytes and bcrypt>=5 raises beyond that —
# reject longer passwords as a 422 instead of letting them become a 500.
BCRYPT_MAX_BYTES = 72


def _bcrypt_sized(value: str) -> str:
    if len(value.encode("utf-8")) > BCRYPT_MAX_BYTES:
        raise ValueError(f"password must be at most {BCRYPT_MAX_BYTES} bytes")
    return value


PASSWORD_MIN_CHARS = 12


def password_problem(value: str) -> str | None:
    """The rule a new password breaks, in plain English, or None. The same rules as
    ChangePasswordRequest.new_password (at least 12 characters, at most 72 bytes)."""
    if len(value) < PASSWORD_MIN_CHARS:
        return f"password must be at least {PASSWORD_MIN_CHARS} characters"
    if len(value.encode("utf-8")) > BCRYPT_MAX_BYTES:
        return f"password must be at most {BCRYPT_MAX_BYTES} bytes"
    return None


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=PASSWORD_MIN_CHARS)

    _size = field_validator("current_password", "new_password")(_bcrypt_sized)


class DealerUserOut(BaseModel):
    """A signed-in dealership user: /auth/me, and what atoloans-auth puts in their tokens."""
    user_id: str
    dealer_id: str  # the dealership: every dealership-level row and service call uses it
    email: str
    name: str
    dealership_name: str
    role: str  # owner | manager | staff
    is_admin: bool = False
    must_change_password: bool = False
