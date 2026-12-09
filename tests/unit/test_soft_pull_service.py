"""The soft pull goes to atoloans-bank-finder's /findback with the service token."""
import asyncio

import httpx

from app.services import soft_pull_service


def test_soft_pull_posts_to_bank_finder_with_service_token(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["token"] = request.headers.get("X-Service-Token")
        return httpx.Response(200, json={"best_bank": None})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        soft_pull_service.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(soft_pull_service.settings, "bank_finder_base_url", "http://bank-finder.test/")
    monkeypatch.setattr(soft_pull_service.settings, "service_token", "tok")

    status, body = asyncio.run(soft_pull_service.run_soft_pull({"first_name": "A"}))

    assert (status, body) == (200, {"best_bank": None})
    assert seen == {"url": "http://bank-finder.test/findback", "token": "tok"}
