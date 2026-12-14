from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in os.environ:
        if name.startswith("PRISMEVAL_") or name in {"OPENAI_API_KEY", "OPENAI_BASE_URL"}:
            monkeypatch.delenv(name)


def test_settings_defaults(clean_environment: None) -> None:
    from prismeval.config import Settings

    settings = Settings(_env_file=None)
    assert settings.model_dump() == {
        "database_url": "mysql+aiomysql://prismeval:prismeval@localhost:3306/prismeval?charset=utf8mb4",
        "test_database_url": "mysql+aiomysql://prismeval:prismeval@localhost:3306/prismeval_test?charset=utf8mb4",
        "redis_url": "redis://localhost:6379/0",
        "artifact_backend": "local",
        "artifact_dir": Path("artifacts"),
        "harbor_work_dir": Path("/tmp/prismeval-harbor"),
        "worker_concurrency": 4,
        "sandbox_concurrency": 2,
        "lease_seconds": 60,
        "heartbeat_interval_seconds": 15,
        "reaper_interval_seconds": 10,
        "worker_poll_interval_seconds": 0.5,
        "sse_keepalive_seconds": 15.0,
        "cors_origins": ["http://localhost:5173", "http://127.0.0.1:5173"],
        "redis_key_prefix": "prismeval",
        "llm_rpm_limit": 60,
        "llm_tpm_limit": 120000,
        "judge_model": "gpt-4o-mini",
        "judge_timeout_seconds": 30.0,
        "judge_max_retries": 2,
        "openai_api_key": None,
        "openai_base_url": None,
    }


def test_settings_environment_overrides_dotenv(
    clean_environment: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from prismeval.config import get_settings

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "PRISMEVAL_WORKER_CONCURRENCY=5\nPRISMEVAL_ARTIFACT_DIR=data\nUNRELATED=value\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PRISMEVAL_WORKER_CONCURRENCY", "8")
    monkeypatch.setenv("OPENAI_API_KEY", "example")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.worker_concurrency == 8
        assert settings.artifact_dir == Path("data")
        assert settings.openai_api_key == "example"
        assert settings.openai_base_url == "https://example.test/v1"
        assert get_settings() is settings
    finally:
        get_settings.cache_clear()


def test_enum_values() -> None:
    from prismeval.db.enums import (
        EvalRunStatus,
        GradeDimension,
        RunnerType,
        SpanStatus,
        SpanType,
        TrialStatus,
    )

    assert {member.value for member in RunnerType} == {"mock", "harbor", "protocol"}
    assert {member.value for member in EvalRunStatus} == {
        "pending",
        "running",
        "completed",
        "failed",
        "cancelled",
    }
    assert {member.value for member in TrialStatus} == {
        "pending",
        "running",
        "grading",
        "succeeded",
        "failed",
        "timeout",
        "cancelled",
    }
    assert {member.value for member in SpanType} == {
        "trial",
        "turn",
        "llm_call",
        "tool_call",
        "compact_event",
        "subagent",
        "verifier",
    }
    assert {member.value for member in SpanStatus} == {"unset", "ok", "error"}
    assert {member.value for member in GradeDimension} == {
        "outcome",
        "trajectory",
        "safety",
        "efficiency",
    }
