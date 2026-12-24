from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from prismeval.errors import (
    ExecutionTimeoutError,
    FatalExecutionError,
    RetryableExecutionError,
)
from prismeval.runner import harbor_runner
from prismeval.runner.base import TrialExecutionRequest
from prismeval.runner.harbor_runner import HarborRunner, matches_harbor_compose_project
from prismeval.storage.local import LocalArtifactStore


class FakeResult:
    step_results = None

    def __init__(
        self, error: str | None = None, *, reward: float | None = 1, message: str = "Agent error"
    ) -> None:
        self.exception_info = (
            SimpleNamespace(exception_type=error, exception_message=message) if error else None
        )
        self.verifier_result = (
            SimpleNamespace(rewards={"reward": reward}) if reward is not None else None
        )
        self.reward_valid = reward is not None

    def compute_token_cost_totals(self) -> tuple[int, int, int, float]:
        return (20, 5, 10, 0.001)

    def model_dump(self, *, mode: str) -> dict[str, Any]:
        assert mode == "json"
        return {"reward_valid": self.reward_valid}


class FakeTrial:
    def __init__(
        self,
        config: Any,
        *,
        result: FakeResult | None = None,
        has_steps: bool = False,
        cancel: bool = False,
    ) -> None:
        self.path = config.trials_dir / config.trial_name
        self.task = SimpleNamespace(has_steps=has_steps)
        self.result = result if result is not None else FakeResult()
        self.agent_environment = self
        self.hook: Callable[[Any], Awaitable[None]] | None = None
        self.ran = False
        self.closed = False
        self.cancel = cancel

    def add_hook(self, event: Any, hook: Callable[[Any], Awaitable[None]]) -> None:
        assert event.name == "AGENT_END"
        self.hook = hook

    def _close_logger_handler(self) -> None:
        self.closed = True

    async def exec(self, command: str, *, timeout_sec: int) -> SimpleNamespace:
        assert "git diff HEAD" in command
        assert "git ls-files --others --exclude-standard -z" in command
        assert timeout_sec == 15
        return SimpleNamespace(return_code=0, stdout="diff --git a/answer b/answer\n")

    async def run(self) -> FakeResult:
        self.ran = True
        (self.path / "agent").mkdir(parents=True)
        (self.path / "verifier").mkdir()
        (self.path / "agent" / "trajectory.json").write_text(
            json.dumps(
                {
                    "steps": [{"source": "user"}, {"source": "agent"}, {"source": "agent"}],
                    "final_metrics": {"total_steps": 3},
                }
            )
        )
        (self.path / "agent" / "events.jsonl").write_bytes(b'{"type":"final"}\n')
        (self.path / "verifier" / "test-stdout.txt").write_text("passed")
        if self.hook is not None:
            await self.hook(None)
        if self.cancel:
            raise asyncio.CancelledError
        return self.result


@pytest.fixture
def execution_request(tmp_path: Path) -> TrialExecutionRequest:
    task_path = tmp_path / "task"
    task_path.mkdir()
    return TrialExecutionRequest(
        run_id=uuid4(),
        trial_id=uuid4(),
        case_id=uuid4(),
        case_external_id="calculator",
        sample_index=0,
        attempt=1,
        prompt="Fix it",
        agent_name="treejcode",
        agent_version="v3",
        agent_config={
            "harbor": {
                "agent_env": {"API_KEY": "trusted"},
                "environment": {"override_cpus": 1},
            }
        },
        input_payload={
            "harbor": {
                "task_path": str(task_path),
                "environment": {"override_cpus": 2},
                "agent_env": {"API_KEY": "case-value"},
                "agent_import_path": "case:Override",
                "agent": {"base_url": "https://example.invalid/"},
            }
        },
        artifact_prefix="trial",
        timeout_seconds=60,
    )


async def test_archives_single_trial_and_routes_treejcode(
    tmp_path: Path, execution_request: TrialExecutionRequest
) -> None:
    work_dir = tmp_path / "work"
    store = LocalArtifactStore(tmp_path / "artifacts")

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        assert trial_id == execution_request.trial_id
        assert config.trial_name == f"pe-{trial_id.hex[:16]}-a1"
        assert config.task.path == Path(execution_request.input_payload["harbor"]["task_path"])
        assert config.agent.import_path == "prismeval.runner.treejcode_agent:TreeJCodeHarborAgent"
        assert config.agent.kwargs["agent_version"] == "v3"
        assert config.agent.env == {"API_KEY": "trusted"}
        assert config.agent.base_url is None
        assert config.agent.override_timeout_sec == 60.0
        assert config.environment.override_cpus == 2
        assert config.environment.type.value == "docker"
        assert config.environment.delete
        runtime = await store.get_json("trial/attempt_1/harbor_runtime.json")
        assert runtime["work_dir"] == str(config.trials_dir)
        assert runtime["compose_project"] == f"{config.trial_name}__env"
        return FakeTrial(config)

    runner = HarborRunner(work_dir=work_dir, trial_factory=factory)
    assert runner.requires_sandbox
    result = await runner.run(execution_request, store)
    assert result.exit_code == 0
    assert result.input_tokens == 20
    assert result.cache_read_tokens == 5
    assert result.output_tokens == 10
    assert result.cost_usd == Decimal("0.001")
    assert result.turn_count == 2
    execution = await store.get_json("trial/attempt_1/execution.json")
    assert execution["verifier"]["primary_reward"] == 1.0
    assert execution["verifier"]["reward_valid"]
    assert execution["verifier"]["stdout"] == "passed"
    assert execution["artifact_refs"] == result.metadata["artifact_refs"]
    assert set(execution["artifact_refs"]) == {
        "atif",
        "verifier",
        "patch",
        "events",
        "harbor_result",
    }
    assert (await store.get_json("trial/attempt_1/atif.json"))["final_metrics"] == {
        "total_steps": 3
    }
    assert await store.get_json("trial/attempt_1/verifier.json") == execution["verifier"]
    assert await store.get_json("trial/attempt_1/harbor_result.json") == {"reward_valid": True}
    assert (await store.get_bytes("trial/attempt_1/patch.diff")).startswith(b"diff --git")
    assert (await store.get_bytes("trial/attempt_1/events.jsonl")) == b'{"type":"final"}\n'
    assert not list(work_dir.iterdir())


@pytest.mark.parametrize(
    "task",
    [
        {},
        {"task_path": "/missing/prismeval/day3"},
        {"task_name": "org/task", "task_path": "task"},
        {"git_url": "https://example.invalid/repo"},
        {"task_path": "/absolute/task", "git_url": "https://example.invalid/repo"},
        {"task_path": "task", "git_commit_id": "abc"},
        {"task_path": "task", "task_ref": "v1"},
    ],
)
async def test_rejects_invalid_task_sources(
    tmp_path: Path, execution_request: TrialExecutionRequest, task: dict[str, Any]
) -> None:
    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        pytest.fail("Invalid task config reached Harbor")

    execution_request.input_payload["harbor"] = task
    runner = HarborRunner(work_dir=tmp_path / "work", trial_factory=factory)
    with pytest.raises(FatalExecutionError):
        await runner.run(execution_request, LocalArtifactStore(tmp_path / "artifacts"))


@pytest.mark.parametrize(
    "task, expected",
    [
        (
            {
                "task_path": "remote/nonexistent",
                "git_url": "https://example.invalid/repo",
                "git_commit_id": "abc",
            },
            {
                "path": Path("remote/nonexistent"),
                "git_url": "https://example.invalid/repo",
                "git_commit_id": "abc",
            },
        ),
        ({"task_name": "org/task", "task_ref": "v1"}, {"name": "org/task", "ref": "v1"}),
    ],
)
async def test_forwards_remote_sources_without_local_check(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    task: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        for key, value in expected.items():
            assert getattr(config.task, key) == value
        return FakeTrial(config)

    execution_request.input_payload["harbor"] = task
    runner = HarborRunner(work_dir=tmp_path / "work", trial_factory=factory)
    await runner.run(execution_request, LocalArtifactStore(tmp_path / "artifacts"))


async def test_rejects_treejcode_base_url(
    tmp_path: Path, execution_request: TrialExecutionRequest
) -> None:
    execution_request.agent_config["harbor"]["base_url"] = "https://example.invalid/"
    runner = HarborRunner(work_dir=tmp_path / "work")
    with pytest.raises(FatalExecutionError, match="TreeJCode.*base_url"):
        await runner.run(execution_request, LocalArtifactStore(tmp_path / "artifacts"))


async def test_refuses_multistep_before_startup(
    tmp_path: Path, execution_request: TrialExecutionRequest
) -> None:
    work_dir = tmp_path / "work"
    trials = []

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        trial = FakeTrial(config, has_steps=True)
        trials.append(trial)
        return trial

    runner = HarborRunner(work_dir=work_dir, trial_factory=factory)
    with pytest.raises(FatalExecutionError, match="Multi-step Harbor tasks are not supported"):
        await runner.run(execution_request, LocalArtifactStore(tmp_path / "artifacts"))
    [trial] = trials
    assert trial.closed
    assert not trial.ran
    assert not list(work_dir.iterdir())


@pytest.mark.parametrize(
    "error, reward, expected",
    [
        ("AgentTimeoutError", None, ExecutionTimeoutError),
        ("VerifierTimeoutError", None, ExecutionTimeoutError),
        ("EnvironmentStartTimeoutError", None, ExecutionTimeoutError),
        ("AgentSetupTimeoutError", None, ExecutionTimeoutError),
        ("ApiRateLimitError", None, RetryableExecutionError),
        ("ApiOverloadedError", None, RetryableExecutionError),
        ("AgentAuthenticationError", None, FatalExecutionError),
        ("NonZeroAgentExitCodeError", 0.0, None),
        ("NonZeroAgentExitCodeError", None, FatalExecutionError),
    ],
)
async def test_classifies_after_archiving(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    error: str,
    reward: float | None,
    expected: type[Exception] | None,
) -> None:
    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        return FakeTrial(config, result=FakeResult(error, reward=reward))

    work_dir = tmp_path / "work"
    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(work_dir=work_dir, trial_factory=factory)
    if expected is None:
        result = await runner.run(execution_request, store)
        assert result.exit_code == 1
        assert result.metadata["primary_reward"] == 0.0
    else:
        with pytest.raises(expected):
            await runner.run(execution_request, store)
    execution = await store.get_json("trial/attempt_1/execution.json")
    assert execution["error_type"] == error
    assert execution["exit_code"] == 1
    assert await store.exists("trial/attempt_1/harbor_result.json")
    assert not list(work_dir.iterdir())


def _write_harbor_task(path: Path, configuration: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "task.toml").write_text('schema_version = "1.4"\n' + configuration)
    (path / "instruction.md").write_text("Fix the calculator")
    (path / "environment").mkdir()
    (path / "tests").mkdir()
    (path / "tests" / "test.sh").write_text("#!/bin/sh\n")
    (path / "tests" / "test.bat").write_text("@exit /b 0\n")


@pytest.mark.parametrize(
    "configuration, expected_error",
    [
        ('[[steps]]\nname = "prepare"\n', "Multi-step Harbor tasks are not supported"),
        ('[environment]\nos = "windows"\n', "Linux"),
    ],
)
async def test_rejects_unsupported_tasks_before_trial_create(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    monkeypatch: pytest.MonkeyPatch,
    configuration: str,
    expected_error: str,
) -> None:
    task_dir = Path(execution_request.input_payload["harbor"]["task_path"])
    _write_harbor_task(task_dir, configuration)
    step = task_dir / "steps" / "prepare"
    step.mkdir(parents=True)
    (step / "instruction.md").write_text("Prepare the calculator")

    async def create(config: Any, *, trial_id: UUID) -> FakeTrial:
        pytest.fail("Unsafe task reached Trial.create()")

    monkeypatch.setattr(harbor_runner.Trial, "create", create)
    runner = HarborRunner(work_dir=tmp_path / "work")
    with pytest.raises(FatalExecutionError, match=expected_error):
        await runner.run(execution_request, LocalArtifactStore(tmp_path / "artifacts"))


@pytest.mark.parametrize(
    "endpoint, hosts",
    [(None, []), ("https://model.example:8443/v1?key=private", ["model.example"])],
)
async def test_isolates_trial_network(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str | None,
    hosts: list[str],
) -> None:
    task_dir = Path(execution_request.input_payload["harbor"]["task_path"])
    _write_harbor_task(
        task_dir,
        '[agent]\nnetwork_mode="allowlist"\nallowed_hosts=["other.example"]\n[verifier]\nnetwork_mode="public"\n[verifier.environment]\nnetwork_mode="public"\n',
    )
    original = (task_dir / "task.toml").read_bytes()
    if endpoint:
        monkeypatch.setenv("TREEJCODE_BASE_URL", endpoint)
        execution_request.agent_config["harbor"]["agent"] = {
            "env_from_host": ["TREEJCODE_BASE_URL"]
        }

    async def create(config: Any, *, trial_id: UUID) -> FakeTrial:
        assert config.task.path != task_dir
        task = harbor_runner.Task(config.task.path)
        for section in (
            task.config.environment,
            task.config.agent,
            task.config.verifier,
            task.config.verifier.environment,
        ):
            assert section.network_mode.value == "no-network"
            assert not section.allowed_hosts
        assert config.agent.extra_allowed_hosts == hosts
        assert "private" not in task.paths.config_path.read_text()
        assert trial_id == execution_request.trial_id
        return FakeTrial(config)

    monkeypatch.setattr(harbor_runner.Trial, "create", create)
    runner = HarborRunner(work_dir=tmp_path / "work")
    result = await runner.run(execution_request, LocalArtifactStore(tmp_path / "artifacts"))
    assert (task_dir / "task.toml").read_bytes() == original
    assert result.exit_code == 0


@pytest.mark.parametrize(
    "remote, commit, digest, expected_source",
    [
        (
            {"git_url": "https://user:secret@example.invalid/repo", "task_path": "benchmarks/task"},
            "1234",
            None,
            "git:benchmarks/task@1234",
        ),
        (
            {"task_name": "org/task", "task_ref": "latest"},
            None,
            "abc123",
            "package:org/task@sha256:abc123",
        ),
    ],
)
async def test_preflight_executes_the_same_resolved_remote_task(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    monkeypatch: pytest.MonkeyPatch,
    remote: dict[str, str],
    commit: str | None,
    digest: str | None,
    expected_source: str,
) -> None:
    paths = []
    execution_request.input_payload["harbor"] = remote

    async def download(
        self: Any, *, task_ids: list[Any], overwrite: bool, output_dir: Path, export: bool
    ) -> SimpleNamespace:
        [task_id] = task_ids
        assert export
        assert task_id.get_name().endswith("task")
        path = output_dir / "snapshot"
        paths.append(path)
        _write_harbor_task(path, "")
        return SimpleNamespace(
            results=[SimpleNamespace(path=path, resolved_git_commit_id=commit, content_hash=digest)]
        )

    async def create(config: Any, *, trial_id: UUID) -> FakeTrial:
        assert paths[0] != config.task.path
        assert (config.task.path / "instruction.md").read_text() == "Fix the calculator"
        assert harbor_runner.Task(config.task.path).config.agent.network_mode.value == "no-network"
        assert config.task.git_url is None
        assert config.task.name is None
        assert config.task.source == expected_source
        return FakeTrial(config)

    monkeypatch.setattr(harbor_runner.TaskClient, "download_tasks", download)
    monkeypatch.setattr(harbor_runner.Trial, "create", create)
    work_dir = tmp_path / "work"
    runner = HarborRunner(work_dir=work_dir)
    await runner.run(execution_request, LocalArtifactStore(tmp_path / "artifacts"))
    assert not list(work_dir.iterdir())


async def test_limits_hot_error_message_and_preserves_cold_detail(
    tmp_path: Path, execution_request: TrialExecutionRequest
) -> None:
    error_message = "\n   first line " + "a" * 600 + "\nfull command output"

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        return FakeTrial(
            config,
            result=FakeResult("AgentAuthenticationError", reward=None, message=error_message),
        )

    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(work_dir=tmp_path / "work", trial_factory=factory)
    with pytest.raises(FatalExecutionError) as exc:
        await runner.run(execution_request, store)
    assert "first line" in str(exc.value)
    assert len(str(exc.value)) < 400
    assert "full command output" not in str(exc.value)
    execution = await store.get_json("trial/attempt_1/execution.json")
    assert execution["error_message"] == error_message


async def test_archives_available_artifacts_when_run_cancels(
    tmp_path: Path, execution_request: TrialExecutionRequest
) -> None:
    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        return FakeTrial(config, result=FakeResult("CancelledError", reward=None), cancel=True)

    work_dir = tmp_path / "work"
    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(work_dir=work_dir, trial_factory=factory)
    with pytest.raises(asyncio.CancelledError):
        await runner.run(execution_request, store)
    assert await store.exists("trial/attempt_1/atif.json")
    assert (await store.get_json("trial/attempt_1/execution.json"))[
        "error_type"
    ] == "CancelledError"
    assert not list(work_dir.iterdir())


async def test_harbor_cleanup_cannot_swallow_worker_timeout(
    tmp_path: Path, execution_request: TrialExecutionRequest
) -> None:
    worker_deadline = asyncio.timeout(None)

    class TrialWithShieldedCleanup(FakeTrial):
        async def run(self) -> FakeResult:
            result = await super().run()
            worker_deadline.reschedule(asyncio.get_running_loop().time())
            with suppress(asyncio.CancelledError):
                await asyncio.Future()
            return result

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        return TrialWithShieldedCleanup(config)

    work_dir = tmp_path / "work"
    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(work_dir=work_dir, trial_factory=factory)
    with pytest.raises(TimeoutError):
        async with worker_deadline:
            await runner.run(execution_request, store)

    execution = await store.get_json("trial/attempt_1/execution.json")
    assert execution["error_type"] == "CancelledError"
    assert execution["exit_code"] == 1
    assert execution["verifier"]["primary_reward"] == 1.0
    assert not list(work_dir.iterdir())


async def test_attempt_cleanup_matches_exact_projects(
    tmp_path: Path, execution_request: TrialExecutionRequest
) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    trial_id = execution_request.trial_id
    name = f"pe-{trial_id.hex[:16]}-a"
    projects = [
        f"{name}1__env",
        f"{name}1__verifier__trial",
        f"{name}10__env",
        f"{name}10__verifier__trial",
        f"{name}2__env",
        "unrelated__env",
    ]
    matched: list[str] = []

    async def cleaner(matcher: Callable[[str], bool]) -> None:
        matched[:] = [project for project in projects if matcher(project)]

    for attempt in (1, 2, 10):
        (work_dir / f"{name}{attempt}").mkdir()
    (work_dir / "unrelated").mkdir()
    runner = HarborRunner(work_dir=work_dir, docker_cleaner=cleaner)
    assert matches_harbor_compose_project(projects[0], trial_id, 1)
    assert not matches_harbor_compose_project(projects[2], trial_id, 1)
    await runner.cleanup(trial_id, execution_request.artifact_prefix, attempt=1)
    assert matched == projects[:2]
    assert {path.name for path in work_dir.iterdir()} == {f"{name}2", f"{name}10", "unrelated"}
    await runner.cleanup(trial_id, execution_request.artifact_prefix)
    assert matched == projects[:-1]
    assert {path.name for path in work_dir.iterdir()} == {"unrelated"}


@pytest.mark.parametrize("name", ["bad-name", "bad", "9BAD", "MISSING", "EMPTY", "API_KEY"])
async def test_rejects_invalid_environment(
    execution_request: TrialExecutionRequest,
    tmp_path: Path,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MISSING", raising=False)
    monkeypatch.setenv("EMPTY", "")
    monkeypatch.setenv("API_KEY", "duplicate")
    execution_request.agent_config["harbor"]["agent"] = {"env_from_host": [name]}
    with pytest.raises(FatalExecutionError) as error:
        await harbor_runner._build_trial_config(execution_request, "trial", tmp_path)
    if name in {"MISSING", "EMPTY"}:
        assert str(error.value) == f"Missing required host environment variable: {name}"


async def test_host_env_kept_out_of_artifacts_and_exceptions(
    tmp_path: Path, execution_request: TrialExecutionRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "sensitive-secret-123"
    monkeypatch.setenv("MY_SETTING", secret)
    execution_request.agent_config = {
        "harbor": {"agent": {"env": {"MODE": "test"}, "env_from_host": ["MY_SETTING"]}}
    }

    class EchoResult(FakeResult):
        def model_dump(self, *, mode: str) -> dict[str, Any]:
            return {"config": {"agent": {"env": {"MY_SETTING": secret}}}, "message": secret}

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        assert config.agent.env == {"MODE": "test", "MY_SETTING": secret}
        return FakeTrial(config, result=EchoResult("AgentError", reward=None, message=secret))

    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(work_dir=tmp_path / "work", trial_factory=factory)
    with pytest.raises(FatalExecutionError) as error:
        await runner.run(execution_request, store)
    assert secret not in str(error.value)
    assert secret not in execution_request.model_dump_json()
    for key in ("harbor_result", "execution"):
        assert secret not in json.dumps(await store.get_json(f"trial/attempt_1/{key}.json"))


def test_plaintext_config_rejected_before_persistence() -> None:
    from prismeval.api.schemas.eval_run import EvalRunCreate
    from prismeval.errors import ValidationError

    with pytest.raises(ValidationError) as exc:
        EvalRunCreate(
            name="x",
            dataset_id=uuid4(),
            runner_type="harbor",
            agent_name="treejcode",
            agent_version="v1",
            agent_config={"harbor": {"agent": {"env": {"TREEJCODE_API_KEY": "secret-value"}}}},
        )
    assert "secret-value" not in str(exc.value)


async def test_secret_redacted_in_partial_outputs_and_debug_logs(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sensitive-echo-value"
    monkeypatch.setenv("TREEJCODE_API_KEY", secret)
    execution_request.agent_config = {"harbor": {"agent": {"env_from_host": ["TREEJCODE_API_KEY"]}}}

    class PartialTrial(FakeTrial):
        async def exec(self, command: str, *, timeout_sec: int) -> SimpleNamespace:
            raise RuntimeError(secret)

        async def run(self) -> FakeResult:
            result = await super().run()
            (self.path / "agent" / "events.jsonl").write_text(
                json.dumps({"type": "tool_result", "arguments": {secret: secret}})
            )
            (self.path / "agent" / "trajectory.json").write_text(
                json.dumps({"steps": [{"source": "agent", "message": secret}]})
            )
            (self.path / "verifier" / "test-stdout.txt").write_text(secret)
            return result

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        return PartialTrial(config)

    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(work_dir=tmp_path / "work", trial_factory=factory)
    with caplog.at_level("DEBUG", logger=harbor_runner.__name__):
        result = await runner.run(execution_request, store)
    assert secret not in caplog.text
    assert secret not in result.model_dump_json()
    for key in result.metadata["artifact_refs"].values():
        assert secret.encode() not in await store.get_bytes(key)


@pytest.mark.parametrize("from_agent", [True, False])
async def test_optional_host_env_and_finish_metadata(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    monkeypatch: pytest.MonkeyPatch,
    from_agent: bool,
) -> None:
    secret = "host-only-value"
    monkeypatch.setenv("OPTIONAL", secret)
    monkeypatch.setenv("EMPTY", "")
    monkeypatch.delenv("UNSET", raising=False)
    execution_request.agent_config = {
        "harbor": {"agent": {"optional_env_from_host": ["OPTIONAL", "EMPTY", "UNSET"]}}
    }
    store = LocalArtifactStore(tmp_path / "artifacts")
    metadata = {"finish_reason": "max_iterations"}

    class EchoTrial(FakeTrial):
        async def run(self) -> FakeResult:
            result = await super().run()
            if from_agent:
                result.agent_result = SimpleNamespace(metadata=metadata)
            data = {
                "extra": {} if from_agent else metadata,
                "steps": [{"source": "agent", "message": secret}],
            }
            (self.path / "agent/trajectory.json").write_text(json.dumps(data))
            return result

    class EchoResult(FakeResult):
        def model_dump(self, *, mode: str) -> dict[str, Any]:
            return {"message": secret}

    created = []

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        assert config.agent.env == {"OPTIONAL": secret}
        created.append(config)
        return EchoTrial(config, result=EchoResult())

    runner = HarborRunner(work_dir=tmp_path / "work", trial_factory=factory)
    result = await runner.run(execution_request, store)
    assert created[0].agent.env == {}
    execution = await store.get_json("trial/attempt_1/execution.json")
    assert result.metadata == execution["metadata"]
    assert result.metadata["finish_reason"] == "max_iterations"
    assert result.metadata["max_turns_exceeded"] is True
    assert secret not in result.model_dump_json()
    for key in ("atif", "execution", "harbor_result"):
        assert secret not in json.dumps(await store.get_json(f"trial/attempt_1/{key}.json"))


@pytest.mark.parametrize("name", ["bad-name", "1VAR", "STATIC", "REQUIRED"])
def test_optional_host_env_validation(name: str) -> None:
    with pytest.raises(FatalExecutionError, match="optional_env_from_host"):
        harbor_runner.HarborAgentSpec(
            env={"STATIC": "x"}, env_from_host=["REQUIRED"], optional_env_from_host=[name]
        )


async def test_non_secret_and_scalar_host_env_not_over_redacted(
    tmp_path: Path,
    execution_request: TrialExecutionRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "sk-live-secret-12345"
    base_url = "https://proxy.example.internal/v1"
    monkeypatch.setenv("TREEJCODE_API_KEY", secret)
    monkeypatch.setenv("TREEJCODE_BASE_URL", base_url)
    monkeypatch.setenv("TREEJCODE_PROVIDER", "deepseek")
    monkeypatch.setenv("TREEJCODE_MODEL", "deepseek-flash")
    monkeypatch.setenv("TREEJCODE_MAX_TOKENS", "16384")
    monkeypatch.setenv("TREEJCODE_THINKING_ENABLED", "false")
    monkeypatch.setenv("TREEJCODE_THINKING_BUDGET", "0")
    monkeypatch.setenv("CUSTOM_FLAG", "true")
    monkeypatch.setenv("SHORT_TAG", "dev")
    execution_request.agent_config = {
        "harbor": {
            "agent": {
                "env_from_host": [
                    "TREEJCODE_API_KEY",
                    "TREEJCODE_BASE_URL",
                    "TREEJCODE_PROVIDER",
                    "TREEJCODE_MODEL",
                ],
                "optional_env_from_host": [
                    "TREEJCODE_MAX_TOKENS",
                    "TREEJCODE_THINKING_ENABLED",
                    "TREEJCODE_THINKING_BUDGET",
                    "CUSTOM_FLAG",
                    "SHORT_TAG",
                ],
            }
        }
    }

    class VerifierEchoTrial(FakeTrial):
        async def run(self) -> FakeResult:
            result = await super().run()
            (self.path / "verifier" / "test-stdout.txt").write_text(
                '{"patch_exists": true, "resolved": false, "provider": "deepseek", '
                '"model": "deepseek-flash", "max_tokens": 16384, "budget": 0, '
                f'"env": "dev", "key": "{secret}", "url": "{base_url}"}}\n'
                "FAILED test_no_false_negatives\n"
            )
            (self.path / "agent" / "events.jsonl").write_text(
                json.dumps(
                    {
                        "type": "llm_response",
                        "model": "deepseek-flash",
                        "message": f"using {secret} at {base_url} false true",
                    }
                )
                + "\n"
            )
            return result

    created: list[Any] = []

    async def factory(config: Any, trial_id: UUID) -> FakeTrial:
        created.append(config)
        return VerifierEchoTrial(config)

    store = LocalArtifactStore(tmp_path / "artifacts")
    runner = HarborRunner(work_dir=tmp_path / "work", trial_factory=factory)
    await runner.run(execution_request, store)

    assert created[0].agent.env == {}
    verifier = await store.get_json("trial/attempt_1/verifier.json")
    stdout = verifier["stdout"]
    assert secret not in stdout and base_url not in stdout
    assert "[REDACTED]" in stdout
    for preserved in (
        '"patch_exists": true',
        '"resolved": false',
        '"provider": "deepseek"',
        '"model": "deepseek-flash"',
        '"max_tokens": 16384',
        '"budget": 0',
        '"env": "dev"',
        "test_no_false_negatives",
    ):
        assert preserved in stdout

    events_text = (await store.get_bytes("trial/attempt_1/events.jsonl")).decode("utf-8")
    assert secret not in events_text and base_url not in events_text
    assert '"model": "deepseek-flash"' in events_text
    assert "false true" in events_text


def test_capture_patch_includes_only_untracked_text_and_preserves_index(tmp_path: Path) -> None:
    import subprocess

    def run(*args: str) -> bytes:
        return subprocess.check_output(args, cwd=tmp_path, timeout=15)

    run("git", "init", "-q")
    tracked = tmp_path / "tracked"
    tracked.write_text("before\n")
    run("git", "add", "tracked")
    run(
        "git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"
    )
    tracked.write_text("after\n")
    (tmp_path / ".gitignore").write_text("ignore-me\n")
    (tmp_path / "ignore-me").write_text("hidden\n")
    (tmp_path / "white space\nfile").write_text("new content\n")
    (tmp_path / "link").symlink_to(tracked)
    (tmp_path / "binary").write_bytes(b"\0test")
    (tmp_path / ".treejcode").mkdir()
    (tmp_path / ".treejcode/private").write_text("hidden\n")
    index = (tmp_path / ".git/index").read_bytes()
    patch = run("sh", "-c", harbor_runner._CAPTURE_PATCH)
    assert b"+after" in patch and b"+new content" in patch
    assert all(item not in patch for item in (b"hidden", b"binary", b"link", b".treejcode"))
    assert (tmp_path / ".git/index").read_bytes() == index


@pytest.mark.parametrize("endpoint", ["https://*.example.org", "invalid", "http://host:bad"])
async def test_invalid_inference_host_fails_closed(
    tmp_path: Path, execution_request: TrialExecutionRequest, endpoint: str
) -> None:
    execution_request.agent_config["harbor"]["agent_env"]["TREEJCODE_BASE_URL"] = endpoint
    _write_harbor_task(Path(execution_request.input_payload["harbor"]["task_path"]), "")
    with pytest.raises(FatalExecutionError, match="TREEJCODE_BASE_URL"):
        await HarborRunner(work_dir=tmp_path / "work").run(
            execution_request, LocalArtifactStore(tmp_path / "artifacts")
        )
