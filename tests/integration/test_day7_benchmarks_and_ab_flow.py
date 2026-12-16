from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from redis.asyncio import Redis

from prismeval.config import Settings

pytestmark = pytest.mark.integration


async def execute(*args: str, expected: int = 0) -> str:
    process = await asyncio.create_subprocess_exec(
        sys.executable, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        async with asyncio.timeout(900):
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
        "benchmarks/coding-bench/manifest.json",
        "--format",
        "json",
    )
    first = json.loads(await execute(*create))
    assert first["created"] and first["dataset"]["case_count"] == 6
    await execute(*create, expected=2)
    skipped = json.loads(await execute(*create, "--if-exists", "skip"))
    assert skipped == {**first, "created": False}

    await execute("scripts/seed_benchmarks.py")


@pytest.mark.docker
async def test_coding_ab_flow(
    integration_settings: Settings,
    redis_client: Redis,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRISMEVAL_DATABASE_URL", integration_settings.database_url)
    monkeypatch.setenv("PRISMEVAL_REDIS_KEY_PREFIX", integration_settings.redis_key_prefix)
    monkeypatch.setenv("PRISMEVAL_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    configs = []
    for profile in ("v1", "v2"):
        path = tmp_path / f"{profile}.json"
        path.write_text(
            json.dumps(
                {
                    "harbor": {
                        "agent": {
                            "kwargs": {
                                "upload_cli_path": str(
                                    Path("tests/fixtures/treejcode_stub.py").resolve()
                                ),
                                "extra_args": ["--profile", profile],
                            }
                        }
                    }
                }
            )
        )
        configs.append(str(path))
    await execute(
        "scripts/run_ab_experiment.py",
        "--baseline-config",
        configs[0],
        "--candidate-config",
        configs[1],
        "--k",
        "1",
        "--output-dir",
        str(tmp_path),
        "--report-name",
        "test",
    )
    report = json.loads((tmp_path / "test.json").read_text())
    assert "95% CI" in (tmp_path / "test.md").read_text()
    b, c = report["baseline_summary"], report["candidate_summary"]
    assert b["graded_trials"] == c["graded_trials"] == 6
    assert b["pass_at_1"] == 0.5 and c["pass_at_1"] == 1
    assert b["cache_hit_rate"] < 0.7 <= c["cache_hit_rate"]
    cli = ("-m", "prismeval.cli")
    assert report["gate_result"]["passed"]
    gate = (*cli, "gate", "--max-regressions", "0", "--max-new-safety-violations", "0")
    await execute(*gate, "--baseline", b["run_id"], "--candidate", c["run_id"])
    await execute(*gate, "--baseline", c["run_id"], "--candidate", b["run_id"], expected=1)
