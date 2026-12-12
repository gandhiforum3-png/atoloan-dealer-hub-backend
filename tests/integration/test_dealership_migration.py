"""
Step 5a's migration: the old one-row-per-dealer dealer_users becomes a dealership plus
its owner, every foreign key moves to dealerships, nothing is lost, and running it
again changes nothing. Built in a schema of its own, with the old tables as they were.
"""
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.db import create_tables, get_database_url

OLD_SCHEMA = """
CREATE SEQUENCE dealer_id_seq START 1;
CREATE TABLE dealer_users (
    dealer_id VARCHAR(20) PRIMARY KEY,
    email VARCHAR(320) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    name VARCHAR(200) NOT NULL,
    dealership_name VARCHAR(200) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ,
    is_admin BOOLEAN NOT NULL DEFAULT false,
    is_active BOOLEAN NOT NULL DEFAULT true,
    must_change_password BOOLEAN NOT NULL DEFAULT false
);
CREATE TABLE qr_codes (
    dealer_id VARCHAR(20) PRIMARY KEY REFERENCES dealer_users (dealer_id) ON DELETE CASCADE,
    label VARCHAR(200) NOT NULL DEFAULT 'Showroom QR',
    token VARCHAR(32) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE admin_audit_log (
    id SERIAL PRIMARY KEY,
    actor_dealer_id VARCHAR(20) NOT NULL,
    action VARCHAR(50) NOT NULL,
    target_type VARCHAR(20) NOT NULL,
    target_id VARCHAR(320) NOT NULL,
    details JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO dealer_users (dealer_id, email, password_hash, name, dealership_name, created_at, is_admin, is_active)
VALUES ('DLR-000002', 'second@example.com', 'h2', 'Second', 'Second Motors', now(), false, false),
       ('DLR-000001', 'first@example.com', 'h1', 'First', 'First Auto', now() - interval '1 day', true, true);
INSERT INTO qr_codes (dealer_id, token) VALUES ('DLR-000001', 'tok1');
INSERT INTO admin_audit_log (actor_dealer_id, action, target_type, target_id) VALUES ('DLR-000001', 'create_dealer', 'dealer', 'DLR-000002');
"""


@pytest.fixture
async def old_engine():
    schema = f"old5a_{uuid.uuid4().hex[:8]}"
    admin = create_async_engine(get_database_url())
    async with admin.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(get_database_url(), connect_args={"server_settings": {"search_path": schema}})
    async with engine.begin() as conn:
        for stmt in OLD_SCHEMA.split(";"):
            if stmt.strip():
                await conn.execute(text(stmt))
    yield engine
    await engine.dispose()
    async with admin.begin() as conn:
        await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    await admin.dispose()


async def _snapshot(engine):
    async with engine.connect() as conn:
        dealerships = (await conn.execute(text(
            "SELECT dealer_id, dealership_name, is_active FROM dealerships ORDER BY dealer_id"))).all()
        users = (await conn.execute(text(
            "SELECT user_id, dealer_id, email, password_hash, name, role, is_admin, is_active FROM dealer_users ORDER BY user_id"))).all()
        fks = (await conn.execute(text("""
            SELECT con.conrelid::regclass::text, con.confrelid::regclass::text FROM pg_constraint con
            WHERE con.contype = 'f' AND con.connamespace = current_schema()::regnamespace
              AND con.confrelid IN ('dealer_users'::regclass, 'dealerships'::regclass)
            ORDER BY 1, 2"""))).all()
        pk = await conn.scalar(text("""
            SELECT string_agg(a.attname, ',') FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
            WHERE i.indrelid = 'dealer_users'::regclass AND i.indisprimary"""))
        audit = (await conn.execute(text("SELECT actor_dealer_id, actor_user_id FROM admin_audit_log"))).all()
    return dealerships, users, fks, pk, audit


async def test_old_dealer_users_become_dealerships_and_owners(old_engine):
    await create_tables(old_engine)
    dealerships, users, fks, pk, audit = await _snapshot(old_engine)

    assert [tuple(d) for d in dealerships] == [("DLR-000001", "First Auto", True), ("DLR-000002", "Second Motors", False)]
    # One owner per old row, numbered in sign-up order; passwords, names and admin flags kept.
    # A deactivated old row is a deactivated dealership; its owner stays active, so
    # reactivating the dealership lets them back in
    assert [tuple(u) for u in users] == [
        ("USR-000001", "DLR-000001", "first@example.com", "h1", "First", "owner", True, True),
        ("USR-000002", "DLR-000002", "second@example.com", "h2", "Second", "owner", False, True),
    ]
    assert pk == "user_id"
    # Every foreign key now points at dealerships: qr_codes (moved), dealer_users and the new tables
    assert all(target == "dealerships" for _, target in fks)
    assert ("qr_codes", "dealerships") in [tuple(f) for f in fks] and ("dealer_users", "dealerships") in [tuple(f) for f in fks]
    assert [tuple(a) for a in audit] == [("DLR-000001", None)]

    async with old_engine.connect() as conn:
        # The QR code still belongs to its dealership; the old column is kept, unused
        assert await conn.scalar(text("SELECT dealer_id FROM qr_codes")) == "DLR-000001"
        assert await conn.scalar(text("SELECT dealership_name FROM dealer_users WHERE user_id = 'USR-000001'")) == "First Auto"
        # New ids continue after the migrated ones
        assert await conn.scalar(text("SELECT nextval('user_id_seq')")) == 3


async def test_migrating_again_changes_nothing(old_engine):
    await create_tables(old_engine)
    first = await _snapshot(old_engine)
    await create_tables(old_engine)
    assert await _snapshot(old_engine) == first


async def test_migration_is_all_or_nothing(old_engine):
    # A row the new schema can't take (a duplicate email, case-insensitively) stops the
    # whole migration: nothing is half done
    async with old_engine.begin() as conn:
        await conn.execute(text("INSERT INTO dealer_users (dealer_id, email, password_hash, name, dealership_name) "
                                "VALUES ('DLR-000003', 'FIRST@example.com', 'h3', 'Dup', 'Dup Motors')"))
    with pytest.raises(Exception):
        await create_tables(old_engine)
    async with old_engine.connect() as conn:
        assert await conn.scalar(text("SELECT to_regclass('dealerships')")) is None
        assert await conn.scalar(text(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = 'dealer_users' AND column_name = 'user_id'")) == 0
