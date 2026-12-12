"""
/admin/staff and /admin/me (auth plan step 5c): staff accounts live in atoloans-auth
(faked at the auth_client seam); the audit log is real.
"""
import pytest
from sqlalchemy import delete, select

from app.db import get_engine
from app.models.dealer_user_table import admin_audit_table
from app.services import auth_client
from tests.conftest import STAFF_ID, sign_in_staff

OTHER = "STF-000002"


@pytest.fixture
def auth(monkeypatch):
    state = {"calls": [], "error": None}

    def fake(name, result):
        async def call(*args, **kwargs):
            state["calls"].append((name, args, kwargs))
            if state["error"]:
                raise state["error"]
            return result
        return call

    staff_row = {"staff_id": OTHER, "email": "kim@atoloan.test", "name": "Kim", "active": True,
                 "created_at": "2026-12-11T00:00:00Z", "last_login_at": None, "passkeys": 0}
    monkeypatch.setattr(auth_client, "list_staff", fake("list", [staff_row]))
    monkeypatch.setattr(auth_client, "create_staff", fake("create", staff_row))
    monkeypatch.setattr(auth_client, "update_staff", fake("update", {**staff_row, "active": False}))
    monkeypatch.setattr(auth_client, "reset_staff", fake("reset", None))
    return state


@pytest.fixture
async def staff(client, auth):
    sign_in_staff(client)
    yield client
    async with get_engine().begin() as conn:
        await conn.execute(delete(admin_audit_table).where(admin_audit_table.c.actor_staff_id == STAFF_ID))


async def _audit():
    async with get_engine().connect() as conn:
        return (await conn.execute(select(admin_audit_table.c.action, admin_audit_table.c.target_id,
                                          admin_audit_table.c.actor_staff_id, admin_audit_table.c.actor_dealer_id)
                                   .where(admin_audit_table.c.target_type == "staff")
                                   .order_by(admin_audit_table.c.id))).all()


@pytest.mark.asyncio
async def test_list_create_deactivate_reset_are_passed_on_and_audited(staff, auth):
    assert (await staff.get("/admin/staff")).json()[0]["staff_id"] == OTHER
    created = await staff.post("/admin/staff", json={"email": "Kim@Atoloan.test", "name": "Kim"})
    assert created.status_code == 201 and created.json()["staff_id"] == OTHER
    assert (await staff.patch(f"/admin/staff/{OTHER}", json={"active": False})).json()["active"] is False
    assert (await staff.post(f"/admin/staff/{OTHER}/reset")).status_code == 204
    # atoloans-auth is told who acts, every time
    assert [(n, kw.get("actor")) for n, _, kw in auth["calls"]] == [
        ("list", None), ("create", STAFF_ID), ("update", STAFF_ID), ("reset", STAFF_ID)]
    assert [tuple(r) for r in await _audit()] == [
        ("create_staff", OTHER, STAFF_ID, None), ("deactivate_staff", OTHER, STAFF_ID, None), ("reset_staff", OTHER, STAFF_ID, None)]


@pytest.mark.asyncio
async def test_no_deactivating_or_resetting_yourself(staff, auth):
    assert (await staff.patch(f"/admin/staff/{STAFF_ID}", json={"active": False})).status_code == 409
    assert (await staff.post(f"/admin/staff/{STAFF_ID}/reset")).status_code == 409
    assert auth["calls"] == [] and await _audit() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 409, 422])
async def test_atoloans_auth_refusals_come_through(staff, auth, status):
    auth["error"] = auth_client.StaffServiceError(status, "the last active staff member can't be deactivated")
    resp = await staff.patch(f"/admin/staff/{OTHER}", json={"active": False})
    assert resp.status_code == status and resp.json()["detail"] == "the last active staff member can't be deactivated"
    assert await _audit() == []


@pytest.mark.asyncio
async def test_atoloans_auth_down_is_503(staff, auth):
    auth["error"] = auth_client.PasskeysUnavailable("down")
    assert (await staff.get("/admin/staff")).status_code == 503
    assert (await staff.post("/admin/staff", json={"email": "a@b.test", "name": "A"})).status_code == 503
    assert await _audit() == []


@pytest.mark.asyncio
async def test_dealers_cant_manage_staff(client, logged_in_dealer, auth):
    assert (await client.get("/admin/staff")).status_code == 401
    assert (await client.get("/admin/me")).status_code == 401
    assert auth["calls"] == []
