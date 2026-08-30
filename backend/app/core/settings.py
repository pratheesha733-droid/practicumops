from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "PracticumOps API"
    environment: str = "development"
    gemini_model: str = "gemini-3.6-flash"
    google_cloud_project: str | None = None
    firestore_database: str = "(default)"
    frontend_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
