from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "local"
    database_url: str
    jwt_secret: SecretStr
    jwt_issuer: str
    jwt_audience: str
    supabase_url: str | None = None
    supabase_jwt_audience: str = "authenticated"
    supabase_jwt_algorithm: str = "ES256"
    anonymous_access_hmac_key: SecretStr | None = None
    anonymous_access_hmac_key_id: str = "local-v1"
    anonymous_access_secret_ttl_days: int = Field(default=365, gt=0, le=3650)
    anonymous_access_rate_limit: int = Field(default=60, gt=0, le=1000)
    anonymous_submission_rate_limit: int = Field(default=10, gt=0, le=100)
    anonymous_rate_limit_window_seconds: int = Field(default=60, gt=0, le=3600)
    gemini_api_key: SecretStr | None = None
    complaint_analyst_model: str = "gemini-3.1-flash-lite"
    complaint_analyst_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    complaint_analyst_categories: str | None = None
    complaint_analyst_policy_file: str | None = None
    complaint_media_storage_dir: str = "./private_media"
    complaint_analysis_worker_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    resolution_routing_model: str = "gemini-3.1-flash-lite"
    resolution_routing_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    resolution_routing_policy_dir: str = "backend/app/agents/ai agent 2/policies"
    monitoring_escalation_model: str = "gemini-3.1-flash-lite"
    monitoring_escalation_timeout_seconds: float = Field(default=20.0, gt=0, le=60)
    monitoring_worker_poll_seconds: float = Field(default=30.0, gt=0, le=300)
    citizen_verification_reminder_hours: int = Field(default=48, gt=0, le=168)
    citizen_verification_overdue_calendar_days: int = Field(default=7, gt=0, le=30)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if secret.startswith("replace-with-"):
            raise ValueError("Replace the JWT_SECRET placeholder before starting the API")
        if len(secret.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET must contain at least 32 bytes")
        return value

    @field_validator("supabase_url")
    @classmethod
    def validate_supabase_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if not value.startswith("https://"):
            raise ValueError("SUPABASE_URL must use HTTPS")
        return value

    @field_validator("supabase_jwt_algorithm")
    @classmethod
    def validate_supabase_jwt_algorithm(cls, value: str) -> str:
        if value not in {"ES256", "RS256"}:
            raise ValueError("SUPABASE_JWT_ALGORITHM must be ES256 or RS256")
        return value

    @field_validator("anonymous_access_hmac_key")
    @classmethod
    def validate_anonymous_access_hmac_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        secret = value.get_secret_value()
        if secret.startswith("replace-with-"):
            raise ValueError("Replace the ANONYMOUS_ACCESS_HMAC_KEY placeholder before enabling anonymous access")
        if len(secret.encode("utf-8")) < 32:
            raise ValueError("ANONYMOUS_ACCESS_HMAC_KEY must contain at least 32 bytes")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
