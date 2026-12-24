from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID

from harbor.models.environment_type import EnvironmentType
from harbor.models.task.config import NetworkMode, TaskOS
from harbor.models.task.id import GitTaskId
from harbor.models.task.task import Task
from harbor.models.trial.config import AgentConfig as TrialAgentConfig
from harbor.models.trial.config import EnvironmentConfig as TrialEnvironmentConfig
from harbor.models.trial.config import TaskConfig, TrialConfig
from harbor.models.trial.config import VerifierConfig as TrialVerifierConfig
from harbor.models.trial.result import TrialResult
from harbor.tasks.client import TaskClient
from harbor.trial.hooks import TrialEvent, TrialHookEvent
from harbor.trial.multi_step import MultiStepTrial
from harbor.trial.network_policy import inference_endpoint_host
from harbor.trial.trial import Trial
from pydantic import BaseModel, Field, ValidationError, model_validator

from prismeval.config import Settings, get_settings
from prismeval.errors import ExecutionTimeoutError, FatalExecutionError, RetryableExecutionError
from prismeval.storage.atif import is_atif_turn
from prismeval.storage.base import ArtifactStore

from .artifacts import AttemptArtifactKeys, ExecutionArtifact, VerifierArtifact
from .base import RunnerResult, TrialExecutionRequest

logger = logging.getLogger(__name__)

_TREEJCODE_AGENT = "prismeval.runner.treejcode_agent:TreeJCodeHarborAgent"
_MULTISTEP_UNSUPPORTED = "Multi-step Harbor tasks are not supported"
_TIMEOUT_ERRORS = {
    "AgentTimeoutError",
    "VerifierTimeoutError",
    "AgentSetupTimeoutError",
    "EnvironmentStartTimeoutError",
}
_RETRYABLE_ERRORS = {
    "ApiRateLimitError",
    "ApiInternalServerError",
    "ApiOverloadedError",
    "ApiConnectionClosedError",
    "ApiResponseStalledError",
    "NetworkConnectionError",
    "UnknownApiError",
}
_DOCKER_PROJECT_LABEL = "com.docker.compose.project"
_DOCKER_PROJECT_FORMAT = '{{.ID}}\t{{.Label "com.docker.compose.project"}}'
_SENSITIVE_ENV_SUFFIXES = (
    "API_KEY",
    "APIKEY",
    "ACCESS_TOKEN",
    "AUTH_TOKEN",
    "REFRESH_TOKEN",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "CREDENTIALS",
    "PRIVATE_KEY",
    "COOKIE",
    "AUTH",
)
_NON_SECRET_ENV_SUFFIXES = (
    "MODEL",
    "PROVIDER",
    "ENABLED",
    "DISABLED",
    "MAX_TOKENS",
    "THINKING_BUDGET",
    "BUDGET",
    "TIMEOUT",
    "TIMEOUT_SEC",
    "TIMEOUT_SECONDS",
    "TEMPERATURE",
    "TOP_P",
    "LOG_LEVEL",
)
_TRIVIAL_REDACT_VALUES = frozenset({"true", "false", "yes", "no", "on", "off", "null", "none"})
_NUMERIC_VALUE_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_MIN_SENSITIVE_REDACT_LEN = 4
_MIN_GENERIC_REDACT_LEN = 8


# Use Bash for NUL-delimited filenames even when the environment defaults to sh.
_CAPTURE_PATCH = "bash -c " + shlex.quote(
    r"""
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 1
git diff HEAD --no-ext-diff --no-textconv
git ls-files --others --exclude-standard -z | while IFS= read -r -d '' f; do
    [[ -f "$f" && ! -L "$f" && "/$f" != */.treejcode/* ]] || continue
    if [[ ! -s "$f" ]] || LC_ALL=C grep -Iq '' -- "$f"; then
        git diff --no-index --no-ext-diff --no-textconv -- /dev/null "$f" || true
    fi
done
"""
)


class HarborTaskSpec(BaseModel):
    task_path: str | None = None
    task_name: str | None = None
    task_ref: str | None = None
    git_url: str | None = None
    git_commit_id: str | None = None


class HarborAgentSpec(BaseModel):
    agent_name: str | None = None
    agent_import_path: str | None = None
    model_name: str | None = None
    base_url: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    env_from_host: list[str] = Field(default_factory=list)
    optional_env_from_host: list[str] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)
    override_timeout_sec: float | None = Field(default=None, gt=0)
    override_setup_timeout_sec: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def check_env(self) -> HarborAgentSpec:
        for name in self.env_from_host:
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
                raise FatalExecutionError("Invalid env_from_host variable name")
            if name in self.env:
                raise FatalExecutionError("Duplicate variable in env and env_from_host")
        for name in self.optional_env_from_host:
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
                raise FatalExecutionError("Invalid optional_env_from_host variable name")
            if name in self.env or name in self.env_from_host:
                raise FatalExecutionError("Duplicate variable in optional_env_from_host")
        return self


class HarborEnvironmentSpec(BaseModel):
    force_build: bool = False
    delete: bool = True
    override_cpus: int | float | None = None
    override_memory_mb: int | None = None
    override_storage_mb: int | None = None
    env: dict[str, str] = Field(default_factory=dict)


class HarborVerifierSpec(BaseModel):
    disable: bool = False
    override_timeout_sec: float | None = Field(default=None, gt=0)
    env: dict[str, str] = Field(default_factory=dict)


def _trial_prefix(trial_id: UUID) -> str:
    return f"pe-{trial_id.hex[:16]}-"


def _trial_name(trial_id: UUID, attempt: int) -> str:
    return f"{_trial_prefix(trial_id)}a{attempt}"


def matches_harbor_compose_project(project_name: str, trial_id: UUID, attempt: int | None) -> bool:
    if attempt is None:
        return project_name.startswith(_trial_prefix(trial_id))
    trial_name = _trial_name(trial_id, attempt)
    return project_name == f"{trial_name}__env" or project_name.startswith(
        f"{trial_name}__verifier__"
    )


def _section(options: dict[str, Any], key: str) -> dict[str, Any]:
    value = options.get(key, {})
    if not isinstance(value, dict):
        raise FatalExecutionError(f"Harbor configuration field {key!r} must be an object")
    return value


def _section_options(
    options: dict[str, Any], section: str, flat_keys: dict[str, str]
) -> dict[str, Any]:
    flattened = {key: options[alias] for key, alias in flat_keys.items() if alias in options}
    return flattened | _section(options, section)


async def _build_task_config(spec: HarborTaskSpec) -> TaskConfig:
    if bool(spec.task_path) == bool(spec.task_name):
        raise FatalExecutionError("Specify exactly one of Harbor task_path or task_name")
    if spec.task_ref is not None and not spec.task_name:
        raise FatalExecutionError("Harbor task_ref requires task_name")
    if spec.git_commit_id is not None and not spec.git_url:
        raise FatalExecutionError("Harbor git_commit_id requires git_url")

    if spec.git_url:
        if not spec.task_path or Path(spec.task_path).is_absolute():
            raise FatalExecutionError("Harbor Git tasks require a repository-relative task_path")
        return TaskConfig(
            path=Path(spec.task_path), git_url=spec.git_url, git_commit_id=spec.git_commit_id
        )
    if spec.task_name:
        org, separator, name = spec.task_name.partition("/")
        if not (org and separator and name):
            raise FatalExecutionError("Harbor task_name must use the org/name format")
        return TaskConfig(name=spec.task_name, ref=spec.task_ref)

    assert spec.task_path
    path = Path(spec.task_path)
    if not await asyncio.to_thread(path.is_dir):
        raise FatalExecutionError(f"Harbor task directory does not exist: {path}")
    return TaskConfig(path=path)


def _build_agent_config(spec: HarborAgentSpec, request: TrialExecutionRequest) -> TrialAgentConfig:
    name = spec.agent_name or request.agent_name
    import_path = spec.agent_import_path
    kwargs = dict(spec.kwargs)

    if not import_path and name.lower() == "treejcode":
        import_path = _TREEJCODE_AGENT
    if import_path == _TREEJCODE_AGENT:
        if spec.base_url is not None or kwargs.get("base_url") is not None:
            raise FatalExecutionError("TreeJCode does not support Harbor base_url overrides")
        kwargs.setdefault("agent_version", request.agent_version)

    env = dict(spec.env)
    for name_from_host in spec.env_from_host:
        value = os.environ.get(name_from_host)
        if not value:
            raise FatalExecutionError(
                f"Missing required host environment variable: {name_from_host}"
            )
        env[name_from_host] = value

    for name_from_host in spec.optional_env_from_host:
        if value := os.environ.get(name_from_host):
            env[name_from_host] = value

    return TrialAgentConfig(
        name=None if import_path else name,
        import_path=import_path,
        model_name=spec.model_name,
        base_url=spec.base_url,
        env=env,
        kwargs=kwargs,
        # This limits the agent phase. WorkerPool owns the end-to-end deadline.
        override_timeout_sec=spec.override_timeout_sec or float(request.timeout_seconds),
        override_setup_timeout_sec=spec.override_setup_timeout_sec,
    )


def _agent_options(defaults: dict[str, Any]) -> dict[str, Any]:
    options = _section_options(
        defaults, "agent", {key: key for key in HarborAgentSpec.model_fields}
    )
    for key in ("env", "kwargs"):
        if f"agent_{key}" in defaults and key not in options:
            options[key] = defaults[f"agent_{key}"]
    return options


def validate_agent_config(config: dict[str, Any]) -> None:
    """Validate the snapshot before persistence without resolving any host values."""
    try:
        HarborAgentSpec.model_validate(_agent_options(_section(config, "harbor")))
    except ValidationError:
        raise FatalExecutionError("Invalid Harbor agent configuration") from None

    def check_fields(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key.upper().endswith(
                    ("API_KEY", "APIKEY", "ACCESS_TOKEN", "PASSWORD", "SECRET")
                ):
                    raise FatalExecutionError("Use env_from_host for credentials")
                check_fields(value)
        elif isinstance(obj, list):
            for value in obj:
                check_fields(value)

    check_fields(config)


async def _build_trial_config(
    request: TrialExecutionRequest, trial_name: str, work_root: Path
) -> TrialConfig:
    defaults = _section(request.agent_config, "harbor")
    overrides = _section(request.input_payload, "harbor")
    task_keys = {key: key for key in HarborTaskSpec.model_fields}
    environment_keys = {key: key for key in HarborEnvironmentSpec.model_fields} | {
        "env": "environment_env"
    }

    try:
        task = HarborTaskSpec.model_validate(
            _section_options(defaults, "task", task_keys)
            | _section_options(overrides, "task", task_keys)
        )
        agent = HarborAgentSpec.model_validate(_agent_options(defaults))
        environment = HarborEnvironmentSpec.model_validate(
            _section_options(defaults, "environment", environment_keys)
            | _section_options(overrides, "environment", environment_keys)
        )
        verifier = HarborVerifierSpec.model_validate(
            _section_options(
                defaults,
                "verifier",
                {
                    "disable": "verifier_disable",
                    "override_timeout_sec": "verifier_timeout_sec",
                    "env": "verifier_env",
                },
            )
        )

        return TrialConfig(
            trials_dir=work_root,
            trial_name=trial_name,
            task=await _build_task_config(task),
            agent=_build_agent_config(agent, request),
            environment=TrialEnvironmentConfig(
                type=EnvironmentType.DOCKER, **environment.model_dump()
            ),
            verifier=TrialVerifierConfig(**verifier.model_dump()),
        )
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
        raise FatalExecutionError(f"Invalid Harbor configuration fields: {fields}") from None


def _isolate_task(config: TrialConfig, task_path: Path) -> TrialConfig:
    """Apply restrictions to an attempt-local task, including remote snapshots."""
    task = Task(
        task_path,
        extra_instruction_paths=config.extra_instruction_paths,
        extra_instructions=config.extra_instructions,
        disable_verification=config.verifier.disable,
    )
    if task.has_steps:
        raise FatalExecutionError(_MULTISTEP_UNSUPPORTED)

    policy = task.config
    for section in (policy.environment, policy.agent, policy.verifier, policy.verifier.environment):
        if section is None:
            continue
        if getattr(section, "os", TaskOS.LINUX) != TaskOS.LINUX:
            raise FatalExecutionError("Harbor network isolation requires Linux containers")
        section.network_mode = NetworkMode.NO_NETWORK
        section.allowed_hosts = None

    # Only the trusted agent configuration can extend the agent phase. Harbor
    # merges extra_allowed_hosts into no-network, leaving setup and tests offline.
    if config.agent.import_path == _TREEJCODE_AGENT:
        endpoint = config.agent.env.get("TREEJCODE_BASE_URL")
        if endpoint is not None:
            host = inference_endpoint_host(endpoint)
            if not host:
                raise FatalExecutionError("Invalid TREEJCODE_BASE_URL for network isolation")
            config.agent.extra_allowed_hosts = [host]

    destination = config.trials_dir / "isolated" / task_path.resolve().name
    if (
        destination.resolve().is_relative_to(task_path.resolve())
        or task.paths.config_path.is_symlink()
    ):
        raise FatalExecutionError("Unsafe Harbor task path for network isolation")
    shutil.copytree(task_path, destination, symlinks=True)
    isolated_config = destination / task.paths.config_path.name
    isolated_config.write_text(policy.model_dump_toml())
    if policy.model_validate_toml(isolated_config.read_text()) != policy:
        raise FatalExecutionError("Harbor task configuration changed during network isolation")
    source = config.task.model_copy(update={"path": destination})
    return config.model_copy(update={"task": source})


def _prepare_trial(config: TrialConfig, trial_id: UUID) -> Trial:
    # Harbor runs a synchronous Docker kernel probe during Trial.create().
    assert config.task.path is not None
    isolated = _isolate_task(config, config.task.path)
    return asyncio.run(Trial.create(isolated, trial_id=trial_id))


async def _create_trial(config: TrialConfig, trial_id: UUID) -> Trial:
    source = config.task
    if source.is_git_task() or source.is_package_task():
        task_id = source.get_task_id()
        try:
            downloaded = (
                await TaskClient().download_tasks(
                    task_ids=[task_id],
                    overwrite=source.overwrite,
                    output_dir=config.trials_dir / "task-source",
                    export=True,
                )
            ).results[0]
        except Exception as exc:
            # Resolution errors may include credential-bearing Git command arguments.
            raise _harbor_error(
                type(exc).__name__, "Could not resolve remote Harbor task"
            ) from None
        if isinstance(task_id, GitTaskId):
            provenance = f"git:{task_id.path}@{downloaded.resolved_git_commit_id}"
        else:
            provenance = f"package:{source.name}@sha256:{downloaded.content_hash}"
        source = TaskConfig(path=downloaded.path, source=provenance)
        config = config.model_copy(update={"task": source})

    return await asyncio.to_thread(_prepare_trial, config, trial_id)


def _harbor_error(error_type: str, message: str) -> Exception:
    headline = next((line.strip() for line in message.splitlines() if line.strip()), "")[:300]
    detail = f"Harbor trial failed ({error_type})"
    if headline:
        detail = f"{detail}: {headline}"
    if error_type in _TIMEOUT_ERRORS:
        return ExecutionTimeoutError(detail)
    if error_type in _RETRYABLE_ERRORS:
        return RetryableExecutionError(detail)
    return FatalExecutionError(detail)


async def _read_result_file(trial_dir: Path, subdir: str, filename: str) -> bytes | None:
    path = trial_dir / subdir / filename

    def read() -> bytes | None:
        if trial_dir.is_symlink() or path.parent.is_symlink() or path.is_symlink():
            return None
        if not path.is_file():
            return None
        return path.read_bytes()

    try:
        return await asyncio.to_thread(read)
    except OSError:
        logger.debug("Could not read Harbor trial file %s", path, exc_info=True)
        return None


def _matches_env_suffix(name: str, suffixes: tuple[str, ...]) -> bool:
    upper = name.upper()
    return any(upper == suffix or upper.endswith(f"_{suffix}") for suffix in suffixes)


def _should_redact_host_env(name: str, value: str) -> bool:
    stripped = value.strip()
    if not stripped:
        return False
    if stripped.lower() in _TRIVIAL_REDACT_VALUES or _NUMERIC_VALUE_RE.fullmatch(stripped):
        return False
    if _matches_env_suffix(name, _NON_SECRET_ENV_SUFFIXES):
        return False
    min_len = (
        _MIN_SENSITIVE_REDACT_LEN
        if _matches_env_suffix(name, _SENSITIVE_ENV_SUFFIXES)
        else _MIN_GENERIC_REDACT_LEN
    )
    return len(stripped) >= min_len


class _HostRedactor:
    def __init__(self, values: list[str]) -> None:
        self.values = sorted({v for v in values if v}, key=len, reverse=True)

    @classmethod
    def from_host_env(cls, env: dict[str, str], names: list[str]) -> _HostRedactor:
        return cls(
            [
                env[name]
                for name in names
                if name in env and _should_redact_host_env(name, env[name])
            ]
        )

    def text(self, text: str) -> str:
        for value in self.values:
            text = text.replace(value, "[REDACTED]")
        return text

    def data(self, obj: Any) -> Any:
        if not self.values:
            return obj
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, dict):
            return {self.text(key): self.data(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [self.data(value) for value in obj]
        return obj

    def events(self, raw: bytes) -> bytes:
        if not self.values:
            return raw
        output = []
        for line in raw.splitlines():
            try:
                output.append(json.dumps(self.data(json.loads(line))).encode())
            except ValueError:
                output.append(self.text(line.decode("utf-8", errors="replace")).encode())
        return b"\n".join(output) + b"\n"


def _finish_metadata(source: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if isinstance(source, dict):
        reason = source.get("finish_reason")
        if isinstance(reason, str) and reason:
            metadata["finish_reason"] = reason
        if isinstance(source.get("max_turns_exceeded"), bool):
            metadata["max_turns_exceeded"] = source["max_turns_exceeded"]
    return metadata


async def _archive_trajectory(
    trial_dir: Path,
    artifact_store: ArtifactStore,
    key: str,
    refs: dict[str, str],
    redact: _HostRedactor,
) -> tuple[int, str | None, dict[str, Any]]:
    data = await _read_result_file(trial_dir, "agent", "trajectory.json")
    if data is None:
        return 0, None, {}

    try:
        trajectory = await asyncio.to_thread(json.loads, data)
    except ValueError:
        logger.debug("Invalid Harbor trajectory JSON in %s", trial_dir, exc_info=True)
        return 0, None, {}

    trajectory = await asyncio.to_thread(redact.data, trajectory)
    refs["atif"] = await artifact_store.put_json(key, trajectory)
    if not isinstance(trajectory, dict):
        return 1, None, {}
    metadata = _finish_metadata(trajectory.get("extra"))
    steps = trajectory.get("steps")
    agent_steps = (
        [step for step in steps if isinstance(step, dict) and step.get("source") == "agent"]
        if isinstance(steps, list)
        else []
    )
    if agent_steps:
        message = agent_steps[-1].get("message")
        turns = sum(is_atif_turn(step) for step in agent_steps)
        return turns, message[:500] if isinstance(message, str) else None, metadata
    if isinstance(steps, list):
        return 0, None, metadata

    metrics = trajectory.get("final_metrics")
    total_steps = metrics.get("total_steps") if isinstance(metrics, dict) else None
    return max(1, total_steps) if isinstance(total_steps, int) else 1, None, metadata


async def _archive_verifier(
    trial_dir: Path,
    result: TrialResult,
    artifact_store: ArtifactStore,
    key: str,
    refs: dict[str, str],
    redact: _HostRedactor,
) -> VerifierArtifact | None:
    stdout = await _read_result_file(trial_dir, "verifier", "test-stdout.txt")
    stderr = await _read_result_file(trial_dir, "verifier", "test-stderr.txt")
    if result.verifier_result is None and stdout is None and stderr is None:
        return None

    rewards = result.verifier_result.rewards if result.verifier_result is not None else None
    primary_reward = rewards.get("reward", next(iter(rewards.values()))) if rewards else None
    verifier = VerifierArtifact(
        rewards=redact.data(rewards),
        primary_reward=primary_reward,
        reward_valid=result.reward_valid,
        stdout=redact.text(stdout.decode("utf-8", errors="replace"))
        if stdout is not None
        else None,
        stderr=redact.text(stderr.decode("utf-8", errors="replace"))
        if stderr is not None
        else None,
    )
    refs["verifier"] = await artifact_store.put_json(key, verifier.model_dump(mode="json"))
    return verifier


async def _archive_execution(
    request: TrialExecutionRequest,
    trial_dir: Path,
    result: TrialResult,
    duration_ms: int,
    patch: str | None,
    artifact_store: ArtifactStore,
    keys: AttemptArtifactKeys,
    *,
    redact: _HostRedactor,
    cancelled: bool = False,
) -> RunnerResult:
    refs: dict[str, str] = {}
    turn_count, summary, metadata = await _archive_trajectory(
        trial_dir, artifact_store, keys.atif_json, refs, redact
    )
    agent_result = getattr(result, "agent_result", None)
    metadata.update(redact.data(_finish_metadata(getattr(agent_result, "metadata", None))))
    if metadata.get("finish_reason") == "max_iterations":
        metadata["max_turns_exceeded"] = True
    events = await _read_result_file(trial_dir, "agent", "events.jsonl")
    if events is not None:
        refs["events"] = await artifact_store.put_bytes(
            keys.events_jsonl, await asyncio.to_thread(redact.events, events)
        )
    verifier = await _archive_verifier(
        trial_dir, result, artifact_store, keys.verifier_json, refs, redact
    )
    if patch:
        refs["patch"] = await artifact_store.put_bytes(
            keys.patch_diff, redact.text(patch).encode("utf-8")
        )
    harbor_result = await asyncio.to_thread(result.model_dump, mode="json")
    refs["harbor_result"] = await artifact_store.put_json(
        keys.harbor_result_json, await asyncio.to_thread(redact.data, harbor_result)
    )

    input_tokens, cache_tokens, output_tokens, cost_usd = result.compute_token_cost_totals()
    exception_info = result.exception_info
    error_type = "CancelledError" if cancelled else None
    error_message = None
    if exception_info is not None:
        error_type = redact.text(exception_info.exception_type)
        error_message = redact.text(exception_info.exception_message)
    runner_result = RunnerResult(
        exit_code=int(error_type is not None),
        duration_ms=duration_ms,
        input_tokens=input_tokens or 0,
        output_tokens=output_tokens or 0,
        cache_read_tokens=cache_tokens or 0,
        cost_usd=Decimal(str(cost_usd)) if cost_usd is not None else Decimal("0"),
        turn_count=turn_count,
        output_summary=summary,
        metadata={
            **metadata,
            "primary_reward": verifier.primary_reward if verifier else None,
            "reward_valid": result.reward_valid,
            "artifact_refs": refs,
        },
    )
    execution = ExecutionArtifact(
        **runner_result.model_dump(),
        runner_type="harbor",
        run_id=request.run_id,
        trial_id=request.trial_id,
        attempt=request.attempt,
        artifact_refs=refs,
        verifier=verifier,
        error_type=error_type,
        error_message=error_message,
    )
    await artifact_store.put_json(keys.execution_json, execution.model_dump(mode="json"))
    return runner_result


async def _docker(*args: str) -> str:
    try:
        process = await asyncio.create_subprocess_exec(
            "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except OSError:
        logger.debug("Docker unavailable during Harbor cleanup", exc_info=True)
        return ""

    try:
        async with asyncio.timeout(15):
            stdout, stderr = await process.communicate()
    except (TimeoutError, asyncio.CancelledError) as exc:
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        logger.debug("Docker operation timed out during Harbor cleanup")
        return ""

    if process.returncode != 0:
        logger.debug("Docker cleanup operation failed: %s", stderr.decode(errors="replace").strip())
        return ""
    return stdout.decode(errors="replace")


def _matching_ids(stdout: str, matcher: Callable[[str], bool]) -> list[str]:
    identifiers = []
    for line in stdout.splitlines():
        identifier, separator, project = line.partition("\t")
        if separator and identifier and matcher(project):
            identifiers.append(identifier)
    return identifiers


async def _clean_docker(matcher: Callable[[str], bool]) -> None:
    filters = ("--filter", f"label={_DOCKER_PROJECT_LABEL}", "--format", _DOCKER_PROJECT_FORMAT)
    containers = _matching_ids(await _docker("ps", "-a", *filters), matcher)
    if containers:
        await _docker("rm", "-f", *containers)
    networks = _matching_ids(await _docker("network", "ls", *filters), matcher)
    for network in networks:
        await _docker("network", "rm", network)


def _delete_trial_dirs(work_dir: Path, trial_id: UUID, attempt: int | None) -> None:
    if attempt is not None:
        shutil.rmtree(work_dir / _trial_name(trial_id, attempt), ignore_errors=True)
        return
    try:
        for path in work_dir.iterdir():
            if path.name.startswith(_trial_prefix(trial_id)) and path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        logger.debug("Could not list Harbor work directory %s", work_dir, exc_info=True)


class HarborRunner:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        work_dir: Path | None = None,
        trial_factory: Callable[[TrialConfig, UUID], Awaitable[Any]] | None = None,
        docker_cleaner: Callable[[Callable[[str], bool]], Awaitable[None]] | None = None,
        capture_git_diff: bool = True,
    ) -> None:
        settings = settings if settings is not None else get_settings()
        self._work_dir = work_dir if work_dir is not None else settings.harbor_work_dir
        self._artifact_dir = settings.artifact_dir
        self._trial_factory = trial_factory if trial_factory is not None else _create_trial
        self._docker_cleaner = docker_cleaner if docker_cleaner is not None else _clean_docker
        self._capture_git_diff = capture_git_diff

    @property
    def requires_sandbox(self) -> bool:
        return True

    async def run(
        self, request: TrialExecutionRequest, artifact_store: ArtifactStore
    ) -> RunnerResult:
        started = monotonic()
        trial_name = _trial_name(request.trial_id, request.attempt)
        work_dir = await asyncio.to_thread(self._work_dir.resolve)
        artifact_dir = await asyncio.to_thread(self._artifact_dir.resolve)
        if work_dir.is_relative_to(artifact_dir) or artifact_dir.is_relative_to(work_dir):
            raise FatalExecutionError(
                "Harbor work directory must be separate from the artifact directory"
            )

        work_root = work_dir / trial_name
        trial_dir = work_root / trial_name
        keys = AttemptArtifactKeys.for_attempt(request.artifact_prefix, request.attempt)
        config = await _build_trial_config(request, trial_name, work_root)
        options = _agent_options(_section(request.agent_config, "harbor"))
        names = [
            name
            for key in ("env_from_host", "optional_env_from_host")
            for name in options.get(key, [])
            if name in config.agent.env
        ]
        redact = _HostRedactor.from_host_env(config.agent.env, names)
        patch: str | None = None
        log_context = {
            "run_id": str(request.run_id),
            "trial_id": str(request.trial_id),
            "worker_id": None,
            "attempt": request.attempt,
        }

        try:
            await asyncio.to_thread(work_root.mkdir, mode=0o700, parents=True, exist_ok=True)
            if await asyncio.to_thread(work_root.is_symlink):
                raise FatalExecutionError("Harbor trial work directory cannot be a symbolic link")
            await artifact_store.put_json(
                keys.harbor_runtime_json,
                {
                    "trial_name": trial_name,
                    "compose_project": f"{trial_name}__env",
                    "work_dir": str(work_root),
                },
            )
            try:
                trial = await self._trial_factory(config, request.trial_id)
                # Harbor copied extra_env into the agent during create(). Its config
                # is serialized when run() starts, so remove runtime-only entries now.
                for name in names:
                    config.agent.env.pop(name, None)
            except (ExecutionTimeoutError, FatalExecutionError, RetryableExecutionError):
                raise
            except Exception as exc:
                raise _harbor_error(type(exc).__name__, redact.text(str(exc))) from None

            if isinstance(trial, MultiStepTrial) or getattr(
                getattr(trial, "task", None), "has_steps", False
            ):
                close_logger = getattr(trial, "_close_logger_handler", None)
                if close_logger is not None:
                    try:
                        await asyncio.to_thread(close_logger)
                    except Exception:
                        logger.debug(
                            "Could not close Harbor trial logger",
                            extra=log_context,
                            exc_info=not redact.values,
                        )
                raise FatalExecutionError(_MULTISTEP_UNSUPPORTED)

            async def capture_patch(_: TrialHookEvent) -> None:
                nonlocal patch
                try:
                    result = await trial.agent_environment.exec(
                        _CAPTURE_PATCH,
                        timeout_sec=15,
                    )
                    if result.return_code == 0 and result.stdout:
                        patch = result.stdout
                except Exception:
                    logger.debug(
                        "Could not capture Harbor workspace diff",
                        extra=log_context,
                        exc_info=not redact.values,
                    )

            if self._capture_git_diff:
                trial.add_hook(TrialEvent.AGENT_END, capture_patch)

            async def archive(result: TrialResult, *, cancelled: bool = False) -> RunnerResult:
                return await _archive_execution(
                    request,
                    trial_dir,
                    result,
                    int((monotonic() - started) * 1000),
                    patch,
                    artifact_store,
                    keys,
                    redact=redact,
                    cancelled=cancelled,
                )

            task = asyncio.current_task()
            cancellations_before_run = task.cancelling() if task is not None else 0
            try:
                result = await trial.run()
                # Harbor can consume cancellation while shielding environment teardown.
                if task is not None and task.cancelling() > cancellations_before_run:
                    raise asyncio.CancelledError
                if result.step_results:
                    raise FatalExecutionError(_MULTISTEP_UNSUPPORTED)
                runner_result = await archive(result)
            except asyncio.CancelledError:
                # Harbor finalizes recoverable outputs before propagating cancellation.
                partial = getattr(trial, "result", None)
                if partial is not None:
                    try:
                        async with asyncio.timeout(5):
                            await archive(partial, cancelled=True)
                    except Exception:
                        logger.warning(
                            "Could not archive cancelled Harbor trial",
                            extra=log_context,
                            exc_info=not redact.values,
                        )
                raise

        except Exception as exc:
            if redact.values:
                message = redact.text(str(exc))
                if isinstance(
                    exc, (ExecutionTimeoutError, RetryableExecutionError, FatalExecutionError)
                ):
                    raise type(exc)(message) from None
                raise _harbor_error(type(exc).__name__, message) from None
            raise
        finally:
            await asyncio.to_thread(shutil.rmtree, work_root, ignore_errors=True)

        exception_info = result.exception_info
        if exception_info is not None:
            error_type = redact.text(exception_info.exception_type)
            if (
                error_type in _TIMEOUT_ERRORS
                or error_type in _RETRYABLE_ERRORS
                or not result.reward_valid
            ):
                raise _harbor_error(error_type, redact.text(exception_info.exception_message))
        return runner_result

    async def cleanup(
        self, trial_id: UUID, artifact_prefix: str, *, attempt: int | None = None
    ) -> None:
        def matcher(project: str) -> bool:
            return matches_harbor_compose_project(project, trial_id, attempt)

        try:
            await self._docker_cleaner(matcher)
        except Exception:
            logger.debug(
                "Harbor Docker cleanup failed for trial %s attempt %s",
                trial_id,
                attempt,
                exc_info=True,
            )
        finally:
            await asyncio.to_thread(_delete_trial_dirs, self._work_dir, trial_id, attempt)
