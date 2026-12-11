"""
A dealer's Hydra sessions end after their password changes, an admin resets it, or
an admin deactivates them, and only once that change is committed.
"""
import pytest
from sqlalchemy import select, update

import app.core.dependencies as dependencies
from app.db import get_engine
from app.models.dealer_user_table import admin_audit_table, dealer_user_table


@pytest.fixture
def ended(monkeypatch):
    """Each call records the dealer and the row as committed at that moment."""
    calls = []

    async def end_dealer_sessions(dealer_id):
        async with get_engine().connect() as conn:
            row = (await conn.execute(
                select(dealer_user_table.c.password_hash, dealer_user_table.c.is_active)
                .where(dealer_user_table.c.dealer_id == dealer_id)
            )).first()
        calls.append((dealer_id, row))
        return True

    monkeypatch.setattr(dependencies, "end_dealer_sessions", end_dealer_sessions)
    return calls


async def _row(dealer_id):
    async with get_engine().connect() as conn:
        return (await conn.execute(
            select(dealer_user_table.c.password_hash, dealer_user_table.c.is_active)
            .where(dealer_user_table.c.dealer_id == dealer_id)
        )).first()


async def _set(dealer_id, **values):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == dealer_id).values(**values))


@pytest.mark.asyncio
async def test_password_change_ends_sessions_after_the_commit(client, logged_in_dealer, ended):
    before = await _row(logged_in_dealer["dealer_id"])
    response = await client.post("/auth/change-password", json={
        "current_password": logged_in_dealer["password"], "new_password": "another-long-password"})
    assert response.status_code == 200
    assert len(ended) == 1
    dealer_id, committed = ended[0]
    assert dealer_id == logged_in_dealer["dealer_id"]
    assert committed.password_hash != before.password_hash  # the new password was already saved


@pytest.mark.asyncio
async def test_a_refused_password_change_ends_nothing(client, logged_in_dealer, ended):
    response = await client.post("/auth/change-password", json={
        "current_password": "wrong-password-here", "new_password": "another-long-password"})
    assert response.status_code == 401
    assert ended == []


@pytest.mark.asyncio
async def test_password_change_still_succeeds_when_atoloans_auth_is_down(client, logged_in_dealer, monkeypatch):
    async def down(dealer_id):
        return False  # end_dealer_sessions logs and returns False; it never raises

    monkeypatch.setattr(dependencies, "end_dealer_sessions", down)
    response = await client.post("/auth/change-password", json={
        "current_password": logged_in_dealer["password"], "new_password": "another-long-password"})
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_admin_reset_and_deactivation_end_sessions(client, logged_in_dealer, ended):
    await _set(logged_in_dealer["dealer_id"], is_admin=True)
    created = await client.post("/admin/dealers", json={
        "email": "revoke-target@example.com", "name": "T", "dealership_name": "T Auto"})
    assert created.status_code == 201
    target = created.json()["dealer_id"]
    try:
        assert ended == []  # creating a dealer ends nothing

        assert (await client.post(f"/admin/dealers/{target}/reset-password")).status_code == 200
        assert [d for d, _ in ended] == [target]

        # A change that doesn't deactivate ends nothing
        assert (await client.patch(f"/admin/dealers/{target}", json={"name": "New Name"})).status_code == 200
        assert len(ended) == 1

        assert (await client.patch(f"/admin/dealers/{target}", json={"is_active": False})).status_code == 200
        assert ended[-1][0] == target and ended[-1][1].is_active is False  # already committed
        assert len(ended) == 2

        # Unknown dealer: 404, nothing ended
        assert (await client.post("/admin/dealers/DLR-999999/reset-password")).status_code == 404
        assert len(ended) == 2
    finally:
        async with get_engine().begin() as conn:
            await conn.execute(admin_audit_table.delete().where(admin_audit_table.c.target_id == target))
            await conn.execute(dealer_user_table.delete().where(dealer_user_table.c.dealer_id == target))
