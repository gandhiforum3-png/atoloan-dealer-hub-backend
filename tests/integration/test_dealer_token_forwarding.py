"""
Within a real request, the signed-in dealer's own gateway token reaches the call made for
them (X-Dealer-Access-Token), beside dealer-hub's service token, and nothing else's.
"""
from types import SimpleNamespace

import httpx

from app.services import bank_network_service
from tests.tokens import dealer_token, gateway_headers

_REAL_CLIENT = httpx.AsyncClient


async def test_the_requests_own_dealer_token_is_forwarded(client, logged_in_dealer, monkeypatch, token_source):
    seen = []

    def handler(request):
        seen.append((request.headers.get("authorization"), request.headers.get("x-dealer-access-token")))
        return httpx.Response(200, json={"credit_unions": [{"id": 1, "name": "KeyPoint Credit Union"}]})

    # only this service's httpx: the test client itself is an httpx.AsyncClient too
    fake_httpx = SimpleNamespace(AsyncClient=lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw),
                                 HTTPError=httpx.HTTPError)
    monkeypatch.setattr(bank_network_service, "httpx", fake_httpx)
    own = client.headers["x-auth-request-access-token"]
    assert (await client.get("/banks")).status_code == 200

    # another dealer's request forwards that dealer's token, not the first one's
    other = dealer_token("DLR-OTHER1")
    await client.get("/banks", headers=gateway_headers(other))  # unknown dealer: refused before any call

    assert seen == [("Bearer svc-token-for-atoloans-api", own)]
    assert token_source.asked == [("atoloans-api", ("creditunions:read",))]
