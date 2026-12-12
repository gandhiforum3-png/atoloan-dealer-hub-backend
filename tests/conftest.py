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
from app.models.dealer_user_table import dealer_user_table, dealership_table, next_dealer_id, next_user_id
from app.services.auth_service import hash_password
import app.core.dependencies as deps
import app.core.service_tokens as service_tokens
from tests.tokens import FakeTokenSource, gateway_headers, staff_token, staff_verifier, user_token, verifier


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
def _staff_keys(monkeypatch):
    """Staff tokens (admin audience) are checked against the same test key."""
    test_verifier = staff_verifier()
    monkeypatch.setattr(deps, "staff_verifier", lambda: test_verifier)
    monkeypatch.setattr(service_tokens, "staff_verifier", lambda: test_verifier)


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


PASSWORD = "correct-horse-battery-staple"
_PASSWORD_HASH = hash_password(PASSWORD)


async def add_user(dealer_id: str, role: str = "staff", **values) -> dict:
    """Another user of an existing dealership."""
    email = values.pop("email", f"{uuid.uuid4()}@example.com")
    async with get_engine().begin() as conn:
        user_id = await next_user_id(conn)
        await conn.execute(insert(dealer_user_table).values(
            user_id=user_id, dealer_id=dealer_id, email=email, password_hash=_PASSWORD_HASH,
            name=values.pop("name", f"Test {role.title()}"), role=role, **values))
    return {"user_id": user_id, "dealer_id": dealer_id, "email": email, "password": PASSWORD, "role": role}


async def add_dealership(role: str = "owner", **values) -> dict:
    """A new dealership and its first user (the owner, unless role says otherwise)."""
    async with get_engine().begin() as conn:
        dealer_id = await next_dealer_id(conn)
        await conn.execute(insert(dealership_table).values(dealer_id=dealer_id, dealership_name="Test Auto Group"))
    return await add_user(dealer_id, role, name="Test Dealer", **values)


async def remove_dealership(dealer_id: str) -> None:
    async with get_engine().begin() as conn:
        await conn.execute(dealer_user_table.delete().where(dealer_user_table.c.dealer_id == dealer_id))
        await conn.execute(dealership_table.delete().where(dealership_table.c.dealer_id == dealer_id))


def sign_in(client, user: dict) -> None:
    """Signed in through the gateway: every request carries the user's access token."""
    client.headers.update(gateway_headers(user_token(user)))


@pytest.fixture
async def logged_in_dealer(client):
    """A dealership's owner, signed in."""
    user = await add_dealership()
    sign_in(client, user)
    yield user
    await remove_dealership(user["dealer_id"])


STAFF_ID = "STF-000001"


def sign_in_staff(client, staff_id: str = STAFF_ID) -> None:
    """An Atoloan staff member signed in through the admin site's gateway (step 5c)."""
    client.headers.update(gateway_headers(staff_token(staff_id)))


@pytest.fixture
async def staff_client(client):
    """The client, signed in as a staff member (no dealership)."""
    sign_in_staff(client)
    return client
