"""
dealer-hub -> atoloans-auth for passkeys (auth plan step 5b): status for the users list
(fail-soft: None, never an error) and resetting a user's passkeys (raises if not done).
"""
import asyncio
import json

import httpx
import pytest

from app.core.config import get_settings
from app.services import auth_client

settings = get_settings()
_REAL_CLIENT = httpx.AsyncClient


def _fake_auth(monkeypatch, respond):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, request.headers.get("Authorization"),
                     request.headers.get("X-Dealer-Access-Token"), body))
        return respond(request, body)

    monkeypatch.setattr(auth_client.httpx, "AsyncClient",
                        lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    return seen


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "auth_service_url", "http://atoloans-auth.auth.svc/")


def test_status_asks_with_passkeys_read(monkeypatch, configured, token_source):
    answer = {"USR-000001": {"passkeys": 1, "enroll_deadline": None},
              "USR-000002": {"passkeys": 0, "enroll_deadline": "2026-12-25T00:00:00Z"}}
    seen = _fake_auth(monkeypatch, lambda req, body: httpx.Response(200, json=answer))
    assert asyncio.run(auth_client.passkey_status(["USR-000001", "USR-000002"])) == answer
    assert seen == [("POST", "/internal/passkeys/status", "Bearer svc-token-for-atoloans-auth", None,
                     {"user_ids": ["USR-000001", "USR-000002"]})]
    assert token_source.asked == [("atoloans-auth", ("passkeys:read",))]


def test_status_asks_in_batches_of_200(monkeypatch, configured):
    ids = [f"USR-{i:06d}" for i in range(450)]
    seen = _fake_auth(monkeypatch, lambda req, body: httpx.Response(
        200, json={u: {"passkeys": 1, "enroll_deadline": None} for u in body["user_ids"]}))
    status = asyncio.run(auth_client.passkey_status(ids))
    assert [len(s[4]["user_ids"]) for s in seen] == [200, 200, 50]
    assert set(status) == set(ids)


@pytest.mark.parametrize("respond", [
    lambda req, body: httpx.Response(503),
    lambda req, body: httpx.Response(200, json=["not", "a", "map"]),
    lambda req, body: httpx.Response(200, content=b"not json"),
])
def test_status_unavailable_is_none(monkeypatch, configured, respond, caplog):
    _fake_auth(monkeypatch, respond)
    assert asyncio.run(auth_client.passkey_status(["USR-000001"])) is None
    assert "passkey status unavailable" in caplog.text


def test_status_unreachable_is_none(monkeypatch, configured):
    def boom(req, body):
        raise httpx.ConnectError("down")
    _fake_auth(monkeypatch, boom)
    assert asyncio.run(auth_client.passkey_status(["USR-000001"])) is None


def test_status_without_auth_service_url_is_none(monkeypatch):
    monkeypatch.setattr(settings, "auth_service_url", "")
    seen = _fake_auth(monkeypatch, lambda req, body: httpx.Response(200, json={}))
    assert asyncio.run(auth_client.passkey_status(["USR-000001"])) is None
    assert seen == []


def test_reset_asks_with_passkeys_reset(monkeypatch, configured, token_source):
    seen = _fake_auth(monkeypatch, lambda req, body: httpx.Response(204))
    asyncio.run(auth_client.reset_passkeys("USR-000007"))
    assert seen == [("DELETE", "/internal/users/USR-000007/passkeys", "Bearer svc-token-for-atoloans-auth", None, None)]
    assert token_source.asked == [("atoloans-auth", ("passkeys:reset",))]


@pytest.mark.parametrize("status", [401, 404, 500])
def test_reset_not_done_raises(monkeypatch, configured, status):
    _fake_auth(monkeypatch, lambda req, body: httpx.Response(status))
    with pytest.raises(auth_client.PasskeysUnavailable):
        asyncio.run(auth_client.reset_passkeys("USR-000007"))


def test_reset_without_a_service_token_raises(monkeypatch, configured):
    from app.core import service_tokens
    from tests.tokens import FakeTokenSource

    monkeypatch.setattr(service_tokens, "token_source", lambda: FakeTokenSource(error=ValueError("no secret")))
    seen = _fake_auth(monkeypatch, lambda req, body: httpx.Response(204))
    with pytest.raises(auth_client.PasskeysUnavailable):
        asyncio.run(auth_client.reset_passkeys("USR-000007"))
    assert seen == []
