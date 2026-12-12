"""
Dealerships and their users (auth plan step 5a).

  dealerships   one row per dealership: dealer_id "DLR-######", the id every other table,
                service and token uses for the dealership's data.
  dealer_users  the people who sign in: user_id "USR-######", several per dealership,
                each with a role (owner ⊃ manager ⊃ staff). Atoloan staff are not dealer
                users: since step 5c they have their own accounts in atoloans-auth.

migrate() turns the old one-row-per-dealer dealer_users into these, once (see below).
"""
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Table,
    false,
    func,
    select,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.base import metadata

# Backs the DLR-###### dealer_id short codes assigned at onboarding.
dealer_id_seq = Sequence("dealer_id_seq", start=1, metadata=metadata)
# Backs the USR-###### user ids (one per person who signs in).
user_id_seq = Sequence("user_id_seq", start=1, metadata=metadata)

ROLES = ("owner", "manager", "staff")
# Each role can do everything the roles after it can
ROLE_RANK = {"staff": 0, "manager": 1, "owner": 2}

dealership_table = Table(
    "dealerships",
    metadata,
    Column("dealer_id", String(20), primary_key=True),
    Column("dealership_name", String(200), nullable=False),
    Column("is_active", Boolean, nullable=False, server_default=true()),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

dealer_user_table = Table(
    "dealer_users",
    metadata,
    Column("user_id", String(20), primary_key=True),
    Column("dealer_id", String(20), ForeignKey("dealerships.dealer_id"), nullable=False, index=True),
    # Stored lowercase; unique case-insensitively (dealer_users_email_lower)
    Column("email", String(320), nullable=False),
    Column("password_hash", String(255), nullable=False),
    Column("name", String(200), nullable=False),
    Column("role", String(10), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("last_login_at", DateTime(timezone=True), nullable=True),
    # Unused since step 5c (staff sign in with their own accounts). Kept until the staff
    # import has run (scripts/legacy_admins.py lists who had it); a later migration drops it.
    Column("is_admin", Boolean, nullable=False, server_default=false()),
    Column("is_active", Boolean, nullable=False, server_default=true()),
    # Set when the account is created or its password reset by someone else: the
    # user can do nothing but change it before using the portal.
    Column("must_change_password", Boolean, nullable=False, server_default=false()),
    CheckConstraint("role IN ('owner', 'manager', 'staff')", name="dealer_users_role_check"),
    Index("dealer_users_email_lower", func.lower(text("email")), unique=True),
)

# Append-only record of admin and owner actions (accounts, lender approvals).
admin_audit_table = Table(
    "admin_audit_log",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    # Who acted: a dealership user (their dealership and, since step 5a, the user) or, since
    # step 5c, an Atoloan staff member (actor_staff_id, no dealership)
    Column("actor_dealer_id", String(20), nullable=True),
    Column("actor_user_id", String(20), nullable=True),
    Column("actor_staff_id", String(20), nullable=True),
    Column("action", String(50), nullable=False),
    Column("target_type", String(20), nullable=False),  # "dealer" | "user" | "lender" | "customer"
    Column("target_id", String(320), nullable=False),  # customer targets are emails
    Column("details", JSONB),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# create_all() doesn't add columns to existing tables — these do, idempotently.
DEALER_USER_COLUMN_MIGRATIONS = [
    # Step 5c: staff act on /admin; they have no dealership. Guarded like the others.
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                       WHERE table_schema = current_schema() AND table_name = 'admin_audit_log' AND column_name = 'actor_staff_id') THEN
            ALTER TABLE admin_audit_log ADD COLUMN actor_staff_id VARCHAR(20);
        END IF;
        IF EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = current_schema() AND table_name = 'admin_audit_log'
                     AND column_name = 'actor_dealer_id' AND is_nullable = 'NO') THEN
            ALTER TABLE admin_audit_log ALTER COLUMN actor_dealer_id DROP NOT NULL;
        END IF;
    END $$
    """,
    # Guarded: even ADD COLUMN IF NOT EXISTS takes an ACCESS EXCLUSIVE lock on every boot
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                       WHERE table_schema = current_schema() AND table_name = 'admin_audit_log' AND column_name = 'actor_user_id') THEN
            ALTER TABLE admin_audit_log ADD COLUMN actor_user_id VARCHAR(20);
        END IF;
    END $$
    """,
    # Widen target_id once. Guarded: ALTER COLUMN TYPE takes an ACCESS EXCLUSIVE
    # lock even when nothing changes, so running it on every boot would block reads.
    """
    DO $$
    BEGIN
        IF (SELECT character_maximum_length FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'admin_audit_log' AND column_name = 'target_id') < 320 THEN
            ALTER TABLE admin_audit_log ALTER COLUMN target_id TYPE VARCHAR(320);
        END IF;
    END $$
    """,
]

# Step 5a: one dealer_users row per dealership (dealer_id primary key) becomes a
# dealership plus its first user, the owner. Runs only while dealer_users has no
# user_id column, inside create_tables()' transaction and advisory lock, so it is
# all-or-nothing and a second instance waits instead of racing. Nothing is dropped:
# the old dealership_name column stays (nullable, unused) on dealer_users.
SPLIT_DEALERSHIPS_MIGRATION = """
DO $$
DECLARE
    fk record;
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = current_schema() AND table_name = 'dealer_users' AND column_name = 'user_id') THEN
        RETURN;
    END IF;

    -- Columns the old table may predate
    ALTER TABLE dealer_users ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT false;
    ALTER TABLE dealer_users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;
    ALTER TABLE dealer_users ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT false;

    INSERT INTO dealerships (dealer_id, dealership_name, is_active, created_at)
    SELECT dealer_id, dealership_name, is_active, created_at FROM dealer_users
    ON CONFLICT (dealer_id) DO NOTHING;
    -- A deactivated row meant a deactivated dealership: that now lives on dealerships,
    -- so its login stays active (reactivating the dealership lets its owner back in)
    UPDATE dealer_users SET is_active = true WHERE is_active = false;

    -- Every foreign key to dealer_users(dealer_id) now points at dealerships
    FOR fk IN
        SELECT con.conname, con.conrelid::regclass AS tbl, pg_get_constraintdef(con.oid) AS def
        FROM pg_constraint con
        WHERE con.contype = 'f' AND con.confrelid = 'dealer_users'::regclass
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', fk.tbl, fk.conname);
        EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I %s', fk.tbl, fk.conname,
                       replace(fk.def, 'REFERENCES dealer_users(', 'REFERENCES dealerships('));
    END LOOP;

    -- Each existing row becomes its dealership's owner, numbered in sign-up order
    ALTER TABLE dealer_users ADD COLUMN user_id VARCHAR(20);
    ALTER TABLE dealer_users ADD COLUMN role VARCHAR(10);
    UPDATE dealer_users d
    SET user_id = 'USR-' || lpad(nextval('user_id_seq')::text, 6, '0'), role = 'owner'
    FROM (SELECT dealer_id FROM dealer_users ORDER BY created_at, dealer_id) o
    WHERE d.dealer_id = o.dealer_id;
    ALTER TABLE dealer_users ALTER COLUMN user_id SET NOT NULL;
    ALTER TABLE dealer_users ALTER COLUMN role SET NOT NULL;
    ALTER TABLE dealer_users ADD CONSTRAINT dealer_users_role_check CHECK (role IN ('owner', 'manager', 'staff'));

    -- user_id is the key now; dealer_id is the dealership, shared by its users
    ALTER TABLE dealer_users DROP CONSTRAINT dealer_users_pkey;
    ALTER TABLE dealer_users ADD PRIMARY KEY (user_id);
    ALTER TABLE dealer_users ADD CONSTRAINT dealer_users_dealer_id_fkey
        FOREIGN KEY (dealer_id) REFERENCES dealerships (dealer_id);
    CREATE INDEX IF NOT EXISTS ix_dealer_users_dealer_id ON dealer_users (dealer_id);
    CREATE UNIQUE INDEX IF NOT EXISTS dealer_users_email_lower ON dealer_users (lower(email));
    ALTER TABLE dealer_users ALTER COLUMN dealership_name DROP NOT NULL;
END $$
"""

# create_tables() holds this for its whole transaction: one migrating instance at a time
MIGRATION_LOCK_KEY = "dealer-hub:schema"


async def next_dealer_id(conn: AsyncConnection) -> str:
    """Mint the next DLR-###### short code for a newly onboarded dealership."""
    seq_value = await conn.scalar(select(dealer_id_seq.next_value()))
    return f"DLR-{seq_value:06d}"


async def next_user_id(conn: AsyncConnection) -> str:
    """Mint the next USR-###### id for a new dealership user."""
    seq_value = await conn.scalar(select(user_id_seq.next_value()))
    return f"USR-{seq_value:06d}"
