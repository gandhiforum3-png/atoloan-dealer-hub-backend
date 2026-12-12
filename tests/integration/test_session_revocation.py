"""
A user's Hydra sessions end after their password changes, an admin resets it, an admin
closes their dealership, or their owner changes their role, resets their password or
deactivates them — and only once that change is committed.
"""
import pytest
from sqlalchemy import select, update

import app.core.dependencies as dependencies
from app.db import get_engine
from app.models.dealer_user_table import admin_audit_table, dealer_user_table
from tests.conftest import remove_dealership


@pytest.fixture
def ended(monkeypatch):
    """Each call records the user and their row as committed at that moment."""
    calls = []

    async def end_user_sessions(user_id):
        calls.append((user_id, await _row(user_id)))
        return True

    monkeypatch.setattr(dependencies, "end_user_sessions", end_user_sessions)
    return calls


async def _row(user_id):
    async with get_engine().connect() as conn:
        return (await conn.execute(
            select(dealer_user_table.c.password_hash, dealer_user_table.c.is_active)
            .where(dealer_user_table.c.user_id == user_id)
        )).first()


async def _set(dealer_id, **values):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == dealer_id).values(**values))


@pytest.mark.asyncio
async def test_password_change_ends_sessions_after_the_commit(client, logged_in_dealer, ended):
    before = await _row(logged_in_dealer["user_id"])
    response = await client.post("/auth/change-password", json={
        "current_password": logged_in_dealer["password"], "new_password": "another-long-password"})
    assert response.status_code == 200
    assert len(ended) == 1
    user_id, committed = ended[0]
    assert user_id == logged_in_dealer["user_id"]
    assert committed.password_hash != before.password_hash  # the new password was already saved


@pytest.mark.asyncio
async def test_a_refused_password_change_ends_nothing(client, logged_in_dealer, ended):
    response = await client.post("/auth/change-password", json={
        "current_password": "wrong-password-here", "new_password": "another-long-password"})
    assert response.status_code == 401
    assert ended == []


@pytest.mark.asyncio
async def test_password_change_still_succeeds_when_atoloans_auth_is_down(client, logged_in_dealer, monkeypatch):
    async def down(user_id):
        return False  # end_user_sessions logs and returns False; it never raises

    monkeypatch.setattr(dependencies, "end_user_sessions", down)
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
    owner = created.json()["owner_user_id"]
    try:
        assert ended == []  # creating a dealer ends nothing

        assert (await client.post(f"/admin/dealers/{target}/reset-password")).status_code == 200
        assert [u for u, _ in ended] == [owner]

        # A change that doesn't deactivate ends nothing
        assert (await client.patch(f"/admin/dealers/{target}", json={"name": "New Name"})).status_code == 200
        assert len(ended) == 1

        assert (await client.patch(f"/admin/dealers/{target}", json={"is_active": False})).status_code == 200
        assert ended[-1][0] == owner and len(ended) == 2

        # Unknown dealer: 404, nothing ended
        assert (await client.post("/admin/dealers/DLR-999999/reset-password")).status_code == 404
        assert len(ended) == 2
    finally:
        async with get_engine().begin() as conn:
            await conn.execute(admin_audit_table.delete().where(admin_audit_table.c.target_id == target))
        await remove_dealership(target)
