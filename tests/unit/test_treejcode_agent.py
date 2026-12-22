from __future__ import annotations

import json
import shlex
import sys
import tarfile
import warnings
from pathlib import Path
from typing import Any

import pytest

from prismeval.runner import treejcode_agent


class FakeEnvironment:
    def __init__(
        self,
        *,
        events: list[dict[str, Any]] | None = None,
        exit_code: int = 0,
        mounted: bool = False,
        raw_suffix: str = "",
    ) -> None:
        self.events = events
        self.exit_code = exit_code
        self.mounted = mounted
        self.raw_suffix = raw_suffix
        self.commands: list[tuple[list[str], dict[str, Any]]] = []
        self.uploads: dict[str, bytes] = {}
        self.downloads: list[str] = []
        self.mounted_paths: dict[str, Path] = {}

    async def exec(self, command: str, **kwargs: Any) -> treejcode_agent.ExecResult:
        args = shlex.split(command)
        self.commands.append((args, kwargs))
        if "--output-jsonl" in args:
            if self.mounted:
                self._write_events(self.mounted_paths[args[args.index("--output-jsonl") + 1]])
            return treejcode_agent.ExecResult(
                return_code=self.exit_code, stdout="agent stdout", stderr="agent stderr"
            )
        if command == "false":
            return treejcode_agent.ExecResult(return_code=1)
        return treejcode_agent.ExecResult(return_code=0)

    def is_path_mounted(self, path: str, host_path: Path) -> bool:
        if self.mounted:
            self.mounted_paths[path] = host_path
        return self.mounted

    async def upload_file(self, source_path: Path, target_path: str) -> None:
        self.uploads[target_path] = source_path.read_bytes()

    async def download_file(self, source_path: str, target_path: Path) -> None:
        self.downloads.append(source_path)
        self._write_events(target_path)

    def _write_events(self, path: Path) -> None:
        if self.events is None:
            raise FileNotFoundError(path)
        path.write_text(
            "".join(json.dumps(event) + "\n" for event in self.events) + self.raw_suffix,
            encoding="utf-8",
        )


def test_declares_atif_capability_without_using_legacy_flags(tmp_path: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        agent = treejcode_agent.TreeJCodeHarborAgent(tmp_path, agent_version="1.2.3")
    assert agent.capabilities.atif
    assert agent.name() == "treejcode"
    assert agent.version() == "1.2.3"


async def test_setup_uploads_cli_and_runs_install_script(tmp_path: Path) -> None:
    script = tmp_path / "tool.sh"
    script.write_bytes(b"#!/bin/sh\n")
    env = FakeEnvironment()
    agent = treejcode_agent.TreeJCodeHarborAgent(
        tmp_path,
        upload_cli_path=str(script),
        target_cli_path="/usr/local/bin/a cli",
        install_script="echo setup",
    )
    await agent.setup(env)
    assert env.uploads == {"/usr/local/bin/a cli": b"#!/bin/sh\n"}
    chmod, install = env.commands
    assert chmod[0][-1] == "/usr/local/bin/a cli"
    assert chmod[1]["user"] == "root"
    assert install[0] == ["echo", "setup"]


async def test_failed_install_raises(tmp_path: Path) -> None:
    agent = treejcode_agent.TreeJCodeHarborAgent(tmp_path, install_script="false")
    with pytest.raises(RuntimeError, match="install"):
        await agent.setup(FakeEnvironment())


async def test_run_transfers_files_and_archives_valid_trajectory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "harbor.llms.litellm_config", None)
    usage = {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 25, "cost_usd": 0.01}
    events = [
        {"type": "turn_start", "turn": 1, "timestamp": "2026-12-11T01:00:00Z"},
        {
            "type": "llm_response",
            "turn": 1,
            "model": "gpt-4o-mini",
            "message": "Checking",
            "reasoning": "Inspect input",
            "tool_calls": [{"id": "call_1", "name": "inspect", "arguments": {"path": "/data"}}],
            "usage": usage,
            "timestamp": "2026-12-11T01:00:01Z",
        },
        {
            "type": "tool_result",
            "turn": 1,
            "tool_call_id": "call_1",
            "content": "read failed",
            "tool_name": "inspect",
            "is_error": True,
        },
        {"type": "compact_event", "turn": 1, "details": {"before": 123}},
        {"type": "llm_response", "turn": 2, "message": "No further tools", "usage": usage},
        {"type": "final", "message": "Done", "usage": {"input_tokens": 200, "output_tokens": 20}},
    ]
    env = FakeEnvironment(events=events)
    agent = treejcode_agent.TreeJCodeHarborAgent(
        tmp_path,
        model_name="gpt-4o-mini",
        extra_env={"TREEJCODE_CONFIG": "config"},
        workspace_dir="/workspace with spaces",
        extra_args=["--label", "value; echo literal"],
        command_timeout_sec=25,
    )
    context = treejcode_agent.AgentContext(metadata={"source": "fixture"})
    prompt = "First line\n$(echo literal); 'second line'"
    await agent.run(prompt, env, context)

    assert (tmp_path / "prompt.txt").read_text(encoding="utf-8") == prompt
    assert env.uploads == {"/logs/agent/prompt.txt": prompt.encode()}
    assert env.downloads == ["/logs/agent/events.jsonl"]
    args, options = env.commands[-1]
    assert args == [
        "treejcode",
        "run",
        "--prompt-file",
        "/logs/agent/prompt.txt",
        "--output-jsonl",
        "/logs/agent/events.jsonl",
        "--cwd",
        "/workspace with spaces",
        "--model",
        "gpt-4o-mini",
        "--label",
        "value; echo literal",
    ]
    assert options["timeout_sec"] == 25
    assert options["env"] == {"TREEJCODE_CONFIG": "config", "TREEJCODE_MODEL": "gpt-4o-mini"}

    trajectory = treejcode_agent.Trajectory.model_validate_json(
        (tmp_path / "trajectory.json").read_text(encoding="utf-8")
    )
    assert trajectory.schema_version == "ATIF-v1.8"
    assert [step.step_id for step in trajectory.steps] == [1, 2, 3, 4]
    user, inspected, second_turn, final = trajectory.steps
    assert user.source == "user" and user.message == prompt
    assert inspected.tool_calls[0].arguments == {"path": "/data"}
    observation = inspected.observation.results[0]
    assert observation.source_call_id == "call_1" and observation.content == "read failed"
    assert inspected.metrics.cached_tokens == 25
    assert second_turn.metrics.prompt_tokens == 100
    assert final.message == "Done"
    assert trajectory.extra["events"] == [events[3]]
    assert trajectory.final_metrics.total_steps == 4
    assert context.n_input_tokens == 200
    assert context.n_output_tokens == 20
    assert context.n_cache_tokens == 50
    assert context.cost_usd == pytest.approx(0.02)
    assert context.metadata["source"] == "fixture"


async def test_mounted_paths_and_command_template(tmp_path: Path) -> None:
    env = FakeEnvironment(events=[{"type": "final", "message": "Done"}], mounted=True)
    agent = treejcode_agent.TreeJCodeHarborAgent(
        tmp_path,
        upload_cli_path="/host/build/cli",
        target_cli_path="/usr/local/bin/a cli",
        command_template="{cli_binary} --prompt-file {prompt_file} --output-jsonl {output_jsonl}",
    )
    await agent.run("Prompt", env, treejcode_agent.AgentContext())
    assert env.uploads == {}
    assert env.downloads == []
    assert env.commands[-1][0] == [
        "/usr/local/bin/a cli",
        "--prompt-file",
        "/logs/agent/prompt.txt",
        "--output-jsonl",
        "/logs/agent/events.jsonl",
    ]
    assert (tmp_path / "trajectory.json").is_file()


async def test_nonzero_exit_preserves_partial_trajectory_and_logs(tmp_path: Path) -> None:
    env = FakeEnvironment(
        events=[
            {
                "type": "llm_response",
                "turn": 1,
                "message": "Partial",
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 2,
                },
            }
        ],
        exit_code=7,
        raw_suffix='{"type":"llm_resp',
    )
    context = treejcode_agent.AgentContext()
    with pytest.raises(treejcode_agent.NonZeroAgentExitCodeError, match="7"):
        await treejcode_agent.TreeJCodeHarborAgent(tmp_path).run("Prompt", env, context)
    trajectory = treejcode_agent.Trajectory.model_validate_json(
        (tmp_path / "trajectory.json").read_text(encoding="utf-8")
    )
    assert trajectory.steps[-1].message == "Partial"
    assert context.n_input_tokens == 10 and context.n_output_tokens == 2
    assert (tmp_path / "treejcode-stdout.txt").read_text(encoding="utf-8") == "agent stdout"
    assert (tmp_path / "treejcode-stderr.txt").read_text(encoding="utf-8") == "agent stderr"


async def test_missing_events_do_not_hide_cli_exit_code(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    env = FakeEnvironment(exit_code=8)
    with pytest.raises(treejcode_agent.NonZeroAgentExitCodeError, match="8"):
        await treejcode_agent.TreeJCodeHarborAgent(tmp_path).run(
            "Prompt", env, treejcode_agent.AgentContext()
        )
    assert "events.jsonl" in caplog.text


async def test_offline_setup_and_cleanup(tmp_path: Path) -> None:
    package = tmp_path / "bundle.tar.gz"
    agent = treejcode_agent.TreeJCodeHarborAgent(
        tmp_path, upload_bundle_path=str(package), python_bin="python3.12"
    )
    env = FakeEnvironment()
    with pytest.raises(FileNotFoundError):
        await agent.setup(env)
    package.write_bytes(b"test archive")
    await agent.setup(env)
    assert env.uploads == {"/tmp/treejcode-bundle.tar.gz": b"test archive"}
    commands = [args for args, _ in env.commands]
    assert commands[0][:2] == ["tar", "-xzf"] or commands[0][0] == "mkdir"
    assert [
        "python3.12",
        "-m",
        "pip",
        "install",
        "--no-index",
        "--find-links",
        "/tmp/treejcode-wheels",
        "--no-deps",
        "/tmp/treejcode-wheels/*.whl",
    ] in commands
    assert commands[-1][:2] == ["rm", "-rf"]
    assert all(options["timeout_sec"] for _, options in env.commands)


@pytest.mark.parametrize("key", ["cache_write_tokens", "cache_creation_input_tokens"])
def test_atif_precise_metrics(key: str) -> None:
    trajectory = treejcode_agent.build_atif_trajectory(
        "fix",
        [
            {
                "type": "llm_response",
                "latency_ms": 200,
                "usage": {key: 42},
                "tool_calls": [{"id": "a", "name": "inspect", "arguments": {}}],
            },
            {"type": "tool_result", "tool_call_id": "a", "latency_ms": 12, "content": "ok"},
            {"type": "llm_response", "message": "done"},
        ],
    )
    step = trajectory.steps[1]
    assert step.extra == {"latency_ms": 200}
    assert step.metrics.extra["cache_write_tokens"] == 42
    assert step.observation.results[0].extra == {"latency_ms": 12, "is_error": False}
    assert trajectory.steps[2].extra is None


async def test_runtime_install(tmp_path: Path) -> None:
    package = tmp_path / "bundle.tar.gz"
    manifest = tmp_path / "bundle-manifest.json"
    manifest.write_text('{"has_runtime":true}')
    with tarfile.open(package, "w:gz") as bundle:
        bundle.add(manifest, arcname=manifest.name)
    env = FakeEnvironment()
    agent = treejcode_agent.TreeJCodeHarborAgent(tmp_path, upload_bundle_path=str(package))
    await agent.setup(env)
    commands = [args for args, _ in env.commands]
    runtime = "/opt/treejcode-runtime"
    assert commands[2:4] == [
        ["rm", "-rf", "--", runtime],
        ["mv", "/tmp/treejcode-wheels/runtime", runtime],
    ]
    assert commands[4] == [
        runtime + "/bin/python3",
        "-m",
        "pip",
        "install",
        "--break-system-packages",
        "--no-index",
        "--find-links",
        "/tmp/treejcode-wheels",
        "--no-deps",
        "/tmp/treejcode-wheels/*.whl",
    ]
    assert commands[5:7] == [
        ["mkdir", "-p", "--", "/usr/local/bin"],
        ["ln", "-sf", "--", runtime + "/bin/treejcode", "/usr/local/bin/treejcode"],
    ]
    assert commands[-1][-2:] == ["/tmp/treejcode-bundle.tar.gz", "/tmp/treejcode-wheels"]
    assert all(opts["user"] == "root" and "env" not in opts for _, opts in env.commands)


def test_runtime_detection_without_manifest_and_explicit_false(tmp_path: Path) -> None:
    package = tmp_path / "runtime.tar"
    with tarfile.open(package, "w") as bundle:
        bundle.addfile(tarfile.TarInfo("runtime/bin/python3.12"))
    assert treejcode_agent._bundle_has_runtime(package)
    manifest = tmp_path / "bundle-manifest.json"
    manifest.write_text('{"has_runtime": false}')
    with tarfile.open(package, "a") as bundle:
        bundle.add(manifest, arcname=manifest.name)
    assert not treejcode_agent._bundle_has_runtime(package)


class TestbedEnvironment(FakeEnvironment):
    __test__ = False

    async def exec(self, command: str, **kwargs: Any) -> treejcode_agent.ExecResult:
        result = await super().exec(command, **kwargs)
        if command == "pwd":
            result.stdout = "welcome\n/testbed\n"
        elif command.startswith("sh -c"):
            result.stdout = "/usr/local/bin:/usr/bin"
        return result


async def test_auto_workspace_and_conda(tmp_path: Path) -> None:
    env = TestbedEnvironment(events=[])
    agent = treejcode_agent.TreeJCodeHarborAgent(tmp_path)
    await agent.run("prompt", env, treejcode_agent.AgentContext())
    args, options = env.commands[-1]
    assert args[args.index("--cwd") + 1] == "/testbed"
    assert options["env"] == {
        "PATH": "/opt/miniconda3/envs/testbed/bin:/usr/local/bin:/usr/bin",
        "CONDA_DEFAULT_ENV": "testbed",
    }
    assert "PATH" not in agent.extra_env
    assert await agent._resolve_workspace_dir(FakeEnvironment()) == "/workspace"


@pytest.mark.parametrize("directory,extra", [(None, {}), ("/env/bin", {"PATH": "/custom"})])
async def test_skip_probes(tmp_path: Path, directory: str | None, extra: dict[str, str]) -> None:
    env = TestbedEnvironment(events=[])
    agent = treejcode_agent.TreeJCodeHarborAgent(
        tmp_path, workspace_dir="/app", extra_env=extra, conda_env_bin=directory
    )
    await agent.run("prompt", env, treejcode_agent.AgentContext())
    assert [args[0] for args, _ in env.commands] == ["mkdir", "treejcode"]
    assert env.commands[-1][1]["env"] == extra


async def test_atif_security_and_finish_metadata(tmp_path: Path) -> None:
    signals = {
        "blocked_by_security": True,
        "security_layer": "blacklist",
        "error_kind": "tool_arg_error",
    }
    events = [
        {
            "type": "llm_response",
            "tool_calls": [
                {"id": "x", "name": "Bash", "arguments": {}},
                {"id": "y", "name": "ReadFile", "arguments": {}},
            ],
        },
        {"type": "tool_result", "tool_call_id": "x", "is_error": True, **signals},
        {
            "type": "tool_result",
            "tool_call_id": "y",
            "blocked_by_security": False,
            "security_layer": "",
            "error_kind": None,
        },
        {"type": "final", "finish_reason": "max_iterations"},
    ]
    agent = treejcode_agent.TreeJCodeHarborAgent(tmp_path)
    context = treejcode_agent.AgentContext()
    await agent.run("fix", FakeEnvironment(events=events), context)
    trajectory = json.loads((tmp_path / "trajectory.json").read_text())
    first, second = trajectory["steps"][1]["observation"]["results"]
    assert first["extra"] == {"is_error": True, **signals}
    assert second["extra"] == {"is_error": False}
    assert (
        trajectory["steps"][-1]["extra"]
        == trajectory["extra"]
        == {"finish_reason": "max_iterations"}
    )
    assert context.metadata["finish_reason"] == "max_iterations"
    assert context.metadata["max_turns_exceeded"] is True
    assert treejcode_agent.build_atif_trajectory("fix", [{"type": "final"}]).steps[-1].extra is None


@pytest.mark.parametrize("final", [False, True])
def test_atif_session_usage_includes_compaction_once(final: bool) -> None:
    calls = [
        {"type": "llm_response", "usage": {"input_tokens": 250, "output_tokens": 20}},
        {
            "type": "compact_event",
            "usage": {
                "input_tokens": 300,
                "output_tokens": 10,
                "cache_creation_input_tokens": "5",
            },
        },
    ]
    if final:
        calls.append(
            {
                "type": "final",
                "usage": {
                    "input_tokens": 550,
                    "output_tokens": 30,
                    "cache_write_tokens": 5,
                },
            }
        )
    totals = treejcode_agent.build_atif_trajectory("task", calls).final_metrics
    assert (totals.total_prompt_tokens, totals.total_completion_tokens) == (550, 30)
    assert totals.extra["cache_write_tokens"] == 5
