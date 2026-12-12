"""
Password hashing and the dealer credential check (atoloans-auth signs dealership users
in through /internal/auth/dealer-login).
"""
import bcrypt
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.security import login_throttle
from app.models.dealer_user_table import dealer_user_table as users, dealership_table as dealerships

# What a signed-in user is described by (never the hash or the active flags)
USER_FIELDS = ("user_id", "dealer_id", "email", "name", "dealership_name", "role", "is_admin", "must_change_password")
_COLUMNS = (users.c.user_id, users.c.dealer_id, users.c.email, users.c.name, dealerships.c.dealership_name,
            users.c.role, users.c.is_admin, users.c.must_change_password)
_JOIN = users.join(dealerships, users.c.dealer_id == dealerships.c.dealer_id)


def select_user(*extra):
    """USER_FIELDS (+ extra columns) for users joined to their dealership."""
    return select(*_COLUMNS, *extra).select_from(_JOIN)


def hash_password(plain_password: str) -> str:
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))


# Checked when the email doesn't exist, so unknown and known emails take the
# same bcrypt time and response timing doesn't reveal which accounts exist.
_DUMMY_PASSWORD_HASH = hash_password("timing-equaliser-not-a-real-password")


async def check_dealer_credentials(conn: AsyncConnection, email: str, password: str, client_ip: str) -> dict | None:
    """The user (USER_FIELDS) for a right password on an active user of an active
    dealership, else None. Throttled per (email, IP) and per email (HTTPException 429
    once over the limit); records last_login_at on success."""
    email = email.lower()
    login_throttle.check(email, client_ip)
    row = (
        await conn.execute(
            select_user(users.c.password_hash, users.c.is_active,
                        dealerships.c.is_active.label("dealership_active")).where(func.lower(users.c.email) == email)
        )
    ).mappings().first()
    # bcrypt is CPU-bound (~250ms): off the event loop so logins can't stall the API
    password_ok = await run_in_threadpool(verify_password, password, row["password_hash"] if row else _DUMMY_PASSWORD_HASH)
    # A deactivated user or dealership gets the same answer as a wrong password
    if row is None or not password_ok or not row["is_active"] or not row["dealership_active"]:
        login_throttle.record_failure(email, client_ip)
        return None
    login_throttle.reset(email, client_ip)
    await conn.execute(update(users).where(users.c.user_id == row["user_id"]).values(last_login_at=func.now()))
    return {f: row[f] for f in USER_FIELDS}


async def active_user(conn: AsyncConnection, user_id: str) -> dict | None:
    """USER_FIELDS for an active user of an active dealership, else None."""
    row = (
        await conn.execute(
            select_user().where(users.c.user_id == user_id, users.c.is_active.is_(True), dealerships.c.is_active.is_(True))
        )
    ).mappings().first()
    return dict(row) if row else None


async def active_user_by_email(conn: AsyncConnection, email: str) -> dict | None:
    """USER_FIELDS for the active user of an active dealership with this email (any case)."""
    row = (
        await conn.execute(
            select_user().where(func.lower(users.c.email) == email.lower(), users.c.is_active.is_(True),
                                dealerships.c.is_active.is_(True))
        )
    ).mappings().first()
    return dict(row) if row else None
