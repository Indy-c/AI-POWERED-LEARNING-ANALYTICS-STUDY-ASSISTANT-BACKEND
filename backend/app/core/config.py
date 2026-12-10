from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import SecretStr

class Settings(BaseSettings):
    app_name: str = "AI Learning Assistant API"
    database_url: str
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None
    supabase_storage_bucket: str = "documents"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.1-flash-lite"
    google_oauth_client_id: str | None = None
    google_oauth_client_secret: SecretStr | None = None
    google_oauth_redirect_uri: str | None = None
    google_auth_frontend_origin: str | None = None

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