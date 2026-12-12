"""The soft pull goes to atoloans-bank-finder's /findback with a service token and the dealer's own token."""
import asyncio

import httpx

from app.core import service_tokens
from app.services import soft_pull_service


def test_soft_pull_posts_to_bank_finder(monkeypatch, token_source):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        seen["dealer"] = request.headers.get("X-Dealer-Access-Token")
        return httpx.Response(200, json={"best_bank": None})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        soft_pull_service.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(soft_pull_service.settings, "bank_finder_base_url", "http://bank-finder.test/")

    async def run():
        service_tokens.remember_dealer_token("the-dealers-token")
        return await soft_pull_service.run_soft_pull({"first_name": "A"})

    status, body = asyncio.run(run())

    assert (status, body) == (200, {"best_bank": None})
    assert seen == {"url": "http://bank-finder.test/findback", "auth": "Bearer svc-token-for-atoloans-bank-finder",
                    "dealer": "the-dealers-token"}
    assert token_source.asked == [("atoloans-bank-finder", ("softpull:run",))]
