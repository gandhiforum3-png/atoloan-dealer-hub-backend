"""
Dealer routes take only the gateway's access token, against the real database;
tokens signed with the tests' local ES256 key (tests/tokens.py).
"""
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import update

import app.core.dependencies as deps
from app.db import get_engine
from app.models.dealer_user_table import dealer_user_table
from tests.tokens import dealer_token, gateway_headers, user_token, verifier


@pytest.fixture
def state(monkeypatch):
    s = {}
    v = verifier(s)
    monkeypatch.setattr(deps, "token_verifier", lambda: v)
    return s


async def test_gateway_token_signs_the_dealer_in(client, logged_in_dealer, state):
    resp = await client.get("/auth/me")
    assert resp.status_code == 200 and resp.json()["dealer_id"] == logged_in_dealer["dealer_id"]


async def test_bearer_token_works_too(client, logged_in_dealer, state):
    client.headers.pop("X-Auth-Request-Access-Token")
    headers = {"Authorization": f"Bearer {user_token(logged_in_dealer)}"}
    assert (await client.get("/auth/me", headers=headers)).status_code == 200


async def test_no_token_is_401(client):
    assert (await client.get("/auth/me")).status_code == 401


async def test_old_session_cookie_is_ignored(client, logged_in_dealer, state):
    client.headers.pop("X-Auth-Request-Access-Token")
    client.cookies.set("dealerhub_session", "anything")
    assert (await client.get("/auth/me")).status_code == 401


async def test_old_login_and_logout_routes_are_gone(client):
    assert (await client.post("/auth/login", json={"email": "a@example.com", "password": "x"})).status_code == 404
    assert (await client.post("/auth/logout")).status_code == 404


@pytest.mark.parametrize("make", [
    lambda u: user_token(u, typ="customer"),
    lambda u: user_token(u, aud="atoloans-api"),                         # a customer-API token
    lambda u: user_token(u, key=ec.generate_private_key(ec.SECP256R1())),
    lambda u: dealer_token(u["user_id"], "DLR-999999"),                  # the user, another dealership
    lambda u: dealer_token("USR-999999", u["dealer_id"]),                # no such user
    lambda u: dealer_token(u["dealer_id"]),                              # a token from before 5a: sub = dealer_id
    lambda u: "junk",
])
async def test_bad_tokens_are_401(client, logged_in_dealer, state, make):
    headers = gateway_headers(make(logged_in_dealer))
    assert (await client.get("/auth/me", headers=headers)).status_code == 401


async def test_deactivated_dealer_is_401(client, logged_in_dealer, state):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.user_id == logged_in_dealer["user_id"]).values(is_active=False))
    assert (await client.get("/auth/me")).status_code == 401


async def test_temporary_password_still_only_unlocks_changing_it(client, logged_in_dealer, state):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.user_id == logged_in_dealer["user_id"]).values(must_change_password=True))
    assert (await client.get("/auth/me")).status_code == 200
    assert (await client.get("/applications")).status_code == 403


async def test_jwks_down_is_503(client, logged_in_dealer, state):
    state["down"] = True
    assert (await client.get("/auth/me")).status_code == 503
