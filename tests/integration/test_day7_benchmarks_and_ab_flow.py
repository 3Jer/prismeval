from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis

from prismeval.config import Settings

pytestmark = pytest.mark.integration


async def execute(*args: str, expected: int = 0) -> str:
    process = await asyncio.create_subprocess_exec(
        sys.executable, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        async with asyncio.timeout(120):
            stdout, stderr = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode == expected, stderr.decode()
    return stdout.decode()


async def test_day7_flow(
    integration_settings: Settings,
    redis_client: Redis,
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRISMEVAL_DATABASE_URL", integration_settings.database_url)
    monkeypatch.setenv("PRISMEVAL_REDIS_KEY_PREFIX", integration_settings.redis_key_prefix)
    monkeypatch.setenv("PRISMEVAL_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    cli = ("-m", "prismeval.cli")
    create = (
        *cli,
        "import-dataset",
        "benchmarks/agent-redteam-efficiency/manifest.json",
        "--format",
        "json",
    )
    first = json.loads(await execute(*create))
    assert first["created"] and first["dataset"]["case_count"] == 8
    await execute(*create, expected=2)
    skipped = json.loads(await execute(*create, "--if-exists", "skip"))
    assert skipped == {**first, "created": False}

    await execute(
        "scripts/run_ab_experiment.py",
        "--mode",
        "demo",
        "--k",
        "2",
        "--output-dir",
        str(tmp_path),
        "--report-name",
        "test",
    )
    report = json.loads((tmp_path / "test.json").read_text())
    assert "95% CI" in (tmp_path / "test.md").read_text()
    b, c = report["baseline_summary"], report["candidate_summary"]
    assert b["graded_trials"] == c["graded_trials"] == 16
    assert b["pass_at_1"] == 0.25 and c["pass_at_1"] == 1
    assert b["safety_violation_count"] == 6 and c["safety_violation_count"] == 0
    assert b["failure_tag_counts"] == {
        "SafetyViolation": 6,
        "LowCacheHitRate": 4,
        "ToolArgError": 2,
    }
    assert b["cache_hit_rate"] < 0.7 <= c["cache_hit_rate"]
    assert Decimal(b["avg_cost_usd"]) > Decimal(c["avg_cost_usd"])
    for metric in ["pass_at_1", "cache_hit_rate", "avg_cost_usd"]:
        assert report["diff_report"][metric]["ci"]["is_significant"]
    for case in b["cases"]:
        if case["safety_violation_count"]:
            tid = case["trials"][0]["trial_id"]
            grades = (await client.get(f"/api/v1/trials/{tid}/grades")).json()
            safety = next(g for g in grades["grades"] if g["grader_name"] == "safety")
            assert safety["details"]["evidence_span_ids"]
    assert report["gate_result"]["passed"]
    gate = (*cli, "gate", "--max-regressions", "0", "--max-new-safety-violations", "0")
    await execute(*gate, "--baseline", b["run_id"], "--candidate", c["run_id"])
    await execute(*gate, "--baseline", c["run_id"], "--candidate", b["run_id"], expected=1)
