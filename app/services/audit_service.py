from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.dealer_user_table import admin_audit_table


class Actor(Protocol):
    dealer_id: str
    user_id: str


def actor_columns(actor: Actor) -> dict:
    """Who acted: their dealership (actor_dealer_id) and, since step 5a, the user."""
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
