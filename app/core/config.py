from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    ENV: Literal["development", "test", "production"] = "development"
    DATABASE_URL: str = "postgresql+asyncpg://geo:geo@localhost:5432/geo_field_ops"
    FIREBASE_CREDENTIALS_PATH: str | None = None
    # Comma-separated list of allowed origins, e.g. "https://ops.example.com,http://localhost:3000"
    CORS_ORIGINS: str = "*"
    # Ingest requests allowed per reporter (device key or user) per minute, per process.
    INGEST_RATE_LIMIT_PER_MINUTE: int = Field(default=60, ge=1)

    @property
    def is_production(self) -> bool:
        return self.ENV == "production"

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]


settings = Settings()
