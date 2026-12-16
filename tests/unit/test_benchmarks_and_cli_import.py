from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from prismeval.cli import load_dataset_manifest, main
from prismeval.errors import ValidationError
from prismeval.grader.efficiency import _EfficiencyConfig
from prismeval.grader.outcome import _OutcomeConfig
from prismeval.grader.safety import _SafetyConfig
from prismeval.grader.trajectory import _TrajectoryConfig

ROOT = Path(__file__).resolve().parents[2]
CODING = ROOT / "benchmarks/coding-bench/manifest.json"


def test_coding_manifest() -> None:
    path = CODING
    body = load_dataset_manifest(path)
    assert body.name == path.parent.name and body.version == "v1"
    assert len(body.cases) == len({c.external_id for c in body.cases}) == 6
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


def test_stub(tmp_path: Path) -> None:
    stub = ROOT / "tests/fixtures/treejcode_stub.py"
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


def test_experiment_requires_two_real_configs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from run_ab_experiment import parse_args

    with pytest.raises(SystemExit):
        parse_args([])


def test_bundle_excludes_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from build_treejcode_bundle import engine_dependencies

    assert engine_dependencies(
        ["httpx>=0.28", "pydantic", "textual", "rich", "markdown-it-py", "python-dotenv", "pyyaml"]
    ) == ["httpx>=0.28", "pydantic", "python-dotenv", "pyyaml"]
