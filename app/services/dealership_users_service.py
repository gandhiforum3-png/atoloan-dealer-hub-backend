"""
A dealership's own users, managed by its owners (/dealership/users).

Every change is made under a lock on the dealership's user rows, so two owners editing
at once can't both demote the other and leave the dealership with no active owner.
"""
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.dealer_user_table import dealer_user_table as users, next_user_id
from app.services import auth_client
from app.services.audit_service import Actor, record_admin_action
from app.services.auth_service import hash_password
from app.services.dealer_admin_service import temporary_password

_FIELDS = (users.c.user_id, users.c.email, users.c.name, users.c.role, users.c.is_active.label("active"),
           users.c.must_change_password, users.c.last_login_at)


class DuplicateEmailError(Exception):
    pass


class LastOwnerError(Exception):
    """The change would leave the dealership without an active owner."""


async def _audit(conn: AsyncConnection, actor: Actor, action: str, user_id: str, details: dict | None = None) -> None:
    await record_admin_action(conn, actor, action, "user", user_id, details)


async def list_users(conn: AsyncConnection, dealer_id: str) -> list[dict]:
    rows = await conn.execute(select(*_FIELDS).where(users.c.dealer_id == dealer_id).order_by(users.c.created_at, users.c.user_id))
    return [dict(r) for r in rows.mappings().all()]


def with_passkeys(rows: list[dict], status: dict[str, dict] | None, *, key: str = "user_id",
                  count_field: str = "passkeys", deadline_field: str = "passkey_deadline") -> list[dict]:
    """Each row plus its passkey count and setup deadline from atoloans-auth; both None
    when atoloans-auth couldn't say (status None) or doesn't know the user."""
    for row in rows:
        entry = (status or {}).get(row.get(key)) or {}
        count = entry.get("passkeys")
        row[count_field] = count if isinstance(count, int) else None
        row[deadline_field] = entry.get("enroll_deadline") if row[count_field] is not None else None
    return rows


async def reset_user_passkeys(conn: AsyncConnection, dealer_id: str, user_id: str, actor: Actor) -> bool:
    """False if the user isn't in this dealership. PasskeysUnavailable if atoloans-auth
    didn't do it (nothing is recorded then)."""
    if await get_user(conn, dealer_id, user_id) is None:
        return False
    await auth_client.reset_passkeys(user_id)
    await _audit(conn, actor, "reset_passkeys", user_id)
    return True


async def get_user(conn: AsyncConnection, dealer_id: str, user_id: str) -> dict | None:
    row = (await conn.execute(select(*_FIELDS).where(users.c.dealer_id == dealer_id, users.c.user_id == user_id))).mappings().first()
    return dict(row) if row else None


async def _lock_dealership(conn: AsyncConnection, dealer_id: str) -> None:
    await conn.execute(select(users.c.user_id).where(users.c.dealer_id == dealer_id).with_for_update())


async def create_user(conn: AsyncConnection, dealer_id: str, email: str, name: str, role: str, actor: Actor) -> dict:
    user_id = await next_user_id(conn)
    password = temporary_password()
    password_hash = await run_in_threadpool(hash_password, password)
    try:
        async with conn.begin_nested():
            await conn.execute(users.insert().values(
                user_id=user_id, dealer_id=dealer_id, email=email.lower(), password_hash=password_hash,
                name=name, role=role, must_change_password=True,
            ))
    except IntegrityError as exc:
        raise DuplicateEmailError(email) from exc
    await _audit(conn, actor, "create_user", user_id, {"email": email.lower(), "role": role})
    return {**await get_user(conn, dealer_id, user_id), "temporary_password": password}


async def update_user(conn: AsyncConnection, dealer_id: str, user_id: str, role: str | None, active: bool | None,
                      actor: Actor) -> dict | None:
    """None if the user isn't in this dealership; LastOwnerError if no active owner would remain."""
    await _lock_dealership(conn, dealer_id)
    current = await get_user(conn, dealer_id, user_id)
    if current is None:
        return None
    changes = {}
    if role is not None and role != current["role"]:
        changes["role"] = role
    if active is not None and active != current["active"]:
        changes["is_active"] = active
    if not changes:
        return current
    new_role, new_active = changes.get("role", current["role"]), changes.get("is_active", current["active"])
    if current["role"] == "owner" and current["active"] and not (new_role == "owner" and new_active):
        others = await conn.scalar(select(func.count()).where(
            users.c.dealer_id == dealer_id, users.c.user_id != user_id, users.c.role == "owner", users.c.is_active.is_(True)))
        if not others:
            raise LastOwnerError
    await conn.execute(update(users).where(users.c.user_id == user_id).values(**changes))
    await _audit(conn, actor, "update_user", user_id, {k: v for k, v in changes.items()})
    return await get_user(conn, dealer_id, user_id)


async def reset_password(conn: AsyncConnection, dealer_id: str, user_id: str, actor: Actor) -> str | None:
    """A new one-time password, or None if the user isn't in this dealership."""
    if await get_user(conn, dealer_id, user_id) is None:
        return None
    password = temporary_password()
    password_hash = await run_in_threadpool(hash_password, password)
    await conn.execute(update(users).where(users.c.user_id == user_id).values(password_hash=password_hash, must_change_password=True))
    await _audit(conn, actor, "reset_password", user_id)
    return password
