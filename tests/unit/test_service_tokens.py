"""
Service tokens (auth plan step 4). Outbound: each call asks Hydra for its target's
audience and only the scopes it needs, and calls made for a dealer forward the dealer's
own token. Inbound: /internal takes only a service token from the right client and scope.
"""
import asyncio
import logging

import httpx
import pytest
from atoloans_auth_client import ServiceTokenError
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import service_tokens
from app.core.service_tokens import require_service
from app.services import (applications_service, backend_client, bank_network_service, rate_sheet_service,
                          soft_pull_service)
from tests.tokens import FakeTokenSource, bearer, dealer_token, service_token

_REAL_CLIENT = httpx.AsyncClient  # the clients share one httpx module: patch from the real one each time
DEALER = "dealer-access-token-value"


def _sent(monkeypatch, module, call, dealer=DEALER):
    """Run `call` as if inside a dealer's request; the headers it sent."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={"files": [{}], "credit_unions": []})

    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))

    async def run():
        if dealer:
            service_tokens.remember_dealer_token(dealer)
        await call()

    asyncio.run(run())
    return seen


CALLS = [
    (backend_client, lambda: backend_client.backend_request("GET", "/customers", scopes=("customers:admin",)),
     "atoloans-api", ("customers:admin",)),
    (backend_client, lambda: applications_service.list_applications("DLR-000001"), "atoloans-api", ("loanapplications:read",)),
    (backend_client, lambda: applications_service.all_applications_summary(None), "atoloans-api", ("loanapplications:read",)),
    (bank_network_service, bank_network_service.list_banks, "atoloans-api", ("creditunions:read",)),
    (rate_sheet_service, lambda: rate_sheet_service.parse_rate_sheet("a.pdf", b"%PDF", None), "atoloans-api", ("ratesheets:upload",)),
    (rate_sheet_service, lambda: rate_sheet_service.save_rate_sheet({}), "atoloans-api", ("ratesheets:upload",)),
    (soft_pull_service, lambda: soft_pull_service.run_soft_pull({}), "atoloans-bank-finder", ("softpull:run",)),
    (soft_pull_service, lambda: soft_pull_service.get_credit_report_link(7, "DLR-000001"), "atoloans-bank-finder",
     ("creditreports:read",)),
]


@pytest.mark.parametrize("module,call,audience,scopes", CALLS)
def test_dealer_calls_send_a_scoped_service_token_and_the_dealers_token(monkeypatch, token_source, module, call, audience, scopes):
    headers = _sent(monkeypatch, module, call)
    assert token_source.asked == [(audience, scopes)]
    assert headers["authorization"] == f"Bearer svc-token-for-{audience}"
    assert headers["x-dealer-access-token"] == DEALER
    assert "x-service-token" not in headers


STAFF = "staff-access-token-value"


def _sent_as_staff(monkeypatch, module, call):
    """Run `call` as if inside a staff member's request on the admin site (step 5c)."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={"applications": [], "total": 0, "credit_unions": []})

    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))

    async def run():
        service_tokens.remember_staff_token(STAFF)
        await call()

    asyncio.run(run())
    return seen


@pytest.mark.parametrize("call,scopes", [
    (lambda: backend_client.backend_request("GET", "/customers", scopes=("customers:admin",)), ("customers:admin",)),
    (lambda: applications_service.all_applications_summary(None), ("loanapplications:read",)),
    (lambda: backend_client.backend_request("POST", "/credit-unions/1/approval", scopes=("creditunions:write",)),
     ("creditunions:write",)),
])
def test_staff_calls_forward_the_staff_members_token(monkeypatch, token_source, call, scopes):
    headers = _sent_as_staff(monkeypatch, backend_client, call)
    assert token_source.asked == [("atoloans-api", scopes)]
    assert headers["x-staff-access-token"] == STAFF
    assert "x-dealer-access-token" not in headers


def test_a_public_backend_route_gets_no_token(monkeypatch, token_source):
    headers = _sent(monkeypatch, backend_client, lambda: backend_client.backend_request("POST", "/validate-zipcode", scopes=()))
    assert token_source.asked == [] and "authorization" not in headers and "x-dealer-access-token" not in headers


def test_a_dealer_call_outside_a_dealers_request_is_not_made(monkeypatch, token_source):
    with pytest.raises(backend_client.BackendUnavailableError):
        _sent(monkeypatch, backend_client, lambda: backend_client.backend_request("GET", "/x", scopes=("customers:admin",)), dealer=None)
    with pytest.raises(soft_pull_service.SoftPullUnavailableError):
        _sent(monkeypatch, soft_pull_service, lambda: soft_pull_service.run_soft_pull({}), dealer=None)


@pytest.mark.parametrize("error", [ServiceTokenError("token refused: invalid_client"), ValueError("no secret")])
def test_no_service_token_means_the_target_is_unavailable(monkeypatch, error):
    monkeypatch.setattr(service_tokens, "token_source", lambda: FakeTokenSource(error=error))
    with pytest.raises(backend_client.BackendUnavailableError):
        _sent(monkeypatch, backend_client, lambda: backend_client.backend_request("GET", "/x", scopes=("customers:admin",)))
    with pytest.raises(rate_sheet_service.RateSheetServiceUnavailableError):
        _sent(monkeypatch, rate_sheet_service, lambda: rate_sheet_service.save_rate_sheet({}))
    with pytest.raises(soft_pull_service.SoftPullUnavailableError):
        _sent(monkeypatch, soft_pull_service, lambda: soft_pull_service.run_soft_pull({}))


# --- inbound: the dependency /internal uses ---

_app = FastAPI()


@_app.get("/internal/ping")
async def _ping(caller: str = Depends(require_service("banknetwork:read", "bank-finder"))) -> dict:
    return {"caller": caller}


def _ping_with(headers):
    return TestClient(_app).get("/internal/ping", headers=headers)


def test_the_right_service_is_accepted_and_logged(caplog):
    token = service_token("bank-finder", ["banknetwork:read"])
    with caplog.at_level(logging.INFO, logger="app.core.service_tokens"):
        resp = _ping_with(bearer(token))
    assert resp.json() == {"caller": "bank-finder"}
    assert "service call from bank-finder: GET /internal/ping" in caplog.text
    assert token not in caplog.text


@pytest.mark.parametrize("token", [
    service_token("atoloans-auth", ["banknetwork:read"]),   # another service
    service_token("bank-finder", ["softpull:run"]),          # another scope
    dealer_token("DLR-000001"),                              # a dealer's own token
])
def test_wrong_caller_is_forbidden(token):
    assert _ping_with(bearer(token)).status_code == 403


@pytest.mark.parametrize("headers", [{}, {"X-Service-Token": "an-old-shared-token"}, bearer("garbage"),
                                     bearer(service_token("bank-finder", ["banknetwork:read"], aud="atoloans-api"))])
def test_no_valid_token_is_unauthorized(headers):
    assert _ping_with(headers).status_code == 401
