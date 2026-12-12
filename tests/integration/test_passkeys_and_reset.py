"""
Auth plan step 5b in dealer-hub: the routes atoloans-auth uses for password reset
(/internal/auth/users/lookup, /internal/auth/users/{id}/password), and passkey status and
resets for owners and admins (atoloans-auth keeps the passkeys; faked here).
"""
import pytest
from sqlalchemy import delete, select, update

import app.core.dependencies as dependencies
from app.core.security import login_throttle
from app.db import get_engine
from app.models.dealer_user_table import admin_audit_table, dealer_user_table, dealership_table
from app.services import auth_client
from tests.conftest import add_dealership, add_user, remove_dealership, sign_in
from tests.tokens import bearer, service_token

AUTH = bearer(service_token("atoloans-auth", ["dealers:authenticate"]))
NEW_PASSWORD = "a-brand-new-long-password"


@pytest.fixture(autouse=True)
async def _clean():
    login_throttle._failures.clear()
    yield
    login_throttle._failures.clear()
    async with get_engine().begin() as conn:
        await conn.execute(delete(admin_audit_table).where(
            admin_audit_table.c.action.in_(["reset_passkeys", "password_reset_by_email"])))


@pytest.fixture
def ended(monkeypatch):
    calls = []

    async def end_user_sessions(user_id):
        calls.append(user_id)
        return True

    monkeypatch.setattr(dependencies, "end_user_sessions", end_user_sessions)
    return calls


@pytest.fixture
def passkeys(monkeypatch):
    """atoloans-auth faked: state["status"] is what a status call returns (None = unavailable),
    state["reset_error"] makes a reset fail; state["reset"] records resets."""
    state = {"status": {}, "reset": [], "asked": [], "reset_error": None}

    async def passkey_status(user_ids):
        state["asked"].append(list(user_ids))
        return state["status"]

    async def reset_passkeys(user_id):
        if state["reset_error"]:
            raise state["reset_error"]
        state["reset"].append(user_id)

    monkeypatch.setattr(auth_client, "passkey_status", passkey_status)
    monkeypatch.setattr(auth_client, "reset_passkeys", reset_passkeys)
    return state


async def _set(table, key, value, **values):
    async with get_engine().begin() as conn:
        await conn.execute(update(table).where(key == value).values(**values))


async def _audit(action):
    async with get_engine().connect() as conn:
        return (await conn.execute(select(admin_audit_table.c.actor_user_id, admin_audit_table.c.target_id,
                                          admin_audit_table.c.details).where(admin_audit_table.c.action == action))).all()


# ── /internal/auth/users/lookup ───────────────────────────────────────────────────


async def test_lookup_finds_an_active_user_in_any_case(client, logged_in_dealer, caplog):
    resp = await client.post("/internal/auth/users/lookup", headers=AUTH, json={"email": logged_in_dealer["email"].upper()})
    assert resp.status_code == 200
    assert resp.json() == {"user_id": logged_in_dealer["user_id"], "email": logged_in_dealer["email"], "name": "Test Dealer"}


async def test_lookup_404s_for_unknown_inactive_or_closed(client, logged_in_dealer, caplog):
    caplog.set_level("INFO")
    unknown = await client.post("/internal/auth/users/lookup", headers=AUTH, json={"email": "nobody@example.com"})
    assert unknown.status_code == 404 and "nobody@example.com" not in caplog.text
    await _set(dealer_user_table, dealer_user_table.c.user_id, logged_in_dealer["user_id"], is_active=False)
    assert (await client.post("/internal/auth/users/lookup", headers=AUTH,
                              json={"email": logged_in_dealer["email"]})).status_code == 404
    await _set(dealer_user_table, dealer_user_table.c.user_id, logged_in_dealer["user_id"], is_active=True)
    await _set(dealership_table, dealership_table.c.dealer_id, logged_in_dealer["dealer_id"], is_active=False)
    assert (await client.post("/internal/auth/users/lookup", headers=AUTH,
                              json={"email": logged_in_dealer["email"]})).status_code == 404


@pytest.mark.parametrize("headers,status", [
    ({}, 401),
    (bearer(service_token("bank-finder", ["dealers:authenticate"])), 403),
    (bearer(service_token("atoloans-auth", ["banknetwork:read"])), 403),
])
async def test_only_atoloans_auth_may_look_up_or_set(client, logged_in_dealer, headers, status):
    client.headers.pop("X-Auth-Request-Access-Token", None)
    assert (await client.post("/internal/auth/users/lookup", headers=headers,
                              json={"email": logged_in_dealer["email"]})).status_code == status
    assert (await client.post(f"/internal/auth/users/{logged_in_dealer['user_id']}/password", headers=headers,
                              json={"new_password": NEW_PASSWORD})).status_code == status


async def test_a_dealers_own_token_cant_use_internal_routes(client, logged_in_dealer):
    # signed in through the gateway, no service token
    assert (await client.post("/internal/auth/users/lookup", json={"email": logged_in_dealer["email"]})).status_code in (401, 403)


# ── /internal/auth/users/{id}/password ────────────────────────────────────────────


async def test_reset_password_works_at_the_next_sign_in(client, logged_in_dealer, ended):
    await _set(dealer_user_table, dealer_user_table.c.user_id, logged_in_dealer["user_id"], must_change_password=True)
    resp = await client.post(f"/internal/auth/users/{logged_in_dealer['user_id']}/password", headers=AUTH,
                             json={"new_password": NEW_PASSWORD})
    assert resp.status_code == 204
    old = await client.post("/internal/auth/dealer-login", headers=AUTH,
                            json={"email": logged_in_dealer["email"], "password": logged_in_dealer["password"]})
    new = await client.post("/internal/auth/dealer-login", headers=AUTH,
                            json={"email": logged_in_dealer["email"], "password": NEW_PASSWORD})
    assert old.status_code == 401 and new.status_code == 200
    assert new.json()["must_change_password"] is False
    assert ended == []  # atoloans-auth ends the sessions itself; never called back
    assert await _audit("password_reset_by_email") == [(logged_in_dealer["user_id"], logged_in_dealer["user_id"], None)]


@pytest.mark.parametrize("password,message", [
    ("short", "at least 12 characters"),
    ("é" * 40, "at most 72 bytes"),
])
async def test_password_rules_are_a_plain_422(client, logged_in_dealer, password, message):
    resp = await client.post(f"/internal/auth/users/{logged_in_dealer['user_id']}/password", headers=AUTH,
                             json={"new_password": password})
    assert resp.status_code == 422 and message in resp.json()["detail"]


async def test_set_password_404s_for_unknown_or_inactive(client, logged_in_dealer):
    assert (await client.post("/internal/auth/users/USR-999999/password", headers=AUTH,
                              json={"new_password": NEW_PASSWORD})).status_code == 404
    await _set(dealership_table, dealership_table.c.dealer_id, logged_in_dealer["dealer_id"], is_active=False)
    assert (await client.post(f"/internal/auth/users/{logged_in_dealer['user_id']}/password", headers=AUTH,
                              json={"new_password": NEW_PASSWORD})).status_code == 404


# ── Owners: passkey status and resets ─────────────────────────────────────────────


async def test_users_list_shows_passkeys(client, logged_in_dealer, passkeys):
    staff = await add_user(logged_in_dealer["dealer_id"], "staff")
    passkeys["status"] = {logged_in_dealer["user_id"]: {"passkeys": 2, "enroll_deadline": None},
                          staff["user_id"]: {"passkeys": 0, "enroll_deadline": "2026-12-25T00:00:00Z"}}
    resp = await client.get("/dealership/users")
    assert resp.status_code == 200
    by_id = {u["user_id"]: u for u in resp.json()}
    assert (by_id[logged_in_dealer["user_id"]]["passkeys"], by_id[logged_in_dealer["user_id"]]["passkey_deadline"]) == (2, None)
    assert by_id[staff["user_id"]]["passkeys"] == 0
    assert by_id[staff["user_id"]]["passkey_deadline"].startswith("2026-12-25T00:00:00")
    assert sorted(passkeys["asked"][0]) == sorted([logged_in_dealer["user_id"], staff["user_id"]])


async def test_users_list_still_loads_when_atoloans_auth_cant_say(client, logged_in_dealer, passkeys):
    passkeys["status"] = None
    resp = await client.get("/dealership/users")
    assert resp.status_code == 200
    assert {(u["passkeys"], u["passkey_deadline"]) for u in resp.json()} == {(None, None)}


async def test_owner_resets_another_users_passkeys(client, logged_in_dealer, passkeys):
    staff = await add_user(logged_in_dealer["dealer_id"], "staff")
    resp = await client.post(f"/dealership/users/{staff['user_id']}/reset-passkeys")
    assert resp.status_code == 204
    assert passkeys["reset"] == [staff["user_id"]]
    assert await _audit("reset_passkeys") == [(logged_in_dealer["user_id"], staff["user_id"], None)]


async def test_owner_cant_reset_their_own_passkeys(client, logged_in_dealer, passkeys):
    resp = await client.post(f"/dealership/users/{logged_in_dealer['user_id']}/reset-passkeys")
    assert resp.status_code == 409 and "another owner" in resp.json()["detail"]
    assert passkeys["reset"] == []


async def test_owner_cant_reset_another_dealerships_user(client, logged_in_dealer, passkeys):
    other = await add_dealership()
    try:
        assert (await client.post(f"/dealership/users/{other['user_id']}/reset-passkeys")).status_code == 404
        assert passkeys["reset"] == []
    finally:
        await remove_dealership(other["dealer_id"])


@pytest.mark.parametrize("role", ["manager", "staff"])
async def test_only_owners_reset_passkeys(client, logged_in_dealer, passkeys, role):
    user = await add_user(logged_in_dealer["dealer_id"], role)
    sign_in(client, user)
    assert (await client.post(f"/dealership/users/{logged_in_dealer['user_id']}/reset-passkeys")).status_code == 403
    assert passkeys["reset"] == []


async def test_reset_unavailable_is_503_and_not_recorded(client, logged_in_dealer, passkeys):
    staff = await add_user(logged_in_dealer["dealer_id"], "staff")
    passkeys["reset_error"] = auth_client.PasskeysUnavailable("down")
    assert (await client.post(f"/dealership/users/{staff['user_id']}/reset-passkeys")).status_code == 503
    assert await _audit("reset_passkeys") == []


# ── Admins ────────────────────────────────────────────────────────────────────────


async def test_admin_sees_and_resets_the_owners_passkeys(client, logged_in_dealer, passkeys):
    await _set(dealer_user_table, dealer_user_table.c.user_id, logged_in_dealer["user_id"], is_admin=True)
    target = await add_dealership()
    try:
        await add_user(target["dealer_id"], "owner")  # a newer owner: the oldest is the target
        passkeys["status"] = {target["user_id"]: {"passkeys": 0, "enroll_deadline": "2026-12-20T00:00:00Z"}}
        listing = {d["dealer_id"]: d for d in (await client.get("/admin/dealers")).json()}
        assert listing[target["dealer_id"]]["owner_passkeys"] == 0
        assert listing[target["dealer_id"]]["owner_passkey_deadline"].startswith("2026-12-20")
        assert listing[logged_in_dealer["dealer_id"]]["owner_passkeys"] is None  # not in atoloans-auth's answer

        resp = await client.post(f"/admin/dealers/{target['dealer_id']}/reset-passkeys")
        assert resp.status_code == 204
        assert passkeys["reset"] == [target["user_id"]]
        assert await _audit("reset_passkeys") == [(logged_in_dealer["user_id"], target["dealer_id"], {"user_id": target["user_id"]})]
        assert (await client.post("/admin/dealers/DLR-999999/reset-passkeys")).status_code == 404
    finally:
        await remove_dealership(target["dealer_id"])


async def test_admin_list_loads_when_atoloans_auth_cant_say(client, logged_in_dealer, passkeys):
    await _set(dealer_user_table, dealer_user_table.c.user_id, logged_in_dealer["user_id"], is_admin=True)
    passkeys["status"] = None
    rows = (await client.get("/admin/dealers")).json()
    assert rows and {(r["owner_passkeys"], r["owner_passkey_deadline"]) for r in rows} == {(None, None)}


async def test_non_admins_cant_reset_owners_passkeys(client, logged_in_dealer, passkeys):
    assert (await client.post(f"/admin/dealers/{logged_in_dealer['dealer_id']}/reset-passkeys")).status_code == 403
    assert passkeys["reset"] == []
