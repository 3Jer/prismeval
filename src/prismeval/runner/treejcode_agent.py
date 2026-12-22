from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import shlex
import tarfile
from collections.abc import Sequence
from math import fsum
from pathlib import Path
from typing import Any, ClassVar

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Metrics, Trajectory

_FILE_OPERATION_TIMEOUT_SECONDS = 30


def _bundle_has_runtime(bundle_path: Path) -> bool:
    try:
        with tarfile.open(bundle_path) as bundle:
            found = False
            for member in bundle:
                if member.name == "bundle-manifest.json" and member.isfile():
                    stream = bundle.extractfile(member)
                    if stream is None:
                        return False
                    data = json.load(stream)
                    return isinstance(data, dict) and data.get("has_runtime") is True
                if member.name in {"runtime/bin/python3", "runtime/bin/python3.12"}:
                    found = True
            return found
    except (tarfile.TarError, OSError, ValueError, EOFError):
        return False


def _metrics(usage: dict[str, Any]) -> Metrics:
    writes = usage.get("cache_write_tokens")
    if writes is None:
        writes = usage.get("cache_creation_input_tokens")
    if writes is not None:
        try:
            writes = max(0, int(writes))
        except (TypeError, ValueError, OverflowError):
            writes = None
    return Metrics(
        extra={"cache_write_tokens": writes} if writes is not None else None,
        prompt_tokens=usage.get("input_tokens"),
        completion_tokens=usage.get("output_tokens"),
        cached_tokens=usage.get("cache_read_tokens"),
        cost_usd=usage.get("cost_usd"),
    )


def build_atif_trajectory(
    instruction: str,
    events: Sequence[dict[str, Any]],
    *,
    agent_version: str = "0.1.0",
    model_name: str | None = None,
    session_id: str | None = None,
) -> Trajectory:
    """Convert TreeJCode events in order, associating results by turn and call ID."""
    steps: list[dict[str, Any]] = [{"step_id": 1, "source": "user", "message": instruction}]
    calls: dict[tuple[int, str], dict[str, Any]] = {}
    trajectory_extra: dict[str, Any] = {}
    extension_events = []
    usage_by_step: list[Metrics] = []
    final_usage = Metrics()
    turn = 1
    for event in events:
        event_type = event.get("type")
        if event_type == "turn_start":
            turn = event.get("turn", turn)
            continue
        if event_type == "tool_result":
            step = calls.get((event.get("turn", turn), event.get("tool_call_id")))
            if step is None:
                extension_events.append(event)
                continue
            content = event.get("content")
            if content is not None and not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False)
            observation = step.setdefault("observation", {"results": []})
            extra = {"is_error": event.get("is_error", False)}
            if event.get("latency_ms") is not None:
                extra["latency_ms"] = event["latency_ms"]
            if event.get("blocked_by_security") is True:
                extra["blocked_by_security"] = True
            for key in ("security_layer", "error_kind"):
                if isinstance(event.get(key), str) and event[key]:
                    extra[key] = event[key]
            observation["results"].append(
                {
                    "source_call_id": event["tool_call_id"],
                    "content": content,
                    "extra": extra,
                }
            )
            continue
        if event_type not in {"llm_response", "final"}:
            if event_type in {"compact_event", "subagent"} and isinstance(event.get("usage"), dict):
                usage_by_step.append(_metrics(event["usage"]))
            extension_events.append(event)
            continue

        step = {
            "step_id": len(steps) + 1,
            "source": "agent",
            "timestamp": event.get("timestamp"),
            "message": event.get("message") or "",
        }
        usage = _metrics(event.get("usage") or {})
        if event_type == "final":
            # The optional final usage object describes totals for the session.
            reason = event.get("finish_reason")
            if isinstance(reason, str) and reason:
                trajectory_extra["finish_reason"] = reason
                step["extra"] = {"finish_reason": reason}
            final_usage = usage
            step["llm_call_count"] = 0
        else:
            turn = event.get("turn", turn)
            if event.get("latency_ms") is not None:
                step["extra"] = {"latency_ms": event["latency_ms"]}
            usage_by_step.append(usage)
            step.update(
                model_name=event.get("model"),
                reasoning_content=event.get("reasoning"),
                llm_call_count=1,
                metrics=usage if event.get("usage") else None,
            )
            tool_calls = []
            for call in event.get("tool_calls") or []:
                call_id = call["id"]
                calls[turn, call_id] = step
                tool_calls.append(
                    {
                        "tool_call_id": call_id,
                        "function_name": call["name"],
                        "arguments": call["arguments"],
                    }
                )
            if tool_calls:
                step["tool_calls"] = tool_calls
        steps.append(step)

    # Session totals already include the individual calls. A truncated stream
    # may have only the per-call counters, or a partial final usage object.
    writes = max(
        (final_usage.extra or {}).get("cache_write_tokens", 0),
        sum((usage.extra or {}).get("cache_write_tokens", 0) for usage in usage_by_step),
    )
    totals = {
        "total_prompt_tokens": max(
            final_usage.prompt_tokens or 0, sum(usage.prompt_tokens or 0 for usage in usage_by_step)
        ),
        "total_completion_tokens": max(
            final_usage.completion_tokens or 0,
            sum(usage.completion_tokens or 0 for usage in usage_by_step),
        ),
        "total_cached_tokens": max(
            final_usage.cached_tokens or 0, sum(usage.cached_tokens or 0 for usage in usage_by_step)
        ),
        "extra": {"cache_write_tokens": writes} if writes else None,
        "total_cost_usd": final_usage.cost_usd,
        "total_steps": len(steps),
    }
    if totals["total_cost_usd"] is None:
        totals["total_cost_usd"] = fsum(usage.cost_usd or 0.0 for usage in usage_by_step)
    if extension_events:
        trajectory_extra["events"] = extension_events
    return Trajectory.model_validate(
        {
            "schema_version": "ATIF-v1.8",
            "session_id": session_id,
            "agent": {"name": "treejcode", "version": agent_version, "model_name": model_name},
            "steps": steps,
            "final_metrics": totals,
            "extra": trajectory_extra or None,
        }
    )


class TreeJCodeHarborAgent(BaseAgent):
    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(atif=True)

    @staticmethod
    def name() -> str:
        return "treejcode"

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        logger: logging.Logger | None = None,
        *,
        agent_version: str = "0.1.0",
        cli_binary: str = "treejcode",
        command_template: str | None = None,
        install_script: str | None = None,
        upload_cli_path: str | None = None,
        upload_bundle_path: str | None = None,
        python_bin: str = "python3",
        target_cli_path: str = "/usr/local/bin/treejcode",
        workspace_dir: str | None = None,
        runtime_dir: str = "/opt/treejcode-runtime",
        bundle_upload_timeout_sec: int = 120,
        conda_env_bin: str | None = "/opt/miniconda3/envs/testbed/bin",
        extra_args: list[str] | None = None,
        command_timeout_sec: int | None = None,
        **kwargs: Any,
    ) -> None:
        # The headless CLI owns model selection, including its provider aliases.
        kwargs.setdefault("skip_model_parsing", True)
        super().__init__(logs_dir=logs_dir, model_name=model_name, logger=logger, **kwargs)
        self._version = agent_version
        self._cli_binary = (
            target_cli_path if upload_cli_path and cli_binary == "treejcode" else cli_binary
        )
        self._command_template = command_template
        self._install_script = install_script
        self._upload_cli_path = Path(upload_cli_path).expanduser() if upload_cli_path else None
        self._bundle = Path(upload_bundle_path).expanduser() if upload_bundle_path else None
        self._python_bin = python_bin
        self._target_cli_path = target_cli_path
        self._workspace_dir = workspace_dir
        self._runtime_dir = runtime_dir
        self._bundle_upload_timeout_sec = bundle_upload_timeout_sec
        self._conda_env_bin = conda_env_bin
        self._extra_args = list(extra_args or [])
        self._command_timeout_sec = command_timeout_sec

    def version(self) -> str:
        return self._version

    async def setup(self, environment: BaseEnvironment) -> None:
        if self._bundle is not None:
            if not await asyncio.to_thread(self._bundle.is_file):
                raise FileNotFoundError(f"TreeJCode bundle not found at {self._bundle}")
            archive = "/tmp/treejcode-bundle.tar.gz"
            wheels = "/tmp/treejcode-wheels"
            standalone = await asyncio.to_thread(_bundle_has_runtime, self._bundle)

            async def execute(command: str) -> None:
                result = await environment.exec(command, timeout_sec=90, user="root")
                if result.return_code:
                    detail = (result.stderr or result.stdout or "").strip()[:300]
                    raise RuntimeError(
                        f"TreeJCode bundle setup exited with code {result.return_code}: {detail}"
                    )

            try:
                async with asyncio.timeout(self._bundle_upload_timeout_sec):
                    await environment.upload_file(self._bundle, archive)
                await execute(f"mkdir -m 700 {wheels}")
                await execute(f"tar -xzf {archive} -C {wheels}")
                python = self._python_bin
                if standalone:
                    runtime = self._runtime_dir
                    await execute(shlex.join(["rm", "-rf", "--", runtime]))
                    await execute(shlex.join(["mv", f"{wheels}/runtime", runtime]))
                    python = posixpath.join(runtime, "bin/python3")
                install = [python, "-m", "pip", "install"]
                if standalone:
                    install.append("--break-system-packages")
                await execute(
                    f"{shlex.join(install)} --no-index --find-links {wheels} "
                    f"--no-deps {wheels}/*.whl"
                )
                if standalone:
                    target = self._target_cli_path
                    await execute(shlex.join(["mkdir", "-p", "--", posixpath.dirname(target)]))
                    binary = posixpath.join(runtime, "bin/treejcode")
                    await execute(shlex.join(["ln", "-sf", "--", binary, target]))
                    if self._cli_binary == "treejcode":
                        self._cli_binary = target
            finally:
                await execute(f"rm -rf -- {archive} {wheels}")
        if self._upload_cli_path is not None:
            if not await asyncio.to_thread(self._upload_cli_path.is_file):
                raise FileNotFoundError(f"TreeJCode CLI file not found at {self._upload_cli_path}")
            async with asyncio.timeout(_FILE_OPERATION_TIMEOUT_SECONDS):
                await environment.upload_file(self._upload_cli_path, self._target_cli_path)
            result = await environment.exec(
                shlex.join(["chmod", "+x", "--", self._target_cli_path]),
                timeout_sec=_FILE_OPERATION_TIMEOUT_SECONDS,
                user="root",
            )
            if result.return_code != 0:
                raise RuntimeError(f"TreeJCode CLI chmod exited with code {result.return_code}")
        if self._install_script is not None:
            result = await environment.exec(
                self._install_script, timeout_sec=self._command_timeout_sec
            )
            if result.return_code != 0:
                raise RuntimeError(
                    f"TreeJCode install script exited with code {result.return_code}"
                )

    async def _resolve_workspace_dir(self, environment: BaseEnvironment) -> str:
        if self._workspace_dir not in (None, "auto"):
            return self._workspace_dir
        result = await environment.exec("pwd", timeout_sec=30)
        output = (result.stdout or "").strip()
        if result.return_code == 0 and output:
            return output.splitlines()[-1].strip()
        return "/workspace"

    async def _apply_conda_env(self, env: dict[str, str], environment: BaseEnvironment) -> None:
        directory = self._conda_env_bin
        if not directory or "PATH" in env:
            return
        probe = shlex.join(["sh", "-c", 'test -d "$1" && printf "%s" "$PATH"', "_", directory])
        result = await environment.exec(probe, timeout_sec=30)
        current = (result.stdout or "").strip()
        if result.return_code == 0 and current:
            if directory not in current.split(":"):
                env["PATH"] = f"{directory}:{current}"
            env.setdefault("CONDA_DEFAULT_ENV", posixpath.basename(posixpath.dirname(directory)))

    def _build_command(self, prompt_file: str, output_jsonl: str, workspace_dir: str) -> str:
        """Build the default argv or interpolate the agent's shell template."""
        if self._command_template is not None:
            return self._command_template.format(
                cli_binary=shlex.quote(self._cli_binary),
                prompt_file=shlex.quote(prompt_file),
                output_jsonl=shlex.quote(output_jsonl),
                workspace_dir=shlex.quote(workspace_dir),
                model_name=shlex.quote(self.model_name or ""),
                extra_args=shlex.join(self._extra_args),
            )
        args = [
            self._cli_binary,
            "run",
            "--prompt-file",
            prompt_file,
            "--output-jsonl",
            output_jsonl,
            "--cwd",
            workspace_dir,
        ]
        if self.model_name is not None:
            args.extend(["--model", self.model_name])
        return shlex.join([*args, *self._extra_args])

    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        await asyncio.to_thread(self.logs_dir.mkdir, parents=True, exist_ok=True)
        host_prompt = self.logs_dir / "prompt.txt"
        host_events = self.logs_dir / "events.jsonl"
        container_prompt = str(self.environment_logs_dir / host_prompt.name)
        container_events = str(self.environment_logs_dir / host_events.name)
        await asyncio.to_thread(host_prompt.write_text, instruction, encoding="utf-8")
        result = await environment.exec(
            shlex.join(["mkdir", "-p", "--", str(self.environment_logs_dir)]),
            timeout_sec=_FILE_OPERATION_TIMEOUT_SECONDS,
        )
        if result.return_code != 0:
            raise RuntimeError(
                f"TreeJCode log directory creation exited with code {result.return_code}"
            )
        if not environment.is_path_mounted(container_prompt, host_prompt):
            async with asyncio.timeout(_FILE_OPERATION_TIMEOUT_SECONDS):
                await environment.upload_file(host_prompt, container_prompt)
        events_mounted = environment.is_path_mounted(container_events, host_events)
        workspace_dir = await self._resolve_workspace_dir(environment)
        env = dict(self.extra_env)
        await self._apply_conda_env(env, environment)
        if self.model_name is not None:
            env["TREEJCODE_MODEL"] = self.model_name
        result = await environment.exec(
            self._build_command(container_prompt, container_events, workspace_dir),
            env=env,
            timeout_sec=self._command_timeout_sec,
        )
        try:
            await self._save_output(
                result, host_events, container_events, events_mounted, environment
            )
            await self._convert_output(instruction, host_events, result.return_code, context)
        except (OSError, TypeError, ValueError, KeyError):
            if result.return_code == 0:
                raise
            self.logger.warning("Failed to process TreeJCode's partial output")
        if result.return_code != 0:
            raise NonZeroAgentExitCodeError(f"TreeJCode CLI exited with code {result.return_code}")

    async def _save_output(
        self,
        result: ExecResult,
        host_events: Path,
        container_events: str,
        events_mounted: bool,
        environment: BaseEnvironment,
    ) -> None:
        await asyncio.to_thread(
            (self.logs_dir / "treejcode-stdout.txt").write_text,
            result.stdout or "",
            encoding="utf-8",
        )
        await asyncio.to_thread(
            (self.logs_dir / "treejcode-stderr.txt").write_text,
            result.stderr or "",
            encoding="utf-8",
        )
        if not events_mounted:
            try:
                async with asyncio.timeout(_FILE_OPERATION_TIMEOUT_SECONDS):
                    await environment.download_file(container_events, host_events)
            except (OSError, RuntimeError) as exc:
                self.logger.warning(
                    "Could not download TreeJCode events.jsonl: %s", type(exc).__name__
                )

    async def _convert_output(
        self,
        instruction: str,
        host_events: Path,
        exit_code: int,
        context: AgentContext,
    ) -> None:
        try:
            text = await asyncio.to_thread(host_events.read_text, encoding="utf-8")
        except FileNotFoundError:
            text = ""
        events = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError("TreeJCode events must be JSON objects")
            except ValueError:
                if exit_code == 0:
                    raise
                self.logger.warning("Stopped reading TreeJCode events.jsonl at an invalid event")
                break
            events.append(event)
        trajectory = build_atif_trajectory(
            instruction,
            events,
            agent_version=self.version(),
            model_name=self.model_name,
            session_id=self.session_id,
        )
        await asyncio.to_thread(
            (self.logs_dir / "trajectory.json").write_text,
            trajectory.model_dump_json(exclude_none=True),
            encoding="utf-8",
        )
        if (totals := trajectory.final_metrics) is not None:
            context.n_input_tokens = totals.total_prompt_tokens
            context.n_output_tokens = totals.total_completion_tokens
            context.n_cache_tokens = totals.total_cached_tokens
            context.cost_usd = totals.total_cost_usd
        context.metadata = {
            **(context.metadata or {}),
            "agent_version": self.version(),
            "event_count": len(events),
            "exit_code": exit_code,
        }
        if reason := (trajectory.extra or {}).get("finish_reason"):
            context.metadata["finish_reason"] = reason
            if reason == "max_iterations":
                context.metadata["max_turns_exceeded"] = True
