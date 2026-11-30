"""
POST /validate-zipcode — proxies atoloan-backend's ZIP lookup for signed-in dealers.
"""
import pytest

from app.services.backend_client import BackendUnavailableError


@pytest.mark.asyncio
async def test_lookup_without_login_returns_401(client):
    response = await client.post("/validate-zipcode", json={"zipcode": "85016"})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_lookup_returns_city_and_state(client, logged_in_dealer, monkeypatch):
    captured = {}

    async def fake_backend_request(method, path, **kwargs):
        captured.update(method=method, path=path, json=kwargs.get("json"))
        return {"zipcode": "85016", "valid": True, "city": "Phoenix", "state": "AZ"}

    monkeypatch.setattr("app.api.routers.zipcode.backend_request", fake_backend_request)

    response = await client.post("/validate-zipcode", json={"zipcode": " 85016 "})

    assert response.status_code == 200
    assert response.json() == {"zipcode": "85016", "valid": True, "city": "Phoenix", "state": "AZ"}
    assert captured == {"method": "POST", "path": "/validate-zipcode", "json": {"zipcode": "85016"}}


@pytest.mark.asyncio
async def test_unknown_zip_is_not_valid(client, logged_in_dealer, monkeypatch):
    async def fake_backend_request(method, path, **kwargs):
        return {"zipcode": "00000", "valid": False, "city": None, "state": None}

    monkeypatch.setattr("app.api.routers.zipcode.backend_request", fake_backend_request)

    response = await client.post("/validate-zipcode", json={"zipcode": "00000"})
    assert response.status_code == 200
    assert response.json()["valid"] is False


@pytest.mark.asyncio
async def test_malformed_zip_never_reaches_backend(client, logged_in_dealer, monkeypatch):
    async def unexpected(*args, **kwargs):
        raise AssertionError("backend should not be called")

    monkeypatch.setattr("app.api.routers.zipcode.backend_request", unexpected)

    response = await client.post("/validate-zipcode", json={"zipcode": "123"})
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_backend_down_returns_502(client, logged_in_dealer, monkeypatch):
    async def failing(*args, **kwargs):
        raise BackendUnavailableError("connection refused")

    monkeypatch.setattr("app.api.routers.zipcode.backend_request", failing)

    response = await client.post("/validate-zipcode", json={"zipcode": "85016"})
    assert response.status_code == 502
