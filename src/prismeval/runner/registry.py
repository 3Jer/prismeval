from __future__ import annotations

from prismeval.errors import RunnerNotFoundError

from .base import AgentRunner


class RunnerRegistry:
    def __init__(self) -> None:
        self._runners: dict[str, AgentRunner] = {}

    def register(self, runner_type: str, runner: AgentRunner) -> None:
        self._runners[runner_type] = runner

    def get(self, runner_type: str) -> AgentRunner:
        try:
            return self._runners[runner_type]
        except KeyError as exc:
            raise RunnerNotFoundError(f"Runner {runner_type!r} is not registered") from exc

    def registered_types(self) -> list[str]:
        return list(self._runners)
