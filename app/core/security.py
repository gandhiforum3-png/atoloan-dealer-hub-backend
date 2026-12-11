"""
Service-to-service auth for /internal routes, a login-failure throttle, and
per-dealer daily quotas for costly operations.

Service-to-service auth: each calling service has its own token
(TOKEN_FROM_<CALLER>, the same value as that caller's TOKEN_TO_<THIS SERVICE>;
atoloan/<env>/<caller>-to-<target> in Secrets Manager), so a leaked token opens
only that caller's routes, and every call is logged with who made it. The old
shared SERVICE_TOKEN is still accepted, with a warning, until
ACCEPT_SHARED_SERVICE_TOKEN=false.

Callers here: atoloans-bank-finder (a dealer's bank network, /internal).
"""
import hmac
import logging
import time
from collections import defaultdict, deque

from fastapi import Header, HTTPException, Request

from app.core.config import get_settings

logger = logging.getLogger(__name__)

SHARED_TOKEN = "shared SERVICE_TOKEN"


def _matches(sent: str, expected: str) -> bool:
    # Fail closed: an unset token must never match an empty header. Compared as
    # bytes, so a non-ASCII header is a mismatch rather than a TypeError.
    return bool(expected) and hmac.compare_digest(sent.encode(), expected.encode())


def service_caller(x_service_token: str) -> str | None:
    """Which service sent this X-Service-Token: its name, SHARED_TOKEN for the old
    shared SERVICE_TOKEN (only while ACCEPT_SHARED_SERVICE_TOKEN is on), or None."""
    settings = get_settings()
    for name, token in settings.inbound_service_tokens.items():
        if _matches(x_service_token, token):
            return name
    if settings.accept_shared_service_token and _matches(x_service_token, settings.service_token):
        return SHARED_TOKEN
    return None


def log_service_call(caller: str, request: Request) -> None:
    if caller == SHARED_TOKEN:
        # The switch-over gate: SERVICE_TOKEN can be deleted once this hasn't fired for 7 days
        logger.warning("service call with the shared SERVICE_TOKEN: %s %s", request.method, request.url.path)
    else:
        logger.info("service call from %s: %s %s", caller, request.method, request.url.path)


def require_caller(*allowed: str):
    """Route dependency for routes only some services may call. The shared
    SERVICE_TOKEN never qualifies: it can't say which service is calling."""

    def dependency(request: Request, x_service_token: str = Header(default="")) -> str:
        caller = service_caller(x_service_token)
        if caller is None or caller == SHARED_TOKEN or caller not in allowed:
            raise HTTPException(status_code=401, detail="not authorized")
        log_service_call(caller, request)
        return caller

    return dependency


def require_service_token(request: Request, x_service_token: str = Header(default="")) -> str:
    """Route dependency: 401 unless a known service sent the call; returns its name."""
    caller = service_caller(x_service_token)
    if caller is None:
        raise HTTPException(status_code=401, detail="not authorized")
    log_service_call(caller, request)
    return caller


class LoginThrottle:
    """Sliding-window cap on failed logins.

    - 5 failures per (email, client IP): stops guessing from one source
      without letting a stranger lock a dealer out from the dealer's own IP.
    - 50 failures per email across all IPs: hard ceiling on distributed guessing.

    Client IP is the real one only when uvicorn runs with --proxy-headers
    behind the ingress (see Dockerfile).

    ponytail: in-process memory — each replica counts separately and a restart
    resets it. Move to Redis when running more than one replica.
    """

    WINDOW_SECONDS = 15 * 60
    MAX_FAILURES = 5
    MAX_FAILURES_PER_EMAIL = 50

    def __init__(self) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _count(self, key: str) -> int:
        hits = self._failures[key]
        cutoff = time.monotonic() - self.WINDOW_SECONDS
        while hits and hits[0] <= cutoff:
            hits.popleft()
        return len(hits)

    def check(self, email: str, ip: str) -> None:
        if self._count(f"{email}|{ip}") >= self.MAX_FAILURES or self._count(email) >= self.MAX_FAILURES_PER_EMAIL:
            raise HTTPException(status_code=429, detail="too many failed sign-in attempts, try again later")

    def record_failure(self, email: str, ip: str) -> None:
        now = time.monotonic()
        self._failures[f"{email}|{ip}"].append(now)
        self._failures[email].append(now)

    def reset(self, email: str, ip: str) -> None:
        self._failures.pop(f"{email}|{ip}", None)


login_throttle = LoginThrottle()


class DailyQuota:
    """At most `limit` uses per key per rolling 24h.

    ponytail: in-process memory, same ceiling as LoginThrottle — per replica,
    reset on restart. Move to Redis/DB when running more than one replica.
    """

    WINDOW_SECONDS = 24 * 60 * 60

    def __init__(self, limit: int, detail: str) -> None:
        self.limit = limit
        self.detail = detail
        self._uses: dict[str, deque[float]] = defaultdict(deque)

    def take(self, key: str) -> None:
        uses = self._uses[key]
        now = time.monotonic()
        while uses and uses[0] <= now - self.WINDOW_SECONDS:
            uses.popleft()
        if len(uses) >= self.limit:
            raise HTTPException(status_code=429, detail=self.detail)
        uses.append(now)


# Every parse is a paid LLM call (up to 64k output tokens) — cap it per dealer.
rate_sheet_parse_quota = DailyQuota(20, "daily rate sheet upload limit reached, try again tomorrow")
