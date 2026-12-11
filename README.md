# Atoloan Dealer Hub Backend

FastAPI backend for the Atoloan Dealer Hub. Scaffolded with the same stack as [atoloan-backend](../atoloan-backend): async SQLAlchemy + PostgreSQL, layered app structure, Docker Compose for local dev.

**Tech stack:** Python 3.12 · FastAPI · async SQLAlchemy 2.0 · asyncpg · PostgreSQL 16

## Project Structure

```
app/
├── main.py               FastAPI app, CORS, router registration, DB lifespan
├── db.py                 Async engine, connection, table creation
├── core/
│   ├── config.py          Pydantic settings (env vars / .env)
│   └── dependencies.py    Shared FastAPI dependencies (e.g. get_conn)
├── models/                SQLAlchemy table definitions (base.py holds shared metadata)
├── api/routers/           FastAPI routers (health.py is the only one so far)
├── services/              Business logic
└── integrations/          External API clients

tests/
├── conftest.py
├── unit/
└── integration/
```

## Local Development Setup

```bash
# 1. Create and activate a virtual environment
python3.12 -m venv .venv
source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Copy the env template and fill in local values
cp .env.example .env

# 4. Start Postgres (via Docker) or point PGHOST/PGPORT at an existing instance
docker compose up -d db

# 5. Run the server (8000 — atoloan-backend owns 8001)
uvicorn app.main:app --reload --port 8000
```

Visit `http://localhost:8001/hello` and `http://localhost:8001/db-check` to confirm the app and DB connection are working.

## Signing in

Dealers sign in at atoloans-auth (Hydra) through the gateway, oauth2-proxy on
`dealer-api.<domain>`. On every request the gateway sends the dealer's access token
(`X-Auth-Request-Access-Token`); dealer-hub checks it against `AUTH_ISSUER` and reads the
dealer's row each time. This service has no sign-in or sign-out routes of its own:
- `GET /auth/me`: the signed-in dealer;
- `POST /auth/change-password`: also ends all of the dealer's sign-ins;
- `/internal/auth/*`: atoloans-auth checks a dealer's password here (`TOKEN_FROM_AUTH`).

Locally, either:
- run the stack from atoloans-auth's README (Hydra, atoloans-auth and the dealer
  oauth2-proxy on :4181), and send its access token as `Authorization: Bearer <token>`;
- or point the dealer UI's `VITE_API_URL` at a deployed `dealer-api`.

Create a dealer with `python -m scripts.create_dealer_user`.

## Running Tests

```bash
pytest
```

## Running with Docker Compose

```bash
docker compose up --build
```

This starts both the Postgres database and the API container. The API reads config from `.env` (see `.env.example`), with `PGHOST`/`PGPORT` overridden to point at the `db` service.

## Adding a New Domain Module

1. Define tables in `app/models/<name>_table.py`, importing `metadata` from `app/models/base.py`.
2. Import the new table module in `app/db.py` so it registers before `create_tables()` runs.
3. Add business logic in `app/services/`.
4. Add a router in `app/api/routers/<name>.py` and register it in `app/main.py`.

## Admin accounts

Admins are dealer accounts with `is_admin = true`. In the portal they get an
**Atoloan Admin** section:

- **Lender Approvals** (`/admin/lenders`): rate sheets dealers submit for new lenders
  are `pending` and never offered to customers until an admin approves them. Admins can
  approve, reject (pending only — removes the lender), or unpublish an approved lender.
- **Dealers** (`/admin/dealers`): onboard dealerships (a one-time password is generated;
  the dealer must change it at first sign-in), edit, deactivate/reactivate, reset
  passwords, and grant or remove admin access. Admins can't deactivate or demote themselves.
- **All Applications** (`/admin/applications`): every application across dealers and the
  customer site, filterable by dealership.

Every admin action is written to the `admin_audit_log` table (actor, action, target).

A password change, a reset, or a deactivation also ends every gateway sign-in of that dealer
(their Hydra sessions), through atoloans-auth (`AUTH_SERVICE_URL`, `TOKEN_TO_AUTH`). It runs
only after the change is committed. If atoloans-auth can't be reached, the change still
stands and the failure is logged as an error: a deactivated dealer is refused anyway (the row
is re-read every request), but a changed password leaves other browsers signed in until
their sessions expire (up to 12 hours). The dealer's own browser is signed out too.

Create the first admin from the CLI; after that, admins can promote others in the portal:

```bash
python -m scripts.create_dealer_user --email you@atoloans.com --password '<12+ chars>' \
    --name "Your Name" --dealership "Atoloan HQ" --admin
```
