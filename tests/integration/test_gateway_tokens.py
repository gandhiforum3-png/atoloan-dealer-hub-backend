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
from tests.tokens import dealer_token, gateway_headers, verifier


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
    headers = {"Authorization": f"Bearer {dealer_token(logged_in_dealer['dealer_id'])}"}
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
    lambda d: dealer_token(d, typ="customer"),
    lambda d: dealer_token(d, aud="atoloans-api"),                       # a customer-API token
    lambda d: dealer_token(d, key=ec.generate_private_key(ec.SECP256R1())),
    lambda d: dealer_token(d, claim_dealer_id="DLR-999999"),             # sub and dealer_id disagree
    lambda d: dealer_token("DLR-999999"),                                # no such dealer
    lambda d: "junk",
])
async def test_bad_tokens_are_401(client, logged_in_dealer, state, make):
    headers = gateway_headers(make(logged_in_dealer["dealer_id"]))
    assert (await client.get("/auth/me", headers=headers)).status_code == 401


async def test_deactivated_dealer_is_401(client, logged_in_dealer, state):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == logged_in_dealer["dealer_id"]).values(is_active=False))
    assert (await client.get("/auth/me")).status_code == 401


async def test_temporary_password_still_only_unlocks_changing_it(client, logged_in_dealer, state):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == logged_in_dealer["dealer_id"]).values(must_change_password=True))
    assert (await client.get("/auth/me")).status_code == 200
    assert (await client.get("/applications")).status_code == 403


async def test_jwks_down_is_503(client, logged_in_dealer, state):
    state["down"] = True
    assert (await client.get("/auth/me")).status_code == 503
