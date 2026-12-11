"""
Centralised application settings.

Secret loading priority (highest -> lowest):
  1. Environment variables  - set by the deployment platform
  2. .env file              - local development only; silently ignored
                              when absent (e.g. inside a container)
"""
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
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

    # Auth — JWT_SECRET_KEY has no default: the app refuses to start without
    # a real one (generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`)
    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 60 * 12  # 12h
    auth_cookie_name: str = "dealerhub_session"
    # Secure by default; set AUTH_COOKIE_SECURE=false only for local http dev
    auth_cookie_secure: bool = True

    # Service-to-service tokens, one per caller-to-target pair (app/core/security.py),
    # each the same value on both ends (atoloan/<env>/<caller>-to-<target>):
    # TOKEN_TO_BACKEND (dealer-hub-to-backend) and TOKEN_TO_BANK_FINDER
    # (dealer-hub-to-bank-finder) are sent; TOKEN_FROM_BANK_FINDER
    # (bank-finder-to-dealer-hub) is required on /internal.
    token_to_backend: str = ""
    token_to_bank_finder: str = ""
    token_from_bank_finder: str = ""
    # TOKEN_FROM_AUTH (atoloans-auth-to-dealer-hub): atoloans-auth checking a dealer's
    # password at sign-in (/internal/auth). Only that caller may use those routes.
    token_from_auth: str = ""
    # atoloans-auth, for ending a dealer's sessions after a password change, reset or
    # deactivation: AUTH_SERVICE_URL (in-cluster) and TOKEN_TO_AUTH (dealer-hub-to-auth,
    # = atoloans-auth's TOKEN_FROM_DEALER_HUB). AUTH_SERVICE_URL unset = skipped (local).
    auth_service_url: str = ""
    token_to_auth: str = ""
    # Old shared secret, from before per-caller tokens: sent where a target's own
    # token is unset, and accepted (with a warning) while ACCEPT_SHARED_SERVICE_TOKEN
    # is true. Turn that off, then delete SERVICE_TOKEN, once the warnings stop.
    service_token: str = ""
    accept_shared_service_token: bool = True

    # Swagger UI / OpenAPI schema — on for local dev only
    enable_docs: bool = False

    # Dealer sign-in via the gateway (auth plan step 3). AUTH_MODE: cookie (default:
    # this service's dealerhub_session JWT) | both (the gateway's access token when
    # present, else the cookie) | token. Tokens are checked with atoloans-auth-client
    # against AUTH_ISSUER (Hydra) and must be for AUTH_AUDIENCE with typ "dealer".
    auth_mode: str = "cookie"
    auth_issuer: str = ""
    auth_audience: str = "atoloans-dealer-api"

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

    @field_validator("jwt_secret_key")
    @classmethod
    def _strong_jwt_secret(cls, value: str) -> str:
        if len(value) < 32 or value == "dev-secret-change-me":
            raise ValueError("JWT_SECRET_KEY must be set to a random value of at least 32 characters")
        return value

    @property
    def inbound_service_tokens(self) -> dict[str, str]:
        """Caller name -> the token it sends here."""
        return {"bank-finder": self.token_from_bank_finder, "auth": self.token_from_auth}

    @property
    def backend_headers(self) -> dict[str, str]:
        """For calls to atoloan-backend."""
        return {"X-Service-Token": self.token_to_backend or self.service_token}

    @property
    def bank_finder_headers(self) -> dict[str, str]:
        """For calls to atoloans-bank-finder."""
        return {"X-Service-Token": self.token_to_bank_finder or self.service_token}

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
