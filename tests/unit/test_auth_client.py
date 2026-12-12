"""
dealer-hub -> atoloans-auth: ending a user's Hydra sessions. Never raises; a
failure is an error in the log, not a failed password change.
"""
import asyncio
import logging

import httpx
import pytest

from app.core.config import get_settings
from app.core import service_tokens
from app.services import auth_client
from tests.tokens import FakeTokenSource

settings = get_settings()
_REAL_CLIENT = httpx.AsyncClient


def _fake_auth(monkeypatch, answer):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.headers.get("Authorization"),
                     request.headers.get("X-Dealer-Access-Token")))
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer)

    monkeypatch.setattr(auth_client.httpx, "AsyncClient",
                        lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    return seen


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "auth_service_url", "http://atoloans-auth.auth.svc/")


def test_asks_atoloans_auth_with_its_service_token(monkeypatch, configured, token_source):
    seen = _fake_auth(monkeypatch, 204)

    async def run():
        service_tokens.remember_dealer_token("an-admin-dealers-token")  # never forwarded here
        return await auth_client.end_user_sessions("USR-000007")

    assert asyncio.run(run()) is True
    assert seen == [("POST", "http://atoloans-auth.auth.svc/internal/users/USR-000007/revoke-sessions",
                     "Bearer svc-token-for-atoloans-auth", None)]
    assert token_source.asked == [("atoloans-auth", ("sessions:revoke",))]


def test_skipped_without_auth_service_url(monkeypatch):
    monkeypatch.setattr(settings, "auth_service_url", "")
    seen = _fake_auth(monkeypatch, 204)
    assert asyncio.run(auth_client.end_user_sessions("USR-000007")) is False
    assert seen == []


def test_without_a_service_token_nothing_is_sent(monkeypatch, caplog):
    monkeypatch.setattr(settings, "auth_service_url", "http://auth")
    monkeypatch.setattr(service_tokens, "token_source", lambda: FakeTokenSource(error=ValueError("no secret")))
    seen = _fake_auth(monkeypatch, 204)
    assert asyncio.run(auth_client.end_user_sessions("USR-000007")) is False
    assert seen == []
    assert "no service token" in caplog.text


@pytest.mark.parametrize("answer", [401, 503, httpx.ConnectError("down")])
def test_failure_is_logged_not_raised(monkeypatch, configured, caplog, answer):
    caplog.set_level(logging.ERROR)
    _fake_auth(monkeypatch, answer)
    assert asyncio.run(auth_client.end_user_sessions("USR-000007")) is False
    assert "could not end the Hydra sessions of user USR-000007" in caplog.text
    assert "dealer-hub-to-auth" not in caplog.text


def test_user_id_is_one_path_segment(monkeypatch, configured):
    seen = _fake_auth(monkeypatch, 204)
    asyncio.run(auth_client.end_user_sessions("../x?y"))
    assert seen[0][1] == "http://atoloans-auth.auth.svc/internal/users/..%2Fx%3Fy/revoke-sessions"



# ── Staff (auth plan step 5c) ──────────────────────────────────────────────────────


def _staff_answer(monkeypatch, status, body=None):
    from app.core.config import get_settings
    from app.services import auth_client as ac

    monkeypatch.setattr(get_settings(), "auth_service_url", "http://auth.test")
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("authorization"), request.content))
        return httpx.Response(status, json=body if body is not None else {})

    real = httpx.AsyncClient
    monkeypatch.setattr(ac.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


def test_staff_calls_use_their_scopes(monkeypatch, token_source):
    import asyncio
    import json

    from app.services import auth_client as ac

    seen = _staff_answer(monkeypatch, 201, {"staff_id": "STF-000002"})
    assert asyncio.run(ac.create_staff("k@a.test", "Kim", actor="STF-000001")) == {"staff_id": "STF-000002"}
    method, path, auth, body = seen[0]
    assert (method, path) == ("POST", "/internal/staff")
    assert json.loads(body) == {"email": "k@a.test", "name": "Kim", "actor": "STF-000001"}
    assert token_source.asked[-1] == ("atoloans-auth", ("staff:manage",))


@pytest.mark.parametrize("status,error", [(409, "StaffServiceError"), (404, "StaffServiceError"), (500, "PasskeysUnavailable"),
                                          (401, "PasskeysUnavailable")])
def test_staff_refusals_and_failures(monkeypatch, token_source, status, error):
    import asyncio

    from app.services import auth_client as ac

    _staff_answer(monkeypatch, status, {"detail": "nope"})
    with pytest.raises(getattr(ac, error)):
        asyncio.run(ac.update_staff("STF-000002", False, actor="STF-000001"))
