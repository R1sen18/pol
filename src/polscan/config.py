"""Settings from environment variables with the prefix POLSCAN_ and a .env file."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="POLSCAN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg://polscan:polscan@localhost:5432/polscan"
    test_database_url: str = "postgresql+psycopg://polscan:polscan@localhost:5432/polscan_test"
    data_api_base: str = "https://data-api.polymarket.com/v2"
    gamma_api_base: str = "https://gamma-api.polymarket.com"
    http_min_interval_seconds: float = 0.5
    http_max_retries: int = 6
    ingest_poll_seconds: int = 30
    ingest_overlap_seconds: int = 300
    ingest_page_limit: int = 1000
    retention_months: int | None = Field(default=None, ge=1)
    web_host: str = "127.0.0.1"
    web_port: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()
