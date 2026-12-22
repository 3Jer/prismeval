from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PRISMEVAL_", env_file=".env", extra="ignore")

    database_url: str = (
        "mysql+aiomysql://prismeval:prismeval@localhost:3306/prismeval?charset=utf8mb4"
    )
    test_database_url: str = (
        "mysql+aiomysql://prismeval:prismeval@localhost:3306/prismeval_test?charset=utf8mb4"
    )
    redis_url: str = "redis://localhost:6379/0"
    artifact_backend: Literal["local"] = "local"
    artifact_dir: Path = Path("./artifacts")
    harbor_work_dir: Path = Path("/tmp/prismeval-harbor")
    worker_concurrency: int = Field(default=4, ge=1)
    sandbox_concurrency: int = Field(default=2, ge=1)
    lease_seconds: float = Field(default=60.0, gt=0)
    heartbeat_interval_seconds: float = Field(default=15.0, gt=0)
    reaper_interval_seconds: float = Field(default=10.0, gt=0)
    worker_poll_interval_seconds: float = Field(default=0.5, gt=0)
    sse_keepalive_seconds: float = Field(default=15.0, gt=0)
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    redis_key_prefix: str = "prismeval"
    llm_rpm_limit: int = 60
    llm_tpm_limit: int = 120000
    model_pricing_json: str | None = Field(default=None, exclude_if=lambda value: value is None)
    judge_model: str = "gpt-4o-mini"
    judge_timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    judge_max_retries: int = Field(default=2, ge=0)
    openai_api_key: str | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_base_url: str | None = Field(default=None, validation_alias="OPENAI_BASE_URL")


@lru_cache
def get_settings() -> Settings:
    return Settings()
