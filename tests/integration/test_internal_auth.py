"""
/internal/auth: atoloans-auth checks a dealer's password here. Only atoloans-auth's
own token may call it: not bank-finder's, and not the old shared SERVICE_TOKEN.
"""
import pytest
from sqlalchemy import update

from app.core.config import get_settings
from app.core.security import login_throttle
from app.db import get_engine
from app.models.dealer_user_table import dealer_user_table

AUTH = {"X-Service-Token": "auth-to-dealer-hub"}


@pytest.fixture(autouse=True)
def auth_token(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "token_from_auth", "auth-to-dealer-hub")
    monkeypatch.setattr(settings, "token_from_bank_finder", "bank-finder-to-dealer-hub")
    login_throttle._failures.clear()
    yield
    login_throttle._failures.clear()


async def _set(dealer_id, **values):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == dealer_id).values(**values))


async def test_right_password_returns_the_dealer(client, logged_in_dealer):
    resp = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": logged_in_dealer["email"].upper(), "password": logged_in_dealer["password"], "client_ip": "203.0.113.9"})
    assert resp.status_code == 200
    assert resp.json() == {"dealer_id": logged_in_dealer["dealer_id"], "email": logged_in_dealer["email"],
                           "name": "Test Dealer", "dealership_name": "Test Auto Group", "is_admin": False,
                           "must_change_password": False}


async def test_wrong_password_unknown_email_and_deactivated_all_look_the_same(client, logged_in_dealer):
    wrong = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": logged_in_dealer["email"], "password": "not-the-password"})
    unknown = await client.post("/internal/auth/dealer-login", headers=AUTH, json={
        "email": "nobody@example.com", "password": "whatever-password"})
    await _set(logged_in_dealer["dealer_id"], is_active=False)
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


async def test_active_dealer_lookup(client, logged_in_dealer):
    resp = await client.get(f"/internal/auth/dealers/{logged_in_dealer['dealer_id']}", headers=AUTH)
    assert resp.status_code == 200 and resp.json()["dealer_id"] == logged_in_dealer["dealer_id"]
    await _set(logged_in_dealer["dealer_id"], is_active=False)
    assert (await client.get(f"/internal/auth/dealers/{logged_in_dealer['dealer_id']}", headers=AUTH)).status_code == 404
    assert (await client.get("/internal/auth/dealers/DLR-999999", headers=AUTH)).status_code == 404


@pytest.mark.parametrize("headers", [
    {},
    {"X-Service-Token": "test-service-token"},         # the old shared token can't say who's calling
    {"X-Service-Token": "bank-finder-to-dealer-hub"},  # a known service, but not atoloans-auth
    {"X-Service-Token": "wrong"},
])
async def test_only_atoloans_auth_may_call(client, logged_in_dealer, headers):
    login = await client.post("/internal/auth/dealer-login", headers=headers, json={
        "email": logged_in_dealer["email"], "password": logged_in_dealer["password"]})
    lookup = await client.get(f"/internal/auth/dealers/{logged_in_dealer['dealer_id']}", headers=headers)
    assert login.status_code == lookup.status_code == 401


async def test_password_over_bcrypts_limit_is_a_422(client):
    resp = await client.post("/internal/auth/dealer-login", headers=AUTH, json={"email": "a@example.com", "password": "x" * 73})
    assert resp.status_code == 422


async def test_old_login_route_still_works(client, logged_in_dealer):
    """The dealer UI's own login keeps working until the switch-over (step 3)."""
    resp = await client.post("/auth/login", json={"email": logged_in_dealer["email"], "password": logged_in_dealer["password"]})
    assert resp.status_code == 200 and resp.json()["dealer_id"] == logged_in_dealer["dealer_id"]
