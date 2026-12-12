import getpass
import os
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.models.base import metadata  # noqa: F401
# Import table modules here so they register with `metadata` before
# create_tables() runs.
import app.models.dealer_user_table  # noqa: F401
import app.models.qr_code_table  # noqa: F401
import app.models.bank_dealer_table  # noqa: F401
import app.models.lender_submission_table  # noqa: F401
import app.models.payment_method_table  # noqa: F401
import app.models.dealer_billing_table  # noqa: F401
import app.models.setup_intent_table  # noqa: F401
import app.models.subscription_table  # noqa: F401
import app.models.payment_table  # noqa: F401

_engine: Optional[AsyncEngine] = None


def get_database_url(
    host: str | None = None,
    port: str | None = None,
    user: str | None = None,
    password: str | None = None,
    dbname: str | None = None,
) -> URL:
    raw = os.getenv("DATABASE_URL", "").strip()
    if raw:
        return make_url(raw)  # URL.create(raw) would treat the whole URL as a driver name

    resolved_host = host or os.getenv("PGHOST", "localhost")
    resolved_port = port or os.getenv("PGPORT", "5432")
    resolved_user = user or os.getenv("PGUSER") or getpass.getuser()
    resolved_password = password if password is not None else os.getenv("PGPASSWORD")
    resolved_dbname = dbname or os.getenv("PGDATABASE", "dealerhub")

    try:
        port_value = int(resolved_port)
    except ValueError as exc:
        raise ValueError("PGPORT must be an integer") from exc

    # Return the URL object directly — never convert to str().
    # SQLAlchemy 2.0 masks the password as "***" in str(URL), so passing
    # the string to create_async_engine would send "***" as the password.
    return URL.create(
        "postgresql+asyncpg",
        username=resolved_user,
        password=resolved_password,
        host=resolved_host,
        port=port_value,
        database=resolved_dbname,
    )


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(get_database_url(), pool_pre_ping=True)
    return _engine


async def test_connection() -> None:
    engine = get_engine()
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def create_tables(engine: AsyncEngine | None = None) -> None:
    """The schema, at startup: one transaction, so a failed migration leaves nothing half
    done, under an advisory lock, so two instances starting together take turns."""
    tables = app.models.dealer_user_table
    engine = engine or get_engine()
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": tables.MIGRATION_LOCK_KEY})
        await conn.run_sync(metadata.create_all)
        await conn.execute(text(tables.SPLIT_DEALERSHIPS_MIGRATION))
        for stmt in tables.DEALER_USER_COLUMN_MIGRATIONS:
            await conn.execute(text(stmt))
