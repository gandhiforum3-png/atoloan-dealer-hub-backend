from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.dealer_user_table import admin_audit_table

# A dealership user (user_id, dealer_id) or, on /admin since step 5c, a staff member (staff_id)
Actor = Any


def actor_columns(actor: Actor) -> dict:
    """Who acted: a staff member (actor_staff_id), or a dealership user (their user and
    dealership). Rows from before step 5c name admins by their dealer user."""
    staff_id = getattr(actor, "staff_id", None)
    if staff_id:
        return {"actor_staff_id": staff_id, "actor_dealer_id": None, "actor_user_id": None}
    return {"actor_dealer_id": actor.dealer_id, "actor_user_id": actor.user_id}


async def record_admin_action(
    conn: AsyncConnection,
    actor: Actor,
    action: str,
    target_type: str,
    target_id: str | int,
    details: dict | None = None,
) -> None:
    """Append to admin_audit_log in the caller's transaction."""
    await conn.execute(
        admin_audit_table.insert().values(
            **actor_columns(actor),
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            details=details,
        )
    )
