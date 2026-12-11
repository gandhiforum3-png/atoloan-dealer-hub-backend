"""
Calls to atoloans-auth with dealer-hub's service token (audience atoloans-auth, scope
sessions:revoke). No dealer token: the dealer whose sessions end is in the path.

end_dealer_sessions: after a password change or reset, or a deactivation, every Hydra
session of the dealer ends. Their refresh tokens stop working and every browser must
sign in again with the password; an access token already issued lasts until it
expires (5 minutes).
"""
import logging
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.core.service_tokens import AUTH, ServiceAuthError, service_headers

logger = logging.getLogger(__name__)


async def end_dealer_sessions(dealer_id: str) -> bool:
    """True when atoloans-auth confirmed. Never raises: the change that asked for this
    is already saved, and dealer-hub re-reads the dealer on every request (a deactivated
    dealer is refused at once). A failure is logged as an error for someone to act on."""
    settings = get_settings()
    if not settings.auth_service_url:
        # Local development without atoloans-auth: no Hydra sessions to end
        logger.debug("AUTH_SERVICE_URL unset: not ending Hydra sessions of dealer %s", dealer_id)
        return False
    url = f"{settings.auth_service_url.rstrip('/')}/internal/dealers/{quote(dealer_id, safe='')}/revoke-sessions"
    try:
        headers = await service_headers(AUTH, ("sessions:revoke",), for_dealer=False)
    except ServiceAuthError:
        logger.error("no service token: could not end the Hydra sessions of dealer %s", dealer_id)
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, headers=headers)
    except httpx.HTTPError as exc:
        logger.error("could not end the Hydra sessions of dealer %s: %s (they stay signed in "
                     "until their sessions expire, up to 12 hours)", dealer_id, type(exc).__name__)
        return False
    if response.status_code != 204:
        logger.error("could not end the Hydra sessions of dealer %s: atoloans-auth returned %s%s", dealer_id,
                     response.status_code, " (dealer-hub's service token was refused)" if response.status_code == 401 else "")
        return False
    logger.info("ended the Hydra sessions of dealer %s", dealer_id)
    return True
