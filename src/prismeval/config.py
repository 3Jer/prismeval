from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PRISMEVAL_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://prismeval:prismeval@localhost:5432/prismeval"
    test_database_url: str = (
        "postgresql+asyncpg://prismeval:prismeval@localhost:5432/prismeval_test"
    )
    redis_url: str = "redis://localhost:6379/0"
    artifact_backend: Literal["local"] = "local"
    artifact_dir: Path = Path("./artifacts")
    worker_concurrency: int = 4
    sandbox_concurrency: int = 2
    lease_seconds: int = 60
    heartbeat_interval_seconds: int = 15
    reaper_interval_seconds: int = 10
    llm_rpm_limit: int = 60
    llm_tpm_limit: int = 120000
    judge_model: str = "gpt-4o-mini"
    openai_api_key: str | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_base_url: str | None = Field(default=None, validation_alias="OPENAI_BASE_URL")


@lru_cache
def get_settings() -> Settings:
    return Settings()
