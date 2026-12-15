from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import PositiveInt, SecretStr

class Settings(BaseSettings):
    app_name: str = "AI Learning Assistant API"
    database_url: str
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None
    supabase_storage_bucket: str = "documents"
    pdf_storage_quota_bytes: PositiveInt | None = None
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.1-flash-lite"
    google_oauth_client_id: str | None = None
    google_oauth_client_secret: SecretStr | None = None
    google_oauth_redirect_uri: str | None = None
    google_auth_frontend_origin: str | None = None
    password_email_enabled: bool = False
    brevo_api_key: SecretStr | None = None
    email_sender: str | None = None
    email_frontend_origin: str | None = None
    account_reset_maintenance: bool = False
    account_reset_project_ref: str | None = None
    account_reset_bucket: str | None = None
    account_reset_api_origin: str | None = None
    ai_telemetry_enabled: bool = True
    frontend_cors_origins: list[str] = [
        "http://localhost:5173", "http://127.0.0.1:5173", "https://studypilot-ai-8ax3.onrender.com",
    ]

    @property
    def google_auth_enabled(self) -> bool:
        secret = self.google_oauth_client_secret
        return all((
            self.google_oauth_client_id,
            secret.get_secret_value() if secret is not None else None,
            self.google_oauth_redirect_uri,
            self.google_auth_frontend_origin,
        ))

    model_config = SettingsConfigDict(env_file=".env")


settings = Settings()
