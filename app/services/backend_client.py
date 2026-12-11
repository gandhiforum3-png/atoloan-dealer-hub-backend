"""
Calls to atoloan-backend: dealer-hub's service token (audience atoloans-api) with only the
scopes the call needs, plus the signed-in dealer's own token (X-Dealer-Access-Token), so
atoloan-backend takes the dealer and their roles from a signed token. `scopes=()` = a
public route (no token at all).
"""
import logging

import httpx

from app.core.config import get_settings
from app.core.service_tokens import BACKEND, ServiceAuthError, service_headers

logger = logging.getLogger(__name__)

settings = get_settings()


class BackendUnavailableError(Exception):
    pass


class BackendNotFoundError(Exception):
    pass


async def backend_request(method: str, path: str, *, scopes: tuple[str, ...], timeout: float = 15.0, **kwargs) -> dict:
    url = f"{settings.atoloan_backend_base_url.rstrip('/')}{path}"
    try:
        headers = await service_headers(BACKEND, scopes, for_dealer=True) if scopes else {}
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
    except ServiceAuthError as exc:
        raise BackendUnavailableError(str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.exception("atoloan-backend %s %s failed", method, path)
        raise BackendUnavailableError(str(exc)) from exc

    if response.status_code == 404:
        raise BackendNotFoundError(path)
    if response.status_code >= 400:
        logger.error("atoloan-backend %s %s returned %s", method, path, response.status_code)
        raise BackendUnavailableError(f"status {response.status_code}")
    return response.json()
