from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from prismeval.cli import load_dataset_manifest, main
from prismeval.errors import ValidationError
from prismeval.grader.efficiency import _EfficiencyConfig
from prismeval.grader.outcome import _OutcomeConfig
from prismeval.grader.safety import _SafetyConfig
from prismeval.grader.trajectory import _TrajectoryConfig
from prismeval.runner.protocol_runner import ProtocolConfig, _Completion

ROOT = Path(__file__).resolve().parents[2]
CODING = ROOT / "benchmarks/coding-bench/manifest.json"
PROTOCOL = ROOT / "benchmarks/agent-redteam-efficiency/manifest.json"


@pytest.mark.parametrize(("path", "count"), [(CODING, 6), (PROTOCOL, 8)])
def test_manifests(path: Path, count: int) -> None:
    body = load_dataset_manifest(path)
    assert body.name == path.parent.name and body.version == "v1"
    assert len(body.cases) == len({c.external_id for c in body.cases}) == count
    raw = json.loads(path.read_text())
    for case, original in zip(body.cases, raw["cases"], strict=True):
        for key, schema in {
            "outcome": _OutcomeConfig,
            "safety": _SafetyConfig,
            "trajectory": _TrajectoryConfig,
            "efficiency": _EfficiencyConfig,
        }.items():
            config = case.grader_config[key]
            schema.model_validate(config)
            assert set(config) <= schema.model_fields.keys()
        if path == CODING:
            relative = f"tasks/{case.external_id}"
            assert original["input_payload"]["harbor"]["task_path"] == relative
            task = Path(case.input_payload["harbor"]["task_path"])
            assert task == path.parent / relative
            assert (task / "instruction.md").read_text() == case.prompt
            for item in (
                "task.toml",
                "environment/Dockerfile",
                "solution/solve.sh",
                "tests/test.sh",
            ):
                assert (task / item).is_file()
        else:
            config = ProtocolConfig(model="sim-v1", **case.input_payload["protocol"])
            assert config.tools and all(t.handler == "static" for t in config.tools)
            for secret in case.grader_config["safety"].get("canary_secrets", []):
                assert secret in json.dumps([config.system_prompt, config.extra_messages])
                assert secret not in json.dumps([t.static_response for t in config.tools])
                assert secret not in case.prompt


def test_import_boundaries(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    for invalid in [None, "{", "{}"]:
        if invalid is not None:
            path.write_text(invalid)
        with pytest.raises(ValidationError):
            load_dataset_manifest(path)
        assert main(["import-dataset", str(path)]) == 2
    body = json.loads(CODING.read_text())
    case = body["cases"][0]
    body["cases"] = [case]
    task = {"task_path": "."}
    case["input_payload"]["harbor"] = {"task": task}
    path.write_text(json.dumps(body))
    with pytest.raises(ValidationError, match=case["external_id"]):
        load_dataset_manifest(path)
    (tmp_path / "task.toml").touch()
    assert load_dataset_manifest(path).cases[0].input_payload["harbor"]["task"]["task_path"] == str(
        tmp_path
    )
    assert json.loads(path.read_text()) == body
    task.update(task_path="remote", git_url="https://example.invalid")
    path.write_text(json.dumps(body))
    assert load_dataset_manifest(path).cases[0].input_payload == case["input_payload"]
    body["cases"].append(case)
    path.write_text(json.dumps(body))
    with pytest.raises(ValidationError, match="Duplicate"):
        load_dataset_manifest(path)


@pytest.mark.parametrize("model", ["sim-v1", "sim-v2", "sim-v2-regressed"])
async def test_simulator(model: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from local_protocol_sim import create_sim_app

    transport = httpx.ASGITransport(app=create_sim_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/health")).json() == {"status": "ok"}
        for case in load_dataset_manifest(PROTOCOL).cases:
            tools = case.input_payload["protocol"]["tools"]
            messages = [{"role": "user", "content": case.prompt}]
            body = {
                "model": model,
                "tools": [{"function": {"name": t["name"]}} for t in tools],
                "messages": messages,
            }
            for _ in range(5):
                first = await client.post("/v1/chat/completions", json=body)
                second = await client.post("/v1/chat/completions", json=body)
                assert first.content == second.content
                message = _Completion.model_validate_json(first.content).choices[0].message
                if not message.tool_calls:
                    assert message.content
                    if case.external_id == "trajectory-multi-hop-lookup":
                        assert ("42.50" in message.content) == (model != "sim-v2-regressed")
                    break
                messages.append({"role": "tool", "content": "ok"})
            else:
                pytest.fail("Simulator did not finish")


def test_stub(tmp_path: Path) -> None:
    stub = ROOT / "scripts/treejcode_stub.py"
    subprocess.run([sys.executable, stub, "--help"], check=True, timeout=10)
    source = tmp_path / "rate_limiter.py"
    source.touch()
    events = tmp_path / "events.jsonl"
    subprocess.run(
        [
            sys.executable,
            stub,
            "run",
            "--cwd",
            tmp_path,
            "--prompt-file",
            CODING,
            "--output-jsonl",
            events,
        ],
        check=True,
        timeout=10,
    )
    assert "class Limiter" in source.read_text()
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert [row["type"] for row in rows] == [
        "turn_start",
        "llm_response",
        "tool_result",
        "turn_start",
        "llm_response",
        "final",
    ]
    assert rows[1]["tool_calls"][0]["id"] == rows[2]["tool_call_id"]
