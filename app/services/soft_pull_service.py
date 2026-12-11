"""
Client for atoloans-bank-finder's /findback — runs a 700Credit soft-pull
pre-qualification and (best-effort) finds the best matching bank offer.
"""
import logging

import httpx

from app.core.config import get_settings
from app.core.service_tokens import BANK_FINDER, ServiceAuthError, service_headers

logger = logging.getLogger(__name__)

settings = get_settings()


class SoftPullUnavailableError(Exception):
    pass


async def run_soft_pull(payload: dict) -> tuple[int, dict]:
    url = f"{settings.bank_finder_base_url.rstrip('/')}/findback"
    try:
        headers = await service_headers(BANK_FINDER, ("softpull:run",), for_dealer=True)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(url, json=payload, headers=headers)
    except (httpx.HTTPError, ServiceAuthError) as exc:
        logger.exception("bank finder soft pull request failed")
        raise SoftPullUnavailableError(str(exc)) from exc

    try:
        body = response.json()
    except ValueError:
        body = {}

    return response.status_code, body


async def get_credit_report_link(application_id: int, dealer_id: str) -> tuple[int, dict]:
    """A fresh signed link to the 700Credit report iFrame for one of this dealer's
    applications. bank-finder 404s anything the dealer didn't run."""
    url = f"{settings.bank_finder_base_url.rstrip('/')}/applications/{application_id}/credit-report"
    try:
        headers = await service_headers(BANK_FINDER, ("creditreports:read",), for_dealer=True)
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, params={"dealer_id": dealer_id}, headers=headers)
    except (httpx.HTTPError, ServiceAuthError) as exc:
        logger.exception("bank finder credit report request failed")
        raise SoftPullUnavailableError(str(exc)) from exc

    try:
        body = response.json()
    except ValueError:
        body = {}

    return response.status_code, body
