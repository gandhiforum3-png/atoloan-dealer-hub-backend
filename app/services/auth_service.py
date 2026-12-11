"""
Password hashing, the dealer credential check, and JWT session-token helpers.
"""
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import get_settings
from app.core.security import login_throttle
from app.models.dealer_user_table import dealer_user_table

settings = get_settings()

# Profile fields a signed-in dealer is described by (never the hash or is_active)
DEALER_FIELDS = ("dealer_id", "email", "name", "dealership_name", "is_admin", "must_change_password")


def hash_password(plain_password: str) -> str:
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))


# Checked when the email doesn't exist, so unknown and known emails take the
# same bcrypt time and response timing doesn't reveal which accounts exist.
_DUMMY_PASSWORD_HASH = hash_password("timing-equaliser-not-a-real-password")


async def check_dealer_credentials(conn: AsyncConnection, email: str, password: str, client_ip: str) -> dict | None:
    """The dealer's row (DEALER_FIELDS + password_hash) for a right password on an
    active account, else None. Throttled per (email, IP) and per email
    (HTTPException 429 once over the limit); records last_login_at on success."""
    email = email.lower()
    login_throttle.check(email, client_ip)
    row = (
        await conn.execute(
            select(*(dealer_user_table.c[f] for f in DEALER_FIELDS), dealer_user_table.c.password_hash,
                   dealer_user_table.c.is_active).where(dealer_user_table.c.email == email)
        )
    ).mappings().first()
    # bcrypt is CPU-bound (~250ms): off the event loop so logins can't stall the API
    password_ok = await run_in_threadpool(verify_password, password, row["password_hash"] if row else _DUMMY_PASSWORD_HASH)
    # Deactivated accounts get the same answer as a wrong password
    if row is None or not password_ok or not row["is_active"]:
        login_throttle.record_failure(email, client_ip)
        return None
    login_throttle.reset(email, client_ip)
    await conn.execute(
        update(dealer_user_table).where(dealer_user_table.c.dealer_id == row["dealer_id"]).values(last_login_at=func.now())
    )
    return {k: v for k, v in row.items() if k != "is_active"}


async def active_dealer(conn: AsyncConnection, dealer_id: str) -> dict | None:
    """DEALER_FIELDS for an active dealer, else None (unknown or deactivated)."""
    row = (
        await conn.execute(
            select(*(dealer_user_table.c[f] for f in DEALER_FIELDS)).where(
                dealer_user_table.c.dealer_id == dealer_id, dealer_user_table.c.is_active.is_(True)
            )
        )
    ).mappings().first()
    return dict(row) if row else None


def password_version(password_hash: str) -> str:
    """Short fingerprint of the stored hash. Changes whenever the password does,
    so every session issued before a password change/reset stops validating."""
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def create_access_token(dealer_id: str, password_hash: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": dealer_id,
        "pwv": password_version(password_hash),
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expires_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["sub", "exp", "pwv"]},
    )
