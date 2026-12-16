"""
Demo dealerships and users for validating roles in UAT (never prod).

    python -m scripts.seed_demo --env uat --email-base you@gmail.com

Creates, if they don't exist yet:

    Demo Motors A   owner, manager and staff users
    Demo Motors B   an owner (to check one dealership can't see another's data)

Each demo dealership with no lender network yet gets every lender some dealership here
already works with (bank_dealer), so a soft pull can match lenders straight away. The
lender list itself lives in atoloan-backend, which a script can't ask on a person's
behalf: with no dealership networks to copy, add lenders on the Bank Network page.

Emails are plus-addresses on --email-base (you+owner-a@gmail.com, you+manager-a@…), so
every message (passkey setup codes, password-reset links) lands in one inbox. Each new
user gets a random password, printed once; it isn't kept anywhere else. Running it again
creates nothing that exists and changes no password: delete a demo user to get a new one.

Staff (admin site) accounts live in atoloans-auth:
    python scripts/create_staff.py --email you+staff@gmail.com --name "Demo Staff"
"""
import argparse
import asyncio
import os
import secrets
import sys

from sqlalchemy import func, insert, select

from app.db import get_engine
from app.models.bank_dealer_table import bank_dealer_table
from app.models.dealer_user_table import dealer_user_table, dealership_table, next_dealer_id, next_user_id
from app.services.auth_service import hash_password

DEMO = [
    ("Demo Motors A", [("owner-a", "Avery Owner", "owner"), ("manager-a", "Morgan Manager", "manager"),
                       ("staff-a", "Sam Staff", "staff")]),
    ("Demo Motors B", [("owner-b", "Blake Owner", "owner")]),
]
ALLOWED_ENVS = ("local", "dev", "uat")


def plus_address(base: str, tag: str) -> str:
    local, _, domain = base.strip().lower().partition("@")
    local = local.split("+", 1)[0]
    if not local or "." not in domain:
        raise ValueError(f"not an email address: {base!r}")
    return f"{local}+{tag}@{domain}"


def refuse_prod(env: str) -> None:
    """--env must be a non-prod environment, and must agree with APP_ENV when that is set."""
    app_env = os.environ.get("APP_ENV", "").strip().lower()
    if env not in ALLOWED_ENVS or app_env == "prod" or (app_env and app_env != env):
        raise SystemExit(f"refusing to seed demo data: --env {env!r}, APP_ENV {app_env or 'unset'!r} "
                         f"(allowed: {', '.join(ALLOWED_ENVS)})")


async def fill_lender_network(conn, dealer_id: str) -> int | None:
    """A dealership with no lenders yet gets every lender in any network here; None when it
    already has some (left as it is), else how many it got (0: no networks to copy)."""
    has = await conn.scalar(select(func.count()).select_from(bank_dealer_table)
                            .where(bank_dealer_table.c.dealer_id == dealer_id))
    if has:
        return None
    lenders = (await conn.execute(
        select(bank_dealer_table.c.bank_id, func.max(bank_dealer_table.c.bank_name).label("bank_name"))
        .group_by(bank_dealer_table.c.bank_id).order_by(bank_dealer_table.c.bank_id))).all()
    if lenders:
        await conn.execute(insert(bank_dealer_table), [
            {"dealer_id": dealer_id, "bank_id": lender.bank_id, "bank_name": lender.bank_name} for lender in lenders])
    return len(lenders)


async def seed(email_base: str) -> list[dict]:
    """The users created now (with their one-time passwords) and those already there (without)."""
    rows = []
    async with get_engine().begin() as conn:
        for dealership_name, users in DEMO:
            dealer_id = await conn.scalar(
                select(dealership_table.c.dealer_id).where(dealership_table.c.dealership_name == dealership_name))
            if dealer_id is None:
                dealer_id = await next_dealer_id(conn)
                await conn.execute(insert(dealership_table).values(dealer_id=dealer_id, dealership_name=dealership_name))
            lenders = await fill_lender_network(conn, dealer_id)
            for tag, name, role in users:
                email = plus_address(email_base, tag)
                existing = await conn.scalar(
                    select(dealer_user_table.c.user_id).where(func.lower(dealer_user_table.c.email) == email))
                if existing:
                    rows.append({"dealership": dealership_name, "dealer_id": dealer_id, "user_id": existing,
                                 "role": role, "email": email, "password": None, "lenders": lenders})
                    continue
                user_id = await next_user_id(conn)
                password = secrets.token_urlsafe(12)  # 16 characters; dealer-hub requires 12+
                await conn.execute(insert(dealer_user_table).values(
                    user_id=user_id, dealer_id=dealer_id, email=email, password_hash=hash_password(password),
                    name=name, role=role))
                rows.append({"dealership": dealership_name, "dealer_id": dealer_id, "user_id": user_id,
                             "role": role, "email": email, "password": password, "lenders": lenders})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", required=True, help=f"one of {', '.join(ALLOWED_ENVS)}; never prod")
    parser.add_argument("--email-base", required=True, help="an inbox that accepts plus-addresses, e.g. you@gmail.com")
    args = parser.parse_args()
    refuse_prod(args.env.strip().lower())
    try:
        plus_address(args.email_base, "check")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    rows = asyncio.run(seed(args.email_base))
    for r in rows:
        password = r["password"] or "(exists; password unchanged)"
        print(f"{r['dealership']:<14} {r['dealer_id']:<11} {r['role']:<8} {r['email']:<40} {password}")
    networks = {r["dealership"]: r["lenders"] for r in rows}
    for dealership, lenders in networks.items():
        if lenders is None:
            print(f"{dealership}: lender network already set, left as it is")
        elif lenders:
            print(f"{dealership}: {lenders} lenders added to its network (every lender a dealership here works with)")
        else:
            print(f"{dealership}: no lender networks here to copy; add lenders on its Bank Network page,"
                  " or soft pulls will match no lender", file=sys.stderr)
    if any(r["password"] for r in rows):
        print("\nPasswords are shown once. Each user sets up a passkey at first sign-in (or chooses Later);"
              " the setup code goes to the plus-address above.", file=sys.stderr)


if __name__ == "__main__":
    main()
