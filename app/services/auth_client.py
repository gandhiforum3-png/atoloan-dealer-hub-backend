"""
Calls to atoloans-auth with dealer-hub's service token (audience atoloans-auth, scope
sessions:revoke). No dealer token: the user whose sessions end is in the path.

end_user_sessions: after a password change or reset, a role change or a deactivation
(of the user or their dealership), every Hydra session of that user ends. Their refresh
tokens stop working and every browser must sign in again with the password; an access
token already issued lasts until it expires (5 minutes).
"""
import logging
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.core.service_tokens import AUTH, ServiceAuthError, service_headers

logger = logging.getLogger(__name__)


async def end_user_sessions(user_id: str) -> bool:
    """True when atoloans-auth confirmed. Never raises: the change that asked for this
    is already saved, and dealer-hub re-reads the user on every request (a deactivated
    user is refused at once). A failure is logged as an error for someone to act on."""
    settings = get_settings()
    if not settings.auth_service_url:
        # Local development without atoloans-auth: no Hydra sessions to end
        logger.debug("AUTH_SERVICE_URL unset: not ending Hydra sessions of user %s", user_id)
        return False
    url = f"{settings.auth_service_url.rstrip('/')}/internal/users/{quote(user_id, safe='')}/revoke-sessions"
    try:
        headers = await service_headers(AUTH, ("sessions:revoke",), for_person=False)
    except ServiceAuthError:
        logger.error("no service token: could not end the Hydra sessions of user %s", user_id)
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, headers=headers)
    except httpx.HTTPError as exc:
        logger.error("could not end the Hydra sessions of user %s: %s (they stay signed in "
                     "until their sessions expire, up to 12 hours)", user_id, type(exc).__name__)
        return False
    if response.status_code != 204:
        logger.error("could not end the Hydra sessions of user %s: atoloans-auth returned %s%s", user_id,
                     response.status_code, " (dealer-hub's service token was refused)" if response.status_code == 401 else "")
        return False
    logger.info("ended the Hydra sessions of user %s", user_id)
    return True


# ── Passkeys (auth plan step 5b): they live in atoloans-auth, keyed by user_id ──────────

STATUS_BATCH = 200  # atoloans-auth answers at most this many users per call


class PasskeysUnavailable(Exception):
    """atoloans-auth couldn't be asked (unset, no service token, unreachable or refused)."""


async def _call(method: str, path: str, scope: str, **kwargs) -> httpx.Response:
    settings = get_settings()
    if not settings.auth_service_url:
        raise PasskeysUnavailable("AUTH_SERVICE_URL unset")
    try:
        headers = await service_headers(AUTH, (scope,), for_person=False)
    except ServiceAuthError as exc:
        raise PasskeysUnavailable("no service token") from exc
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await client.request(method, f"{settings.auth_service_url.rstrip('/')}{path}", headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        raise PasskeysUnavailable(type(exc).__name__) from exc


async def passkey_status(user_ids: list[str]) -> dict[str, dict] | None:
    """{user_id: {"passkeys": int, "enroll_deadline": iso | None}}, or None if atoloans-auth
    can't say right now (the caller shows "unknown" rather than failing)."""
    status: dict[str, dict] = {}
    try:
        for start in range(0, len(user_ids), STATUS_BATCH):
            response = await _call("POST", "/internal/passkeys/status", "passkeys:read",
                                   json={"user_ids": user_ids[start:start + STATUS_BATCH]})
            if response.status_code != 200:
                raise PasskeysUnavailable(f"HTTP {response.status_code}")
            body = response.json()
            if not isinstance(body, dict):
                raise PasskeysUnavailable("malformed answer")
            status.update(body)
    except (PasskeysUnavailable, ValueError) as exc:
        logger.error("passkey status unavailable: %s", exc)
        return None
    return status


async def reset_passkeys(user_id: str) -> None:
    """Delete every passkey of this user (atoloans-auth also ends their sessions); they set
    one up again at their next sign-in. PasskeysUnavailable if it didn't happen."""
    response = await _call("DELETE", f"/internal/users/{quote(user_id, safe='')}/passkeys", "passkeys:reset")
    if response.status_code != 204:
        logger.error("passkey reset of user %s failed: atoloans-auth returned %s", user_id, response.status_code)
        raise PasskeysUnavailable(f"HTTP {response.status_code}")
    logger.info("reset the passkeys of user %s", user_id)


# ── Atoloan staff (auth plan step 5c): their accounts live in atoloans-auth ──────────────


class StaffServiceError(Exception):
    """atoloans-auth refused the change: status and detail to pass on (404, 409, 422)."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    return detail if isinstance(detail, str) else "not allowed"


async def _staff_call(method: str, path: str, scope: str, ok: int, **kwargs) -> httpx.Response:
    """The response when atoloans-auth answers `ok`; StaffServiceError for a refusal it
    explains (404, 409, 422); PasskeysUnavailable (it's unreachable) otherwise."""
    response = await _call(method, path, scope, **kwargs)
    if response.status_code == ok:
        return response
    if response.status_code in (404, 409, 422):
        raise StaffServiceError(response.status_code, _detail(response))
    logger.error("staff %s %s: atoloans-auth returned %s", method, path, response.status_code)
    raise PasskeysUnavailable(f"HTTP {response.status_code}")


async def list_staff() -> list[dict]:
    response = await _staff_call("GET", "/internal/staff", "staff:read", 200)
    body = response.json()
    if not isinstance(body, list):
        raise PasskeysUnavailable("malformed answer")
    return body


async def create_staff(email: str, name: str, actor: str) -> dict:
    """A new staff member; atoloans-auth emails them a one-time invite to register a passkey."""
    response = await _staff_call("POST", "/internal/staff", "staff:manage", 201,
                                 json={"email": email, "name": name, "actor": actor})
    return response.json()


async def update_staff(staff_id: str, active: bool, actor: str) -> dict:
    response = await _staff_call("PATCH", f"/internal/staff/{quote(staff_id, safe='')}", "staff:manage", 200,
                                 json={"active": active, "actor": actor})
    return response.json()


async def reset_staff(staff_id: str, actor: str) -> None:
    """Deletes their passkeys, ends their sessions and emails a new invite."""
    await _staff_call("POST", f"/internal/staff/{quote(staff_id, safe='')}/reset", "staff:manage", 204,
                      json={"actor": actor})
