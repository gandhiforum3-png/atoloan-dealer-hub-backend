"""
Dealer routes with the gateway's access token (auth plan step 3), against the
real database; tokens signed with a local ES256 key.
"""
import json
import time
import uuid

import httpx
import jwt
import pytest
from atoloans_auth_client import TokenVerifier
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import update

import app.core.dependencies as deps
from app.core.config import get_settings
from app.db import get_engine
from app.models.dealer_user_table import dealer_user_table

ISSUER = "https://auth.atoloans.test"
KEY = ec.generate_private_key(ec.SECP256R1())


def _transport(state):
    def handler(request):
        if state.get("down"):
            return httpx.Response(503)
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
        return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "alg": "ES256", "use": "sig"}]})
    return httpx.MockTransport(handler)


def _token(dealer_id, typ="dealer", aud="atoloans-dealer-api", key=KEY, claim_dealer_id=None):
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": [aud], "sub": dealer_id, "client_id": "dealer-web", "iat": now, "exp": now + 300,
                       "jti": uuid.uuid4().hex, "typ": typ, "dealer_id": claim_dealer_id or dealer_id, "roles": ["dealer"]},
                      key, algorithm="ES256", headers={"kid": "k1"})


@pytest.fixture
def state(monkeypatch):
    s = {}
    monkeypatch.setattr(get_settings(), "auth_mode", "both")
    verifier = TokenVerifier(issuer=ISSUER, audience="atoloans-dealer-api", transport=_transport(s))
    monkeypatch.setattr(deps, "token_verifier", lambda: verifier)
    return s


def _gw(token):
    return {"X-Auth-Request-Access-Token": token}


async def test_gateway_token_signs_the_dealer_in(client, logged_in_dealer, state):
    client.cookies.clear()
    resp = await client.get("/auth/me", headers=_gw(_token(logged_in_dealer["dealer_id"])))
    assert resp.status_code == 200 and resp.json()["dealer_id"] == logged_in_dealer["dealer_id"]


@pytest.mark.parametrize("make", [
    lambda d: _token(d, typ="customer"),
    lambda d: _token(d, aud="atoloans-api"),                       # a customer-API token
    lambda d: _token(d, key=ec.generate_private_key(ec.SECP256R1())),
    lambda d: _token(d, claim_dealer_id="DLR-999999"),             # sub and dealer_id disagree
    lambda d: _token("DLR-999999"),                                # no such dealer
    lambda d: "junk",
])
async def test_bad_tokens_are_401(client, logged_in_dealer, state, make):
    client.cookies.clear()
    assert (await client.get("/auth/me", headers=_gw(make(logged_in_dealer["dealer_id"])))).status_code == 401


async def test_deactivated_dealer_is_401(client, logged_in_dealer, state):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == logged_in_dealer["dealer_id"]).values(is_active=False))
    client.cookies.clear()
    assert (await client.get("/auth/me", headers=_gw(_token(logged_in_dealer["dealer_id"])))).status_code == 401


async def test_temporary_password_still_only_unlocks_changing_it(client, logged_in_dealer, state):
    async with get_engine().begin() as conn:
        await conn.execute(update(dealer_user_table).where(dealer_user_table.c.dealer_id == logged_in_dealer["dealer_id"]).values(must_change_password=True))
    client.cookies.clear()
    headers = _gw(_token(logged_in_dealer["dealer_id"]))
    assert (await client.get("/auth/me", headers=headers)).status_code == 200
    assert (await client.get("/applications", headers=headers)).status_code == 403


async def test_jwks_down_is_503(client, logged_in_dealer, state):
    state["down"] = True
    client.cookies.clear()
    assert (await client.get("/auth/me", headers=_gw(_token(logged_in_dealer["dealer_id"])))).status_code == 503


async def test_both_mode_keeps_the_cookie_and_a_bad_token_isnt_rescued(client, logged_in_dealer, state):
    assert (await client.get("/auth/me")).status_code == 200  # the fixture's cookie
    assert (await client.get("/auth/me", headers=_gw(_token(logged_in_dealer["dealer_id"], typ="customer")))).status_code == 401


async def test_token_mode_ignores_the_cookie(client, logged_in_dealer, state, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    assert (await client.get("/auth/me")).status_code == 401


async def test_cookie_mode_ignores_tokens(client, logged_in_dealer, state, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_mode", "cookie")
    client.cookies.clear()
    assert (await client.get("/auth/me", headers=_gw(_token(logged_in_dealer["dealer_id"])))).status_code == 401
