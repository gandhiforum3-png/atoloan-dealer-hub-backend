"""
Per-caller service tokens (auth plan step 1): dealer-hub sends a different token
to each service it calls, requires bank-finder's own token on /internal, and the
old shared SERVICE_TOKEN keeps working, with a warning, until it's switched off.
"""
import asyncio
import logging

import httpx
import pytest
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import require_service_token
from app.services import backend_client, soft_pull_service

settings = get_settings()
_REAL_CLIENT = httpx.AsyncClient  # both clients share one httpx module: patch it from the real one each time


def _sent_token(monkeypatch, module, call):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["token"] = request.headers.get("X-Service-Token")
        return httpx.Response(200, json={})

    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    asyncio.run(call())
    return seen["token"]


def test_each_target_gets_its_own_token(monkeypatch):
    monkeypatch.setattr(settings, "token_to_backend", "dealer-hub-to-backend")
    monkeypatch.setattr(settings, "token_to_bank_finder", "dealer-hub-to-bank-finder")
    assert _sent_token(monkeypatch, backend_client, lambda: backend_client.backend_request("GET", "/customers")) == "dealer-hub-to-backend"
    assert _sent_token(monkeypatch, soft_pull_service, lambda: soft_pull_service.run_soft_pull({})) == "dealer-hub-to-bank-finder"


def test_targets_fall_back_to_the_shared_token(monkeypatch):
    assert _sent_token(monkeypatch, backend_client, lambda: backend_client.backend_request("GET", "/customers")) == "test-service-token"
    assert _sent_token(monkeypatch, soft_pull_service, lambda: soft_pull_service.run_soft_pull({})) == "test-service-token"


# --- receiving: the same dependency /internal uses ---

_app = FastAPI()


@_app.get("/internal/ping")
def _ping(caller: str = Depends(require_service_token)) -> dict:
    return {"caller": caller}


@pytest.fixture
def own_token(monkeypatch):
    monkeypatch.setattr(settings, "token_from_bank_finder", "bank-finder-to-dealer-hub")


def _ping_with(token):
    return TestClient(_app).get("/internal/ping", headers={"X-Service-Token": token})


def test_bank_finder_token_is_accepted_and_logged(own_token, caplog):
    with caplog.at_level(logging.INFO, logger="app.core.security"):
        resp = _ping_with("bank-finder-to-dealer-hub")
    assert resp.json() == {"caller": "bank-finder"}
    assert "service call from bank-finder: GET /internal/ping" in caplog.text
    assert "bank-finder-to-dealer-hub" not in caplog.text


def test_shared_token_still_works_with_a_warning(own_token, caplog):
    with caplog.at_level(logging.INFO, logger="app.core.security"):
        assert _ping_with("test-service-token").status_code == 200
    assert any(r.levelno == logging.WARNING and "shared SERVICE_TOKEN" in r.getMessage() for r in caplog.records)


def test_shared_token_refused_after_switch_over(own_token, monkeypatch):
    monkeypatch.setattr(settings, "accept_shared_service_token", False)
    assert _ping_with("test-service-token").status_code == 401
    assert _ping_with("bank-finder-to-dealer-hub").status_code == 200


@pytest.mark.parametrize("token", [b"", b"wrong", "ünïcode".encode()])
def test_unknown_tokens_are_refused(own_token, token):
    assert _ping_with(token).status_code == 401


def test_unset_tokens_never_match_an_empty_header(monkeypatch):
    monkeypatch.setattr(settings, "service_token", "")
    assert _ping_with(b"").status_code == 401
