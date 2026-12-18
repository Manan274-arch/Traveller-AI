from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TRAVELLER_",
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Traveller AI"
    app_version: str = "0.1.0"
    debug: bool = False
    serve_frontend: bool = False
    session_cookie_secure: bool = True
    daily_generation_limit: int = Field(default=4, ge=1)
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = ["http://localhost:5173"]
    database_url: SecretStr | None = Field(default=None, validation_alias="DATABASE_URL")
    database_direct_url: SecretStr | None = Field(
        default=None, validation_alias="DATABASE_DIRECT_URL"
    )


    @field_validator("cors_origins")
    @classmethod
    def require_explicit_origins(cls, origins: list[str]) -> list[str]:
        if any("*" in origin for origin in origins):
            raise ValueError("Credentialed CORS requires explicit origins.")
        return origins


settings = Settings()


class ProviderSettings(BaseSettings):
    """Server-side provider settings. Construction performs no network access."""

    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    groq_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    ors_api_key: SecretStr | None = None
    geoapify_api_key: SecretStr | None = None
    groq_model: Literal["openai/gpt-oss-120b", "openai/gpt-oss-20b"] = "openai/gpt-oss-120b"
    provider_timeout_seconds: float = Field(default=15, gt=0, le=30)
    provider_retries: int = Field(default=1, ge=0, le=2)
    wikivoyage_contact: str = "https://github.com/Manan274-arch/Traveller-AI"
    # Enable durable public-source retention only after reviewing provider and source terms.
    research_retention_enabled: bool = False
