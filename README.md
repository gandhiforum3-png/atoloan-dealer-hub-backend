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

Dealership users sign in at atoloans-auth (Hydra) through the gateway, oauth2-proxy on
`dealer-api.<domain>`. On every request the gateway sends the user's access token
(`X-Auth-Request-Access-Token`): `sub` is the user (`USR-######`), `dealer_id` their
dealership (`DLR-######`). dealer-hub checks it against `AUTH_ISSUER` and reads the user and
their dealership each time, so the database's role and active flags count, not the token's.
This service has no sign-in or sign-out routes of its own:
- `GET /auth/me`: `{user_id, dealer_id, email, name, dealership_name, role, is_admin,
  must_change_password}`;
- `POST /auth/change-password`: also ends all of the user's sign-ins;
- `/internal/auth/*`: atoloans-auth checks a user's password (`POST /internal/auth/dealer-login`)
  and that a user is still active (`GET /internal/auth/users/{user_id}`), with its service
  token (scope `dealers:authenticate`). Both answer the `/auth/me` body. For password reset by
  emailed code at atoloans-auth (auth plan step 5b): `POST /internal/auth/users/lookup {email}`
  (`{user_id, email, name}` for an active user of an active dealership, else 404) and
  `POST /internal/auth/users/{user_id}/password {new_password}` (204; 422 with a plain-English
  `detail` when it breaks the password rules: 12+ characters, at most 72 bytes; 404 if
  inactive). Setting it ends no sessions here: atoloans-auth does that.

## Dealerships, users and roles

A dealership (`dealerships`, `DLR-######`) owns all the dealership's data: QR code, bank
network, billing, applications. It has several users (`dealer_users`, `USR-######`), each with
a role. Each role can do everything the roles below it can:

| Role | Can |
|---|---|
| owner | everything, including billing and the dealership's users |
| manager | the bank network, rate sheets and the QR code |
| staff | credit pulls, applications and credit reports, ZIP lookup, their own account |

Owners manage their users at `/dealership/users` (list; add with a one-time password the
user must change; change role; deactivate; reset password). A dealership always keeps an
active owner (409). A role change, deactivation or reset ends that user's sign-ins.
Users of other dealerships are 404.

Second factor (auth plan step 5b): every user signs in with their password and then a passkey,
both at atoloans-auth, which keeps the passkeys. The users list shows each user's `passkeys`
(count) and `passkey_deadline` (when a user without one must have set it up), or nulls when
atoloans-auth can't say; the list still loads. `POST /dealership/users/{user_id}/reset-passkeys`
(owner) deletes a user's passkeys and ends their sessions; they set one up again at their next
sign-in. Not for yourself (409: another owner must do it). Admins:
`POST /admin/dealers/{dealer_id}/reset-passkeys` (the oldest owner, like the password reset), and
`owner_passkeys` / `owner_passkey_deadline` in the dealers list. Resets are audit-logged; 503 if
atoloans-auth didn't do it.

On first start after step 5a, each old `dealer_users` row (one per dealership) becomes a
dealership and its owner, in one transaction under an advisory lock; tokens issued
before that name no user, so those browsers sign in again.

Locally, either:
- run the stack from atoloans-auth's README (Hydra, atoloans-auth and the dealer
  oauth2-proxy on :4181), and send its access token as `Authorization: Bearer <token>`;
- or point the dealer UI's `VITE_API_URL` at a deployed `dealer-api`.

Create a dealership and its owner with `python -m scripts.create_dealer_user`.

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

Admins are Atoloan staff: dealership users with `is_admin = true` (until step 5c gives
staff their own sign-in). In the portal they get an **Atoloan Admin** section:

- **Lender Approvals** (`/admin/lenders`): rate sheets dealers submit for new lenders
  are `pending` and never offered to customers until an admin approves them. Admins can
  approve, reject (pending only — removes the lender), or unpublish an approved lender.
- **Dealers** (`/admin/dealers`): onboard dealerships with their owner (a one-time password
  is generated; the owner must change it at first sign-in), edit, deactivate/reactivate
  (deactivating signs every user of the dealership out), reset the owner's password, and
  grant or remove admin access. Each row shows the owner (the oldest, if several) and the
  number of users. Admins can't deactivate or demote themselves.
- **All Applications** (`/admin/applications`): every application across dealers and the
  customer site, filterable by dealership.

Every admin action is written to the `admin_audit_log` table (actor, action, target).

## Service tokens (auth plan step 4)

Services call each other with 5-minute tokens from Hydra (client credentials), not shared
secrets (`app/core/service_tokens.py`). dealer-hub is the Hydra client `dealer-hub`
(`AUTH_CLIENT_ID`, `AUTH_CLIENT_SECRET`) and asks for one audience and only the scopes each
call needs:

| Call | Audience | Scope | Dealer's token |
|---|---|---|---|
| credit unions: list, rate sheet view, bank network | `atoloans-api` | `creditunions:read` | yes |
| credit unions: approve, delete | `atoloans-api` | `creditunions:write` | yes |
| rate sheet upload and confirm (`/ratesheetuploader`, `/update`) | `atoloans-api` | `ratesheets:upload` | yes |
| loan applications and summaries | `atoloans-api` | `loanapplications:read` | yes |
| customer admin (`/customers…`) | `atoloans-api` | `customers:admin` | yes |
| ZIP lookup (`/validate-zipcode`, public) | none | none | no |
| soft pull (`/findback`) | `atoloans-bank-finder` | `softpull:run` | yes |
| credit report link | `atoloans-bank-finder` | `creditreports:read` | yes |
| end a dealer's sessions | `atoloans-auth` | `sessions:revoke` | no |
| passkey status for the users lists | `atoloans-auth` | `passkeys:read` | no |
| reset a user's passkeys | `atoloans-auth` | `passkeys:reset` | no |

Calls made for a dealer also send the dealer's own access token in `X-Dealer-Access-Token`,
so the target takes `dealer_id` and roles from a signed token. It is kept for the request only
and never logged.

Coming in: `/internal` takes only a service token (no `typ`, `sub` = client id) for
audience `atoloans-dealer-api`: bank-finder with `banknetwork:read`, atoloans-auth with
`dealers:authenticate` on `/internal/auth`. A dealer's token is refused there (403), and a
service token never signs a dealer in. Each call is logged as `service call from <client>`.

A password change, a reset, or a deactivation also ends every gateway sign-in of that dealer
(their Hydra sessions), through atoloans-auth (`AUTH_SERVICE_URL`, scope `sessions:revoke`). It runs
only after the change is committed. If atoloans-auth can't be reached, the change still
stands and the failure is logged as an error: a deactivated dealer is refused anyway (the row
is re-read every request), but a changed password leaves other browsers signed in until
their sessions expire (up to 12 hours). The dealer's own browser is signed out too.

Create the first admin from the CLI; after that, admins can promote others in the portal:

```bash
python -m scripts.create_dealer_user --email you@atoloans.com --password '<12+ chars>' \
    --name "Your Name" --dealership "Atoloan HQ" --admin
```
