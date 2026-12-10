import pytest

from app.core.config import Settings
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import settings
from app.main import app


@pytest.mark.parametrize(("client_secret", "expected"), [
    ("", False),
    ("fake-client-secret", True),
])
def test_google_auth_enabled_only_when_configured(monkeypatch, client_secret, expected):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", client_secret)
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setenv("GOOGLE_AUTH_FRONTEND_ORIGIN", "http://localhost:5173")

    settings = Settings(database_url="sqlite://", jwt_secret_key="test-only", _env_file=None)

    assert settings.google_auth_enabled is expected

@pytest.mark.parametrize("enabled", [False, True])
def test_google_config_returns_only_availability(monkeypatch, enabled):
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", SecretStr("fake-secret") if enabled else None)
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setattr(settings, "google_auth_frontend_origin", "http://localhost:5173")

    with TestClient(app) as client:
        response = client.get("/auth/google/config")

    assert response.status_code == 200
    assert response.json() == {"enabled": enabled}