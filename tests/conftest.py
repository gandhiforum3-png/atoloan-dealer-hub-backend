import os
import uuid

# Must be set before app.* is imported
os.environ["AUTH_ISSUER"] = "https://auth.atoloans.test"
# No real Hydra or atoloans-auth, whatever a local .env holds
for _name in ("AUTH_SERVICE_URL", "AUTH_CLIENT_SECRET", "AUTH_TOKEN_URL", "AUTH_JWKS_URL"):
    os.environ[_name] = ""

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import insert

import asyncio

import app.db as db
from app.db import get_engine
from app.main import app
from app.models.dealer_user_table import dealer_user_table, next_dealer_id
from app.services.auth_service import hash_password
import app.core.dependencies as deps
import app.core.service_tokens as service_tokens
from tests.tokens import FakeTokenSource, dealer_token, gateway_headers, verifier


async def _migrate_test_db() -> None:
    # Same schema step the app runs at startup (lifespan doesn't run under
    # ASGITransport). Dispose so no pooled connection outlives this event loop.
    await db.create_tables()
    await db.get_engine().dispose()
    db._engine = None


asyncio.run(_migrate_test_db())


@pytest.fixture(autouse=True)
def _gateway_keys(monkeypatch):
    """Dealers' and services' tokens are checked against the tests' own signing key."""
    test_verifier = verifier()
    monkeypatch.setattr(deps, "token_verifier", lambda: test_verifier)
    monkeypatch.setattr(service_tokens, "token_verifier", lambda: test_verifier)


@pytest.fixture(autouse=True)
def token_source(monkeypatch):
    """Outbound service tokens without Hydra: records what each call asked for."""
    source = FakeTokenSource()
    monkeypatch.setattr(service_tokens, "token_source", lambda: source)
    return source


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def logged_in_dealer(client):
    email = f"{uuid.uuid4()}@example.com"
    password = "correct-horse-battery-staple"
    engine = get_engine()
    async with engine.begin() as conn:
        dealer_id = await next_dealer_id(conn)
        await conn.execute(
            insert(dealer_user_table).values(
                dealer_id=dealer_id,
                email=email,
                password_hash=hash_password(password),
                name="Test Dealer",
                dealership_name="Test Auto Group",
            )
        )

    # Signed in through the gateway: every request carries the dealer's access token
    client.headers.update(gateway_headers(dealer_token(dealer_id)))

    yield {"dealer_id": dealer_id, "email": email, "password": password}

    async with engine.begin() as conn:
        await conn.execute(
            dealer_user_table.delete().where(dealer_user_table.c.dealer_id == dealer_id)
        )
