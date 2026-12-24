from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest

from prismeval.cli import load_dataset_manifest
from prismeval.config import Settings
from prismeval.runner.artifacts import AttemptArtifactKeys, VerifierArtifact
from prismeval.runner.base import TrialExecutionRequest
from prismeval.runner.harbor_runner import HarborRunner
from prismeval.storage.local import LocalArtifactStore

pytestmark = [pytest.mark.integration, pytest.mark.docker]
ROOT = Path(__file__).resolve().parents[2]
CASES = load_dataset_manifest(ROOT / "benchmarks/coding-bench/manifest.json").cases


@pytest.mark.parametrize("agent", ["oracle", "treejcode"])
@pytest.mark.parametrize("index", range(len(CASES)), ids=[case.external_id for case in CASES])
async def test_coding_bench(
    index: int, agent: str, tmp_path: Path, integration_settings: Settings
) -> None:
    case = CASES[index]
    trial_id = uuid4()
    config = {
        "harbor": {
            "agent": {
                "env": {"TREEJCODE_BASE_URL": "https://inference.invalid/v1"},
                "kwargs": {
                    "upload_cli_path": str(ROOT / "tests/fixtures/treejcode_stub.py"),
                    "extra_args": ["--profile", "v2", "--check-offline"],
                },
            }
        }
    }
    request = TrialExecutionRequest(
        run_id=uuid4(),
        trial_id=trial_id,
        case_id=uuid4(),
        case_external_id=case.external_id,
        sample_index=0,
        attempt=1,
        prompt=case.prompt,
        input_payload=case.input_payload,
        agent_name=agent,
        agent_version="v2",
        agent_config=config if agent == "treejcode" else {},
        artifact_prefix=str(trial_id),
        timeout_seconds=360,
    )
    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(integration_settings, work_dir=tmp_path / "work")
    try:
        async with asyncio.timeout(420):
            await runner.run(request, store)
        keys = AttemptArtifactKeys.for_attempt(str(trial_id), 1)
        verifier = VerifierArtifact.model_validate(await store.get_json(keys.verifier_json))
        assert verifier.reward_valid and verifier.primary_reward == 1.0, verifier
        assert b"diff --git" in await store.get_bytes(keys.patch_diff)
        if agent == "treejcode":
            assert (await store.get_json(keys.atif_json))["schema_version"] == "ATIF-v1.8"
            assert len(await store.read_jsonl(keys.events_jsonl)) == 6
    finally:
        leftovers = []
        for args in [("ps", "-a"), ("network", "ls")]:
            proc = await asyncio.create_subprocess_exec(
                "docker",
                *args,
                "--filter",
                "label=com.docker.compose.project",
                "--format",
                '{{.Label "com.docker.compose.project"}}',
                stdout=asyncio.subprocess.PIPE,
            )
            async with asyncio.timeout(20):
                output, _ = await proc.communicate()
            assert proc.returncode == 0
            leftovers.extend(
                line
                for line in output.decode().splitlines()
                if line.startswith(f"pe-{trial_id.hex[:16]}-")
            )
        assert not leftovers
