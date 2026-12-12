"""
One-off CLI to create a dealership and its owner (a dealer_users row, role owner).

Usage:
    python -m scripts.create_dealer_user \
        --email manager@westsideauto.com \
        --password "correct horse battery staple" \
        --name "Andrew Miller" \
        --dealership "Westside Auto Group"

Further dealers are onboarded by Atoloan staff from the admin site (/admin/dealers).
Staff accounts aren't created here: they live in atoloans-auth (scripts/create_staff.py).
"""
import argparse
import asyncio

from sqlalchemy import insert

from app.db import get_engine
from app.models.dealer_user_table import dealer_user_table, dealership_table, next_dealer_id, next_user_id
from app.services.auth_service import hash_password


async def create_dealer_user(email: str, password: str, name: str, dealership: str) -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        dealer_id = await next_dealer_id(conn)
        user_id = await next_user_id(conn)
        await conn.execute(insert(dealership_table).values(dealer_id=dealer_id, dealership_name=dealership))
        await conn.execute(
            insert(dealer_user_table).values(
                user_id=user_id,
                dealer_id=dealer_id,
                email=email.lower(),
                password_hash=hash_password(password),
                name=name,
                role="owner",
            )
        )
    print(f"Created dealership {dealer_id}, owner {user_id} ({email})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--dealership", required=True)
    args = parser.parse_args()

    asyncio.run(create_dealer_user(args.email, args.password, args.name, args.dealership))


if __name__ == "__main__":
    main()
