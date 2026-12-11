"""
Tokens for service-to-service calls (auth plan step 4).

Inbound: atoloans-bank-finder and atoloans-auth call /internal with their own service
tokens from Hydra (audience atoloans-dealer-api, the same audience as dealers' tokens).
`require_service(scope, client)` accepts only a service token (no typ, sub == client_id)
from that client with that scope, so a dealer's token never passes for one, and the
dealer routes refuse service tokens (they require typ "dealer").

Outbound: dealer-hub is the Hydra client AUTH_CLIENT_ID (dealer-hub) with
AUTH_CLIENT_SECRET. `service_headers(audience, scopes, for_dealer=...)` gets a 5-minute
token for one target and only the scopes that call needs. A call made for the signed-in
dealer also forwards the dealer's own access token in X-Dealer-Access-Token, so the
target takes dealer_id and roles from a signed token rather than from dealer-hub's word.
That token is remembered for the current request only (a contextvar set where the
dealer's token is verified) and never logged.
"""
import logging
from contextvars import ContextVar
from functools import lru_cache

from atoloans_auth_client import ServiceTokenError, ServiceTokenSource, TokenVerifier
from atoloans_auth_client.fastapi import Authenticated
from fastapi import Request

from app.core.config import get_settings

logger = logging.getLogger(__name__)

DEALER_HEADER = "X-Dealer-Access-Token"

BACKEND = "atoloans-api"
BANK_FINDER = "atoloans-bank-finder"
AUTH = "atoloans-auth"

_dealer_token: ContextVar[str | None] = ContextVar("dealer_access_token", default=None)


class ServiceAuthError(Exception):
    """No token for an outbound call: AUTH_CLIENT_SECRET unset, Hydra unreachable or
    refusing this client, or a dealer call made outside a dealer's request."""


@lru_cache
def token_verifier() -> TokenVerifier:
    """Checks dealers' tokens and the service tokens sent to /internal (one audience)."""
    settings = get_settings()
    if not settings.auth_issuer:
        raise RuntimeError("AUTH_ISSUER must be set: dealers sign in through the gateway")
    return TokenVerifier(issuer=settings.auth_issuer, audience=settings.auth_audience,
                         jwks_url=settings.auth_jwks_url or None)


@lru_cache
def token_source() -> ServiceTokenSource:
    """ValueError if AUTH_CLIENT_SECRET (or AUTH_ISSUER) isn't set."""
    settings = get_settings()
    return ServiceTokenSource(issuer=settings.auth_issuer, client_id=settings.auth_client_id,
                              client_secret=settings.auth_client_secret, token_url=settings.auth_token_url or None)


def remember_dealer_token(token: str) -> None:
    """The verified access token of the dealer this request is for."""
    _dealer_token.set(token)


async def service_headers(audience: str, scopes: tuple[str, ...], *, for_dealer: bool) -> dict[str, str]:
    """Authorization for one outbound call; with for_dealer, the dealer's own token too."""
    headers: dict[str, str] = {}
    if for_dealer:
        dealer_token = _dealer_token.get()
        if not dealer_token:
            # A bug, not a dealer's mistake: every dealer call runs inside a dealer's request
            raise ServiceAuthError("no signed-in dealer for a call made on a dealer's behalf")
        headers[DEALER_HEADER] = dealer_token
    try:
        headers.update(await token_source().headers(audience, scopes))
    except (ServiceTokenError, ValueError) as exc:
        logger.error("no service token for %s (%s): %s", audience, " ".join(scopes), exc)
        raise ServiceAuthError(str(exc)) from exc
    return headers


def require_service(scope: str, *clients: str):
    """Route dependency: a service token from one of `clients` with `scope`; returns the client id."""
    check: list[Authenticated] = []

    async def dependency(request: Request) -> str:
        if not check:
            check.append(Authenticated(token_verifier(), service=True, scopes={scope}, clients=set(clients)))
        caller = await check[0](request)
        logger.info("service call from %s: %s %s", caller.client_id, request.method, request.url.path)
        return caller.client_id

    return dependency
