"""
/admin/dealers access control and account-state enforcement
(inactive accounts, forced password change, audit log).
"""
import pytest
from sqlalchemy import select, update

from app.db import get_engine
from app.models.dealer_user_table import admin_audit_table, dealer_user_table
from tests.conftest import STAFF_ID, add_user, remove_dealership, sign_in_staff
from tests.tokens import dealer_token, gateway_headers, staff_token


async def _set(dealer_id: str, **values) -> None:
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == dealer_id).values(**values))


@pytest.mark.asyncio
async def test_dealers_cannot_use_admin_routes(client, logged_in_dealer):
    # Any dealer, even one the old is_admin flag marked: their token is for another audience
    await _set(logged_in_dealer["dealer_id"], is_admin=True)
    assert (await client.get("/admin/dealers")).status_code == 401
    response = await client.post(f"/admin/dealers/{logged_in_dealer['dealer_id']}/reset-password")
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [{"typ": "dealer"}, {"roles": ()}, {"aud": "atoloans-dealer-api"}])
async def test_only_a_staff_token_opens_admin_routes(client, kwargs):
    client.headers.update(gateway_headers(staff_token(**kwargs)))
    assert (await client.get("/admin/dealers")).status_code == 401
    client.headers.update(gateway_headers(staff_token()))
    assert (await client.get("/admin/dealers")).status_code == 200


@pytest.mark.asyncio
async def test_a_staff_token_never_opens_dealer_routes(client):
    sign_in_staff(client)
    for path in ("/auth/me", "/banks/network", "/applications"):
        assert (await client.get(path)).status_code == 401


@pytest.mark.asyncio
async def test_admin_me_is_the_staff_member(client):
    sign_in_staff(client)
    me = (await client.get("/admin/me")).json()
    assert me["staff_id"] == STAFF_ID and me["email"] == "stf-000001@atoloan.test"


@pytest.mark.asyncio
async def test_auth_me_no_longer_says_admin(client, logged_in_dealer):
    assert "is_admin" not in (await client.get("/auth/me")).json()


@pytest.mark.asyncio
async def test_deactivated_dealer_is_signed_out(client, logged_in_dealer):
    await _set(logged_in_dealer["dealer_id"], is_active=False)
    assert (await client.get("/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_reset_forces_password_change_and_is_audited(client, logged_in_dealer):
    sign_in_staff(client)
    created = await client.post(
        "/admin/dealers",
        json={"email": "target-dealer@example.com", "name": "T", "dealership_name": "T Auto"},
    )
    assert created.status_code == 201
    target_id = created.json()["dealer_id"]
    # Admin never chooses the password — a one-time one comes back once
    assert len(created.json()["temporary_password"]) >= 16
    assert created.json()["must_change_password"] is True
    try:
        reset = await client.post(f"/admin/dealers/{target_id}/reset-password")
        temp = reset.json()["temporary_password"]

        # The dealer signs in (atoloans-auth checks the temporary password): only /auth/*
        # works until it's changed
        owner_id = created.json()["owner_user_id"]
        assert owner_id.startswith("USR-") and created.json()["user_count"] == 1
        client.headers.update(gateway_headers(dealer_token(owner_id, target_id)))
        me = await client.get("/auth/me")
        assert me.json()["must_change_password"] is True
        assert (await client.get("/banks/network")).status_code == 403

        changed = await client.post(
            "/auth/change-password", json={"current_password": temp, "new_password": "a-new-long-password"}
        )
        assert changed.status_code == 200
        assert (await client.get("/banks/network")).status_code == 200

        async with get_engine().connect() as conn:
            rows = (
                await conn.execute(
                    select(admin_audit_table.c.action, admin_audit_table.c.actor_dealer_id,
                           admin_audit_table.c.actor_user_id, admin_audit_table.c.actor_staff_id).where(
                        admin_audit_table.c.target_type == "dealer", admin_audit_table.c.target_id == target_id
                    )
                )
            ).all()
        assert {r.action for r in rows} == {"create_dealer", "reset_password"}
        assert {(r.actor_dealer_id, r.actor_user_id, r.actor_staff_id) for r in rows} == {(None, None, STAFF_ID)}
    finally:
        async with get_engine().begin() as conn:
            await conn.execute(admin_audit_table.delete().where(admin_audit_table.c.target_id == target_id))
        await remove_dealership(target_id)


@pytest.mark.asyncio
async def test_password_over_72_bytes_is_422_not_500(client, logged_in_dealer):
    response = await client.post(
        "/auth/change-password", json={"current_password": "x" * 100, "new_password": "a-new-long-password"}
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_is_admin_is_no_longer_accepted(client, logged_in_dealer):
    sign_in_staff(client)
    created = await client.post("/admin/dealers", json={"email": "flag@example.com", "name": "F", "dealership_name": "F Auto",
                                                        "is_admin": True})
    try:
        assert created.status_code == 201 and "is_admin" not in created.json()
        async with get_engine().connect() as conn:
            flag = await conn.scalar(select(dealer_user_table.c.is_admin).where(dealer_user_table.c.dealer_id == created.json()["dealer_id"]))
        assert flag is False
    finally:
        async with get_engine().begin() as conn:
            await conn.execute(admin_audit_table.delete().where(admin_audit_table.c.target_id == created.json()["dealer_id"]))
        await remove_dealership(created.json()["dealer_id"])


@pytest.mark.asyncio
async def test_dealer_list_shows_the_owner_and_user_count(client, logged_in_dealer):
    await add_user(logged_in_dealer["dealer_id"], "staff")
    sign_in_staff(client)
    rows = {r["dealer_id"]: r for r in (await client.get("/admin/dealers")).json()}
    mine = rows[logged_in_dealer["dealer_id"]]
    assert mine["owner_user_id"] == logged_in_dealer["user_id"]
    assert mine["email"] == logged_in_dealer["email"] and mine["user_count"] == 2


@pytest.mark.asyncio
async def test_a_closed_dealership_signs_out_every_user(client, logged_in_dealer):
    sign_in_staff(client)
    created = (await client.post("/admin/dealers", json={"email": "closing@example.com", "name": "C", "dealership_name": "C Auto"})).json()
    try:
        staff = await add_user(created["dealer_id"], "staff")
        assert (await client.patch(f"/admin/dealers/{created['dealer_id']}", json={"is_active": False})).status_code == 200
        client.headers.update(gateway_headers(dealer_token(staff["user_id"], staff["dealer_id"])))
        assert (await client.get("/auth/me")).status_code == 401
    finally:
        await remove_dealership(created["dealer_id"])
