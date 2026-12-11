import pytest

from app.core.config import Settings


def test_old_session_settings_are_ignored(monkeypatch):
    """Deployments may still set the cookie-era variables: the app must start anyway."""
    for name, value in {"JWT_SECRET_KEY": "", "AUTH_MODE": "cookie", "AUTH_COOKIE_SECURE": "false"}.items():
        monkeypatch.setenv(name, value)
    settings = Settings()
    assert not hasattr(settings, "jwt_secret_key") and not hasattr(settings, "auth_mode")


def test_daily_quota_is_per_key_and_rolls_off(monkeypatch):
    from fastapi import HTTPException

    from app.core import security

    now = [1000.0]
    monkeypatch.setattr(security.time, "monotonic", lambda: now[0])
    quota = security.DailyQuota(2, "limit")
    quota.take("a")
    quota.take("a")
    with pytest.raises(HTTPException):
        quota.take("a")
    quota.take("b")  # other dealers unaffected
    now[0] += quota.WINDOW_SECONDS
    quota.take("a")  # old uses rolled off
