"""
Gateway access tokens for tests: signed with a local ES256 key, checked by a real
TokenVerifier whose JWKS comes from that key (no network).
"""
import json
import time
import uuid

import httpx
import jwt
from atoloans_auth_client import TokenVerifier
from cryptography.hazmat.primitives.asymmetric import ec

ISSUER = "https://auth.atoloans.test"
KEY = ec.generate_private_key(ec.SECP256R1())


def jwks_transport(state: dict | None = None) -> httpx.MockTransport:
    def handler(request):
        if state is not None and state.get("down"):
            return httpx.Response(503)
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
        return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "alg": "ES256", "use": "sig"}]})
    return httpx.MockTransport(handler)


def verifier(state: dict | None = None) -> TokenVerifier:
    return TokenVerifier(issuer=ISSUER, audience="atoloans-dealer-api", transport=jwks_transport(state))


def dealer_token(user_id, dealer_id=None, typ="dealer", aud="atoloans-dealer-api", key=KEY, role="owner") -> str:
    """A dealership user's access token as atoloans-auth issues it: sub = user_id, the
    dealership in dealer_id (defaults to user_id for made-up ids)."""
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": [aud], "sub": user_id, "client_id": "dealer-web", "iat": now, "exp": now + 300,
                       "jti": uuid.uuid4().hex, "typ": typ, "dealer_id": dealer_id or user_id, "dealer_role": role,
                       "roles": ["dealer"]},
                      key, algorithm="ES256", headers={"kid": "k1"})


def staff_verifier(state: dict | None = None) -> TokenVerifier:
    return TokenVerifier(issuer=ISSUER, audience="atoloans-admin-api", transport=jwks_transport(state))


def staff_token(staff_id="STF-000001", typ="staff", roles=("staff",), aud="atoloans-admin-api", key=KEY, **extra) -> str:
    """An Atoloan staff member's access token for the admin site (auth plan step 5c)."""
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": [aud], "sub": staff_id, "client_id": "staff-web", "iat": now, "exp": now + 300,
              "jti": uuid.uuid4().hex, "typ": typ, "roles": list(roles), "email": f"{staff_id.lower()}@atoloan.test", **extra}
    return jwt.encode(claims, key, algorithm="ES256", headers={"kid": "k1"})


def user_token(user: dict, **kw) -> str:
    """The token for a user dict from the conftest fixtures (user_id, dealer_id)."""
    return dealer_token(user["user_id"], user["dealer_id"], **kw)


def gateway_headers(token: str) -> dict[str, str]:
    """What the gateway adds to a signed-in dealer's request."""
    return {"X-Auth-Request-Access-Token": token}


def service_token(client: str, scopes, aud="atoloans-dealer-api", key=KEY, **overrides) -> str:
    """A Hydra client credentials token: the service itself (sub == client_id, no typ)."""
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": [aud], "sub": client, "client_id": client, "iat": now, "exp": now + 300,
              "jti": uuid.uuid4().hex, "scp": list(scopes)}
    claims.update(overrides)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="ES256", headers={"kid": "k1"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class FakeTokenSource:
    """Stands in for Hydra's token endpoint: records (audience, scopes) asked for."""

    def __init__(self, error: Exception | None = None):
        self.asked: list[tuple[str, tuple[str, ...]]] = []
        self.error = error

    async def headers(self, audience, scopes):
        self.asked.append((audience, tuple(scopes)))
        if self.error:
            raise self.error
        return {"Authorization": f"Bearer svc-token-for-{audience}"}
