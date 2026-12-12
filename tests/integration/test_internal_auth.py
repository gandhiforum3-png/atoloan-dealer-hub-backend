"""
/internal/auth: atoloans-auth checks a dealer's password here. Only atoloans-auth's
service token (scope dealers:authenticate) may call it: not bank-finder's, nor a dealer's.
"""
import pytest
from sqlalchemy import update

from app.core.security import login_throttle
from app.db import get_engine
from app.models.dealer_user_table import dealer_user_table, dealership_table

from tests.conftest import add_user
from tests.tokens import bearer, service_token

AUTH = bearer(service_token("atoloans-auth", ["dealers:authenticate"]))


@pytest.fixture(autouse=True)
def auth_token():
    login_throttle._failures.clear()
    yield
    login_throttle._failures.clear()


async def _set(user_id, **values):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.user_id == user_id).values(**values))


async def _set_dealership(dealer_id, **values):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealership_table).where(dealership_table.c.dealer_id == dealer_id).values(**values))


async def test_right_password_returns_the_dealer(client, logged_in_dealer):
    resp = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": logged_in_dealer["email"].upper(), "password": logged_in_dealer["password"], "client_ip": "203.0.113.9"})
    assert resp.status_code == 200
    assert resp.json() == {"user_id": logged_in_dealer["user_id"], "dealer_id": logged_in_dealer["dealer_id"],
                           "email": logged_in_dealer["email"], "name": "Test Dealer", "dealership_name": "Test Auto Group",
                           "role": "owner", "is_admin": False, "must_change_password": False}


async def test_each_user_of_a_dealership_signs_in_as_themselves(client, logged_in_dealer):
    staff = await add_user(logged_in_dealer["dealer_id"], "staff")
    resp = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": staff["email"], "password": staff["password"]})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["user_id"], body["dealer_id"], body["role"]) == (staff["user_id"], logged_in_dealer["dealer_id"], "staff")


async def test_a_closed_dealership_signs_none_of_its_users_in(client, logged_in_dealer):
    await _set_dealership(logged_in_dealer["dealer_id"], is_active=False)
    resp = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": logged_in_dealer["email"], "password": logged_in_dealer["password"]})
    assert resp.status_code == 401
    assert (await client.get(f"/internal/auth/users/{logged_in_dealer['user_id']}", headers=AUTH)).status_code == 404


async def test_wrong_password_unknown_email_and_deactivated_all_look_the_same(client, logged_in_dealer):
    wrong = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": logged_in_dealer["email"], "password": "not-the-password"})
    unknown = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": "nobody@example.com", "password": "whatever-password"})
    await _set(logged_in_dealer["user_id"], is_active=False)
    deactivated = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": logged_in_dealer["email"], "password": logged_in_dealer["password"]})
    assert {r.status_code for r in (wrong, unknown, deactivated)} == {401}
    assert wrong.json() == unknown.json() == deactivated.json()


async def test_throttled_per_email_and_ip(client, logged_in_dealer):
    body = {"email": logged_in_dealer["email"], "password": "not-the-password", "client_ip": "203.0.113.9"}
    for _ in range(login_throttle.MAX_FAILURES):
        assert (await client.post("/internal/auth/dealer-login", headers=AUTH, json=body)).status_code == 401
    right = {**body, "password": logged_in_dealer["password"]}
    assert (await client.post("/internal/auth/dealer-login", headers=AUTH, json=right)).status_code == 429
    # another address isn't locked out by someone else's guessing
    assert (await client.post("/internal/auth/dealer-login", headers=AUTH, json={**right, "client_ip": "198.51.100.7"})).status_code == 200


async def test_active_user_lookup(client, logged_in_dealer):
    resp = await client.get(f"/internal/auth/users/{logged_in_dealer['user_id']}", headers=AUTH)
    assert resp.status_code == 200
    assert (resp.json()["user_id"], resp.json()["dealer_id"]) == (logged_in_dealer["user_id"], logged_in_dealer["dealer_id"])
    await _set(logged_in_dealer["user_id"], is_active=False)
    assert (await client.get(f"/internal/auth/users/{logged_in_dealer['user_id']}", headers=AUTH)).status_code == 404
    assert (await client.get("/internal/auth/users/USR-999999", headers=AUTH)).status_code == 404
    # the old lookup by dealership is gone
    assert (await client.get(f"/internal/auth/dealers/{logged_in_dealer['dealer_id']}", headers=AUTH)).status_code == 404


@pytest.mark.parametrize("headers,status", [
    # no service token: the signed-in dealer's own gateway token is what's checked, and refused
    ({"Authorization": ""}, 403),
    ({"X-Service-Token": "an-old-shared-token"}, 403),
    (bearer(service_token("bank-finder", ["banknetwork:read"])), 403),          # a known service, but not atoloans-auth
    (bearer(service_token("bank-finder", ["dealers:authenticate"])), 403),      # even with the scope
    (bearer(service_token("atoloans-auth", ["banknetwork:read"])), 403),        # atoloans-auth, wrong scope
    (bearer(service_token("atoloans-auth", ["dealers:authenticate"], aud="atoloans-api")), 401),
    (bearer("wrong"), 401),
])
async def test_only_atoloans_auth_may_call(client, logged_in_dealer, headers, status):
    # client carries the signed-in dealer's gateway token too: a dealer's token is never enough
    login = await client.post("/internal/auth/dealer-login", headers=headers, json={
        "email": logged_in_dealer["email"], "password": logged_in_dealer["password"]})
    lookup = await client.get(f"/internal/auth/users/{logged_in_dealer['user_id']}", headers=headers)
    assert login.status_code == lookup.status_code == status


async def test_atoloans_auth_logged_as_the_caller(client, logged_in_dealer, caplog):
    caplog.set_level("INFO", logger="app.core.service_tokens")
    await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": logged_in_dealer["email"], "password": logged_in_dealer["password"]})
    assert "service call from atoloans-auth: POST /internal/auth/dealer-login" in caplog.text


async def test_password_over_bcrypts_limit_is_a_422(client):
    resp = await client.post("/internal/auth/dealer-login", headers=AUTH, json={"email": "a@example.com", "password": "x" * 73})
    assert resp.status_code == 422
