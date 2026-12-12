"""scripts/seed_demo.py: demo dealerships and users for UAT, never prod, safe to rerun."""
import pytest
from sqlalchemy import delete, func, select

from app.db import get_engine
from app.models.dealer_user_table import dealer_user_table, dealership_table
from app.services.auth_service import verify_password
from scripts import seed_demo

BASE = "qa.inbox@example.com"


@pytest.fixture(autouse=True)
async def _clean():
    yield
    async with get_engine().begin() as conn:
        await conn.execute(delete(dealer_user_table).where(dealer_user_table.c.email.like("qa.inbox+%@example.com")))
        await conn.execute(delete(dealership_table).where(dealership_table.c.dealership_name.like("Demo Motors %")))


async def test_creates_two_dealerships_with_roles():
    rows = await seed_demo.seed(BASE)
    assert [(r["dealership"], r["role"], r["email"]) for r in rows] == [
        ("Demo Motors A", "owner", "qa.inbox+owner-a@example.com"),
        ("Demo Motors A", "manager", "qa.inbox+manager-a@example.com"),
        ("Demo Motors A", "staff", "qa.inbox+staff-a@example.com"),
        ("Demo Motors B", "owner", "qa.inbox+owner-b@example.com"),
    ]
    assert len({r["dealer_id"] for r in rows}) == 2
    async with get_engine().connect() as conn:
        stored = {u.email: u for u in (await conn.execute(select(dealer_user_table))).all()}
    for r in rows:
        user = stored[r["email"]]
        assert user.role == r["role"] and user.dealer_id == r["dealer_id"] and user.is_active
        assert len(r["password"]) >= 12 and verify_password(r["password"], user.password_hash)


async def test_rerun_creates_nothing_and_keeps_passwords():
    first = await seed_demo.seed(BASE)
    second = await seed_demo.seed(BASE)
    assert [r["user_id"] for r in second] == [r["user_id"] for r in first]
    assert all(r["password"] is None for r in second)
    async with get_engine().connect() as conn:
        dealerships = await conn.scalar(select(func.count()).select_from(dealership_table).where(
            dealership_table.c.dealership_name.like("Demo Motors %")))
        hashes = {u.email: u.password_hash for u in (await conn.execute(select(dealer_user_table))).all()}
    assert dealerships == 2
    assert verify_password(first[0]["password"], hashes[first[0]["email"]])


@pytest.mark.parametrize("base,expected", [("you@gmail.com", "you+owner-a@gmail.com"),
                                           ("You+old@Gmail.com", "you+owner-a@gmail.com")])
def test_plus_address(base, expected):
    assert seed_demo.plus_address(base, "owner-a") == expected


@pytest.mark.parametrize("base", ["not-an-email", "@gmail.com", "you@localhost"])
def test_plus_address_refuses_non_emails(base):
    with pytest.raises(ValueError):
        seed_demo.plus_address(base, "owner-a")


@pytest.mark.parametrize("env,app_env", [("prod", ""), ("production", ""), ("uat", "prod"), ("uat", "dev")])
def test_refuses_prod_or_a_mismatch(monkeypatch, env, app_env):
    monkeypatch.setenv("APP_ENV", app_env)
    with pytest.raises(SystemExit):
        seed_demo.refuse_prod(env)


@pytest.mark.parametrize("env,app_env", [("uat", ""), ("uat", "uat"), ("local", "")])
def test_allows_non_prod(monkeypatch, env, app_env):
    monkeypatch.setenv("APP_ENV", app_env)
    seed_demo.refuse_prod(env)
