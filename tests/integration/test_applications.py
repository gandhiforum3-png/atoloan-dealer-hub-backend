import pytest

from app.services.applications_service import ApplicationsUnavailableError


@pytest.mark.asyncio
async def test_get_applications_without_login_returns_401(client):
    response = await client.get("/applications")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_get_applications_success(client, logged_in_dealer, monkeypatch):
    async def fake_list_applications(dealer_id, limit, offset):
        assert dealer_id == logged_in_dealer["dealer_id"]
        assert (limit, offset) == (10, 20)
        return {"applications": [{"id": 1, "first_name": "Jane"}], "total": 21}

    monkeypatch.setattr("app.api.routers.applications.list_applications", fake_list_applications)

    response = await client.get("/applications?limit=10&offset=20")
    assert response.status_code == 200
    assert response.json() == {"applications": [{"id": 1, "first_name": "Jane"}], "total": 21}


@pytest.mark.asyncio
async def test_get_applications_returns_502_when_unavailable(client, logged_in_dealer, monkeypatch):
    async def failing_list_applications(dealer_id, limit, offset):
        raise ApplicationsUnavailableError("connection refused")

    monkeypatch.setattr("app.api.routers.applications.list_applications", failing_list_applications)

    response = await client.get("/applications")
    assert response.status_code == 502


# --- GET /applications/{id}/credit-report ------------------------------------

REPORT = {"url": "https://www.700creditsolution.com/XmlGatewayIframe.aspx?url=x&signature=s", "expires_at": "2026-12-09T18:54:33Z"}


@pytest.mark.asyncio
async def test_credit_report_without_login_returns_401(client):
    response = await client.get("/applications/7/credit-report")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_credit_report_uses_session_dealer_id(client, logged_in_dealer, monkeypatch):
    seen = {}

    async def fake_link(application_id, dealer_id):
        seen.update(application_id=application_id, dealer_id=dealer_id)
        return 200, REPORT

    monkeypatch.setattr("app.api.routers.applications.get_credit_report_link", fake_link)

    response = await client.get("/applications/7/credit-report?dealer_id=someone-elses-id")
    assert response.status_code == 200
    assert response.json() == REPORT
    assert response.headers["cache-control"] == "no-store"
    assert seen == {"application_id": 7, "dealer_id": logged_in_dealer["dealer_id"]}


@pytest.mark.asyncio
async def test_credit_report_not_found(client, logged_in_dealer, monkeypatch):
    async def fake_link(application_id, dealer_id):
        return 404, {"detail": "no credit report for this application"}

    monkeypatch.setattr("app.api.routers.applications.get_credit_report_link", fake_link)
    response = await client.get("/applications/7/credit-report")
    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [(503, {"detail": "x"}), (200, {}), "raise"])
async def test_credit_report_upstream_failure_is_502(client, logged_in_dealer, monkeypatch, result):
    from app.services.soft_pull_service import SoftPullUnavailableError

    async def fake_link(application_id, dealer_id):
        if result == "raise":
            raise SoftPullUnavailableError("connection refused")
        return result

    monkeypatch.setattr("app.api.routers.applications.get_credit_report_link", fake_link)
    response = await client.get("/applications/7/credit-report")
    assert response.status_code == 502
