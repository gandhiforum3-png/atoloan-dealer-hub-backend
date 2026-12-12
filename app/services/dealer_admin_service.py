"""
Admin-only dealership management: list, onboard, edit, and reset the owner's password of
dealerships from /admin/dealers.

Since step 5a a dealership has several users. Here a dealership is shown and edited
through its owner (the oldest owner if it has several): the owner's name, email and
admin flag, and the dealership's own name and active flag. Owners manage the rest of
their users themselves (/dealership/users).
"""
import secrets

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.dealer_admin import CreateDealerRequest, UpdateDealerRequest
from app.models.dealer_user_table import dealer_user_table as users
from app.models.dealer_user_table import dealership_table as dealerships
from app.models.dealer_user_table import next_dealer_id, next_user_id
from app.services import auth_client
from app.services.audit_service import Actor, record_admin_action
from app.services.auth_service import hash_password


class DuplicateEmailError(Exception):
    pass


async def _audit(conn: AsyncConnection, actor: Actor, action: str, target_id: str, details: dict | None = None) -> None:
    await record_admin_action(conn, actor, action, "dealer", target_id, details)


def temporary_password() -> str:
    return secrets.token_urlsafe(12)


def _owner():
    """The dealership's owner row (oldest owner), as a LATERAL subquery."""
    return (
        select(users.c.user_id, users.c.email, users.c.name, users.c.is_admin, users.c.must_change_password)
        .where(users.c.dealer_id == dealerships.c.dealer_id, users.c.role == "owner")
        .order_by(users.c.created_at, users.c.user_id)
        .limit(1)
        .lateral("owner")
    )


def _dealer_rows():
    owner = _owner()
    stats = (
        select(func.count().label("user_count"), func.max(users.c.last_login_at).label("last_login_at"))
        .where(users.c.dealer_id == dealerships.c.dealer_id)
        .lateral("stats")
    )
    stmt = select(
        dealerships.c.dealer_id,
        dealerships.c.dealership_name,
        dealerships.c.is_active,
        dealerships.c.created_at,
        owner.c.user_id.label("owner_user_id"),
        func.coalesce(owner.c.email, "").label("email"),
        func.coalesce(owner.c.name, "").label("name"),
        func.coalesce(owner.c.is_admin, False).label("is_admin"),
        func.coalesce(owner.c.must_change_password, False).label("must_change_password"),
        stats.c.user_count,
        stats.c.last_login_at,
    ).select_from(dealerships.outerjoin(owner, true()).join(stats, true()))
    return stmt, owner


async def _dealer(conn: AsyncConnection, dealer_id: str) -> dict | None:
    stmt, _ = _dealer_rows()
    row = (await conn.execute(stmt.where(dealerships.c.dealer_id == dealer_id))).mappings().first()
    return dict(row) if row else None


async def list_dealers(conn: AsyncConnection, q: str | None) -> list[dict]:
    stmt, owner = _dealer_rows()
    stmt = stmt.order_by(dealerships.c.created_at.desc())
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            or_(dealerships.c.dealership_name.ilike(pattern), owner.c.name.ilike(pattern), owner.c.email.ilike(pattern))
        )
    return [dict(row) for row in (await conn.execute(stmt)).mappings().all()]


async def create_dealer(conn: AsyncConnection, payload: CreateDealerRequest, actor: Actor) -> dict:
    """A new dealership and its owner. Admins never pick passwords: a one-time password
    is generated, returned once, and must be replaced at first sign-in."""
    dealer_id = await next_dealer_id(conn)
    user_id = await next_user_id(conn)
    password = temporary_password()
    password_hash = await run_in_threadpool(hash_password, password)
    try:
        async with conn.begin_nested():
            await conn.execute(dealerships.insert().values(dealer_id=dealer_id, dealership_name=payload.dealership_name))
            await conn.execute(
                users.insert().values(
                    user_id=user_id,
                    dealer_id=dealer_id,
                    email=payload.email.lower(),
                    password_hash=password_hash,
                    name=payload.name,
                    role="owner",
                    is_admin=payload.is_admin,
                    must_change_password=True,
                )
            )
    except IntegrityError as exc:
        raise DuplicateEmailError(payload.email) from exc
    await _audit(conn, actor, "create_dealer", dealer_id,
                 {"email": payload.email.lower(), "is_admin": payload.is_admin, "owner_user_id": user_id})
    return {**await _dealer(conn, dealer_id), "temporary_password": password}


async def dealership_user_ids(conn: AsyncConnection, dealer_id: str) -> list[str]:
    return list((await conn.execute(select(users.c.user_id).where(users.c.dealer_id == dealer_id))).scalars())


async def update_dealer(conn: AsyncConnection, dealer_id: str, payload: UpdateDealerRequest, actor: Actor) -> dict | None:
    """None if there is no such dealership. Owner fields (name, email, is_admin) need an owner."""
    changes = payload.model_dump(exclude_unset=True)
    if "email" in changes:
        changes["email"] = changes["email"].lower()
    dealership_changes = {k: changes[k] for k in ("dealership_name", "is_active") if k in changes}
    owner_changes = {k: changes[k] for k in ("name", "email", "is_admin") if k in changes}

    current = await _dealer(conn, dealer_id)
    if current is None:
        return None
    if dealership_changes:
        await conn.execute(update(dealerships).where(dealerships.c.dealer_id == dealer_id).values(**dealership_changes))
    if owner_changes and current["owner_user_id"]:
        try:
            async with conn.begin_nested():
                await conn.execute(update(users).where(users.c.user_id == current["owner_user_id"]).values(**owner_changes))
        except IntegrityError as exc:
            raise DuplicateEmailError(changes.get("email", "")) from exc
    if changes:
        await _audit(conn, actor, "update_dealer", dealer_id, changes)
    return await _dealer(conn, dealer_id)


async def reset_owner_passkeys(conn: AsyncConnection, dealer_id: str, actor: Actor) -> str | None:
    """Deletes the dealership owner's passkeys (the oldest owner, as for the password reset);
    their user_id, or None if there is no such dealership or owner. PasskeysUnavailable if
    atoloans-auth didn't do it (nothing is recorded then)."""
    current = await _dealer(conn, dealer_id)
    if current is None or not current["owner_user_id"]:
        return None
    await auth_client.reset_passkeys(current["owner_user_id"])
    await _audit(conn, actor, "reset_passkeys", dealer_id, {"user_id": current["owner_user_id"]})
    return current["owner_user_id"]


async def reset_dealer_password(conn: AsyncConnection, dealer_id: str, actor: Actor) -> tuple[str, str] | None:
    """(owner user_id, new one-time password) for the dealership's owner, or None if there
    is no such dealership or owner. The owner must replace it at sign-in."""
    current = await _dealer(conn, dealer_id)
    if current is None or not current["owner_user_id"]:
        return None
    password = temporary_password()
    password_hash = await run_in_threadpool(hash_password, password)
    await conn.execute(
        update(users).where(users.c.user_id == current["owner_user_id"]).values(password_hash=password_hash, must_change_password=True)
    )
    await _audit(conn, actor, "reset_password", dealer_id, {"user_id": current["owner_user_id"]})
    return current["owner_user_id"], password
