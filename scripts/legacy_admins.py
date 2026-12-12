"""
Lists the dealer users who had is_admin (Atoloan staff before auth plan step 5c), as CSV
for atoloans-auth's scripts/create_staff.py --csv, which creates their staff accounts and
emails each an invite to register a passkey.

    python -m scripts.legacy_admins > admins.csv

Read-only. Nothing in dealer-hub uses is_admin any more; a later migration drops the
column once the staff import has run.
"""
import asyncio
import csv
import sys

from sqlalchemy import select

from app.db import get_engine
from app.models.dealer_user_table import dealer_user_table as users


async def legacy_admins() -> list[tuple[str, str]]:
    async with get_engine().connect() as conn:
        rows = await conn.execute(
            select(users.c.email, users.c.name).where(users.c.is_admin.is_(True)).order_by(users.c.created_at))
        return [(row.email, row.name) for row in rows]


def main() -> None:
    writer = csv.writer(sys.stdout)
    writer.writerow(["email", "name"])
    writer.writerows(asyncio.run(legacy_admins()))


if __name__ == "__main__":
    main()
