"""
dealer-hub -> atoloans-auth: ending a dealer's Hydra sessions. Never raises; a
failure is an error in the log, not a failed password change.
"""
import asyncio
import logging

import httpx
import pytest

from app.core.config import get_settings
from app.services import auth_client

settings = get_settings()
_REAL_CLIENT = httpx.AsyncClient


def _fake_auth(monkeypatch, answer):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.headers.get("X-Service-Token")))
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer)

    monkeypatch.setattr(auth_client.httpx, "AsyncClient",
                        lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    return seen


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "auth_service_url", "http://atoloans-auth.auth.svc/")
    monkeypatch.setattr(settings, "token_to_auth", "dealer-hub-to-auth")


def test_asks_atoloans_auth_with_its_own_token(monkeypatch, configured):
    seen = _fake_auth(monkeypatch, 204)
    assert asyncio.run(auth_client.end_dealer_sessions("DLR-000007")) is True
    assert seen == [("POST", "http://atoloans-auth.auth.svc/internal/dealers/DLR-000007/revoke-sessions",
                     "dealer-hub-to-auth")]


def test_skipped_without_auth_service_url(monkeypatch):
    monkeypatch.setattr(settings, "auth_service_url", "")
    seen = _fake_auth(monkeypatch, 204)
    assert asyncio.run(auth_client.end_dealer_sessions("DLR-000007")) is False
    assert seen == []


def test_never_falls_back_to_the_shared_token(monkeypatch, caplog):
    monkeypatch.setattr(settings, "auth_service_url", "http://auth")
    monkeypatch.setattr(settings, "token_to_auth", "")
    seen = _fake_auth(monkeypatch, 204)
    assert asyncio.run(auth_client.end_dealer_sessions("DLR-000007")) is False
    assert seen == []
    assert "TOKEN_TO_AUTH unset" in caplog.text


@pytest.mark.parametrize("answer", [401, 503, httpx.ConnectError("down")])
def test_failure_is_logged_not_raised(monkeypatch, configured, caplog, answer):
    caplog.set_level(logging.ERROR)
    _fake_auth(monkeypatch, answer)
    assert asyncio.run(auth_client.end_dealer_sessions("DLR-000007")) is False
    assert "could not end the Hydra sessions of dealer DLR-000007" in caplog.text
    assert "dealer-hub-to-auth" not in caplog.text


def test_dealer_id_is_one_path_segment(monkeypatch, configured):
    seen = _fake_auth(monkeypatch, 204)
    asyncio.run(auth_client.end_dealer_sessions("../x?y"))
    assert seen[0][1] == "http://atoloans-auth.auth.svc/internal/dealers/..%2Fx%3Fy/revoke-sessions"
