"""
Several users per dealership (auth plan step 5a): roles owner ⊃ manager ⊃ staff, read
from the database on every request, and the owner's /dealership/users.
"""
import pytest
from sqlalchemy import delete, select, update

import app.core.dependencies as dependencies
from app.db import get_engine
from app.models.dealer_user_table import admin_audit_table, dealer_user_table
from tests.conftest import add_dealership, add_user, remove_dealership, sign_in


@pytest.fixture
def ended(monkeypatch):
    calls = []

    async def end_user_sessions(user_id):
        calls.append(user_id)
        return True

    monkeypatch.setattr(dependencies, "end_user_sessions", end_user_sessions)
    return calls


@pytest.fixture(autouse=True)
async def _clean_audit():
    yield
    async with get_engine().begin() as conn:
        await conn.execute(delete(admin_audit_table).where(admin_audit_table.c.target_type == "user"))


async def _set(user_id, **values):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.user_id == user_id).values(**values))


# Each route stands for its group: billing (owner), QR codes (manager), users (owner)
ROUTES = {"owner": [("GET", "/billing/plan"), ("GET", "/dealership/users")], "manager": [("GET", "/qr-codes/me")],
          "staff": [("GET", "/auth/me")]}


@pytest.mark.parametrize("role,allowed", [
    ("owner", {"owner", "manager", "staff"}),
    ("manager", {"manager", "staff"}),
    ("staff", {"staff"}),
])
async def test_each_role_reaches_only_its_routes(client, logged_in_dealer, role, allowed):
    user = await add_user(logged_in_dealer["dealer_id"], role)
    sign_in(client, user)
    for needed, routes in ROUTES.items():
        for method, path in routes:
            status = (await client.request(method, path)).status_code
            if needed in allowed:
                assert status != 403, (role, path)
            else:
                assert status == 403, (role, path)


async def test_the_database_role_counts_not_the_token(client, logged_in_dealer):
    # The token still says owner; the owner has since been made staff (another owner exists)
    await add_user(logged_in_dealer["dealer_id"], "owner")
    await _set(logged_in_dealer["user_id"], role="staff")
    assert (await client.get("/dealership/users")).status_code == 403
    me = (await client.get("/auth/me")).json()
    assert (me["user_id"], me["dealer_id"], me["role"]) == (logged_in_dealer["user_id"], logged_in_dealer["dealer_id"], "staff")


async def test_owner_adds_a_user_who_must_change_the_password(client, logged_in_dealer, ended):
    created = await client.post("/dealership/users", json={"email": "New.Staff@Example.com", "name": "New", "role": "staff"})
    assert created.status_code == 201
    body = created.json()
    assert body["email"] == "new.staff@example.com" and body["role"] == "staff"
    assert body["must_change_password"] is True and body["active"] is True and len(body["temporary_password"]) >= 16
    listed = (await client.get("/dealership/users")).json()
    assert [u["user_id"] for u in listed] == [logged_in_dealer["user_id"], body["user_id"]]
    assert "temporary_password" not in listed[1] and "password_hash" not in listed[1]
    # Same email, any case: 409
    again = await client.post("/dealership/users", json={"email": "new.staff@EXAMPLE.com", "name": "X", "role": "staff"})
    assert again.status_code == 409
    assert ended == []


async def test_role_change_deactivation_and_reset_end_that_users_sessions(client, logged_in_dealer, ended):
    staff = await add_user(logged_in_dealer["dealer_id"], "staff")
    url = f"/dealership/users/{staff['user_id']}"
    resp = await client.patch(url, json={"role": "manager"})
    assert resp.status_code == 200 and resp.json()["role"] == "manager"
    assert ended == [staff["user_id"]]
    # No change: nothing ends
    assert (await client.patch(url, json={"role": "manager"})).status_code == 200
    assert ended == [staff["user_id"]]
    assert (await client.patch(url, json={"active": False})).json()["active"] is False
    reset = await client.post(f"{url}/reset-password")
    assert reset.status_code == 200 and len(reset.json()["temporary_password"]) >= 16
    assert ended == [staff["user_id"]] * 3
    # The deactivated user is refused at once
    sign_in(client, staff)
    assert (await client.get("/auth/me")).status_code == 401
    async with get_engine().connect() as conn:
        actions = (await conn.execute(select(admin_audit_table.c.action, admin_audit_table.c.actor_user_id)
                                      .where(admin_audit_table.c.target_id == staff["user_id"]))).all()
    assert {a.action for a in actions} == {"update_user", "reset_password"}
    assert {a.actor_user_id for a in actions} == {logged_in_dealer["user_id"]}


async def test_a_dealership_always_keeps_an_active_owner(client, logged_in_dealer, ended):
    me = f"/dealership/users/{logged_in_dealer['user_id']}"
    assert (await client.patch(me, json={"role": "manager"})).status_code == 409
    assert (await client.patch(me, json={"active": False})).status_code == 409
    # With a second active owner, the first may step down
    second = await add_user(logged_in_dealer["dealer_id"], "owner")
    assert (await client.patch(me, json={"role": "manager"})).status_code == 200
    # ...and the remaining owner can't, nor can an inactive owner count
    sign_in(client, second)
    assert (await client.patch(f"/dealership/users/{second['user_id']}", json={"active": False})).status_code == 409
    assert ended == [logged_in_dealer["user_id"]]


async def test_users_of_another_dealership_are_not_found(client, logged_in_dealer, ended):
    other = await add_dealership()
    try:
        url = f"/dealership/users/{other['user_id']}"
        assert (await client.patch(url, json={"role": "staff"})).status_code == 404
        assert (await client.post(f"{url}/reset-password")).status_code == 404
        assert other["user_id"] not in [u["user_id"] for u in (await client.get("/dealership/users")).json()]
        assert ended == []
    finally:
        await remove_dealership(other["dealer_id"])


async def test_new_users_share_the_dealerships_data(client, logged_in_dealer):
    # A manager sees the same QR code as the owner: data hangs off the dealership
    owners_code = (await client.post("/qr-codes", json={"label": "Front desk"})).json()["token"]
    manager = await add_user(logged_in_dealer["dealer_id"], "manager")
    sign_in(client, manager)
    assert (await client.get("/qr-codes/me")).json()["token"] == owners_code
