"""
Centralised application settings.

Secret loading priority (highest -> lowest):
  1. Environment variables  - set by the deployment platform
  2. .env file              - local development only; silently ignored
                              when absent (e.g. inside a container)
"""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    # Database
    database_url: str = ""
    pghost: str = "localhost"
    pgport: int = 5432
    pguser: str = ""
    pgpassword: str = ""
    pgdatabase: str = "dealerhub"

    # CORS allowed origins (comma-separated)
    cors_origins: str = "http://localhost:5173,http://localhost:5174"

    # atoloans-auth, for ending a dealer's sessions after a password change, reset or
    # deactivation (in-cluster URL). Unset = skipped (local development).
    auth_service_url: str = ""

    # Swagger UI / OpenAPI schema — on for local dev only
    enable_docs: bool = False

    # Dealers sign in at atoloans-auth through the gateway (oauth2-proxy), which sends
    # their access token with every request. Checked with atoloans-auth-client against
    # AUTH_ISSUER (Hydra's issuer, required) and must be for AUTH_AUDIENCE with typ "dealer".
    # Old JWT_* / AUTH_COOKIE_* / AUTH_MODE variables are ignored if still set.
    auth_issuer: str = ""
    auth_audience: str = "atoloans-dealer-api"
    # Atoloan staff (auth plan step 5c): /admin/* takes only their tokens, issued for the
    # admin site (typ "staff"), never a dealer's
    auth_staff_audience: str = "atoloans-admin-api"
    # Service tokens (auth plan step 4, app/core/service_tokens.py): dealer-hub is the
    # Hydra client AUTH_CLIENT_ID with AUTH_CLIENT_SECRET, and calls atoloan-backend,
    # bank-finder and atoloans-auth with 5-minute tokens from Hydra's token endpoint.
    # Unset secret = those calls fail (the target "unavailable"). AUTH_TOKEN_URL /
    # AUTH_JWKS_URL only where the issuer URL isn't reachable from here. The old
    # TOKEN_* / SERVICE_TOKEN / ACCEPT_SHARED_SERVICE_TOKEN variables are ignored.
    auth_client_id: str = "dealer-hub"
    auth_client_secret: str = ""
    auth_token_url: str = ""
    auth_jwks_url: str = ""

    # Base URL of the dealer-ui frontend, used to build the public
    # scan-landing link encoded in QR codes: {frontend_public_base_url}/d/{dealer_id}
    frontend_public_base_url: str = "http://localhost:5173"

    # Base URL of the atoloan-backend service, source of truth for bank/
    # credit-union data (GET {atoloan_backend_base_url}/credit-unions)
    atoloan_backend_base_url: str = "http://localhost:8001"

    # Base URL of the atoloans-bank-finder service, which runs the 700Credit
    # soft pull and bank match (POST {bank_finder_base_url}/findback)
    bank_finder_base_url: str = "http://localhost:8003"

    model_config = SettingsConfigDict(
        # env_file is silently ignored when the file does not exist,
        # so this is safe inside containers where there is no .env file.
        env_file=str(_ENV_FILE) if _ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
