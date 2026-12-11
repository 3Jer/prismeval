from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from time import perf_counter
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from prismeval.config import Settings
from prismeval.errors import FatalExecutionError, RetryableExecutionError
from prismeval.storage.base import ArtifactStore

from .artifacts import AttemptArtifactKeys, ExecutionArtifact, RunnerEventRecord
from .base import RunnerResult, TrialExecutionRequest

_CASE_FIELDS = {"system_prompt", "tools", "mcp_servers", "max_turns", "extra_messages"}
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_SUMMARY_LENGTH = 500


class ToolSpec(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    name: str = Field(min_length=1)
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    handler: Literal["static", "http"] = "static"
    static_response: Any = None
    http_url: str | None = None
    http_headers: dict[str, str] = Field(default_factory=dict)
    http_timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def require_webhook_url(self) -> ToolSpec:
        if self.handler == "http" and not self.http_url:
            raise ValueError("HTTP tools require http_url")
        return self


class McpHttpServerSpec(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    name: str = Field(min_length=1)
    url: str = Field(min_length=1)
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)


class ProtocolConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    mode: Literal["openai_chat"] = "openai_chat"
    base_url: str | None = None
    api_key: str | None = None
    api_key_env: str | None = None
    model: str = Field(min_length=1)
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    max_turns: int = Field(default=10, ge=1, le=100)
    request_timeout_seconds: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    tools: list[ToolSpec] = Field(default_factory=list)
    mcp_servers: list[McpHttpServerSpec] = Field(default_factory=list)
    extra_messages: list[dict[str, Any]] = Field(default_factory=list)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    extra_body: dict[str, Any] = Field(default_factory=dict)


class _ToolFunction(BaseModel):
    name: str = Field(min_length=1)
    arguments: str


class _ToolCall(BaseModel):
    id: str = Field(min_length=1)
    type: Literal["function"] = "function"
    function: _ToolFunction


class _Message(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[_ToolCall] | None = None
    refusal: str | None = None

    @model_validator(mode="after")
    def require_reply(self) -> _Message:
        if self.model_fields_set.isdisjoint({"content", "tool_calls", "refusal"}):
            raise ValueError("Assistant response needs content or tool calls")
        return self


class _Choice(BaseModel):
    message: _Message


class _TokenDetails(BaseModel):
    cached_tokens: int | None = Field(default=None, ge=0)


class _ChatUsage(BaseModel):
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    prompt_tokens_details: _TokenDetails | None = None
    cache_read_input_tokens: int | None = Field(default=None, ge=0)
    cost_usd: Decimal | None = None

    @property
    def cached_tokens(self) -> int:
        if self.prompt_tokens_details and self.prompt_tokens_details.cached_tokens is not None:
            return self.prompt_tokens_details.cached_tokens
        return self.cache_read_input_tokens or 0


class _Completion(BaseModel):
    model: str | None = None
    choices: list[_Choice] = Field(min_length=1)
    usage: _ChatUsage | None = None
    cost_usd: Decimal | None = None


class _McpTool(BaseModel):
    name: str = Field(min_length=1)
    description: str = ""
    input_schema: dict[str, Any] = Field(alias="inputSchema")


class _McpToolList(BaseModel):
    tools: list[_McpTool]


def _parse_config(request: TrialExecutionRequest) -> ProtocolConfig:
    agent = request.agent_config.get("protocol", {})
    case = request.input_payload.get("protocol", {})
    if not isinstance(agent, dict) or not isinstance(case, dict):
        raise FatalExecutionError("Protocol configuration must be an object")
    case_fields = {field: value for field, value in case.items() if field in _CASE_FIELDS}
    try:
        return ProtocolConfig.model_validate({**agent, **case_fields})
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
        suffix = f" ({fields})" if fields else ""
        raise FatalExecutionError(f"Invalid ProtocolRunner configuration{suffix}") from exc


async def _post(
    client: httpx.AsyncClient,
    url: str,
    body: dict[str, Any],
    *,
    headers: httpx.Headers | dict[str, str],
    timeout: float,
    service: str,
) -> httpx.Response:
    try:
        response = await client.post(url, json=body, headers=headers, timeout=timeout)
        response.raise_for_status()
    except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
        raise RetryableExecutionError(f"{service} failed ({type(exc).__name__})") from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        error_type = RetryableExecutionError if status in _RETRYABLE_STATUS else FatalExecutionError
        raise error_type(f"{service} returned HTTP {status}") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise FatalExecutionError(f"{service} failed ({type(exc).__name__})") from exc
    return response


async def _mcp_request(
    client: httpx.AsyncClient,
    server: McpHttpServerSpec,
    method: Literal["tools/list", "tools/call"],
    params: dict[str, Any],
) -> dict[str, Any]:
    request_id = uuid4().hex
    response = await _post(
        client,
        server.url,
        {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
        headers=server.headers,
        timeout=server.timeout_seconds,
        service="MCP HTTP",
    )
    try:
        body = response.json()
    except ValueError as exc:
        raise FatalExecutionError(f"Invalid MCP {method} response JSON") from exc
    if (
        not isinstance(body, dict)
        or body.get("jsonrpc") != "2.0"
        or body.get("id") != request_id
        or not isinstance(body.get("result"), dict)
        or "error" in body
    ):
        raise FatalExecutionError(f"Invalid MCP {method} response")
    return body["result"]


async def _discover_tools(
    client: httpx.AsyncClient, config: ProtocolConfig
) -> tuple[list[dict[str, Any]], dict[str, ToolSpec | McpHttpServerSpec]]:
    definitions: list[dict[str, Any]] = []
    routes: dict[str, ToolSpec | McpHttpServerSpec] = {}

    def register(
        name: str,
        description: str,
        parameters: dict[str, Any],
        route: ToolSpec | McpHttpServerSpec,
    ) -> None:
        if name in routes:
            raise FatalExecutionError(f"Duplicate protocol tool {name!r}")
        routes[name] = route
        definitions.append(
            {
                "type": "function",
                "function": {"name": name, "description": description, "parameters": parameters},
            }
        )

    for tool in config.tools:
        register(tool.name, tool.description, tool.parameters, tool)
    for server in config.mcp_servers:
        result = await _mcp_request(client, server, "tools/list", {})
        try:
            listing = _McpToolList.model_validate(result)
        except ValidationError as exc:
            raise FatalExecutionError("Invalid MCP tools/list response") from exc
        for tool in listing.tools:
            register(tool.name, tool.description, tool.input_schema, server)
    return definitions, routes


def _serialize_tool_content(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


async def _call_tool(
    client: httpx.AsyncClient,
    call: _ToolCall,
    routes: dict[str, ToolSpec | McpHttpServerSpec],
) -> tuple[str, bool]:
    name = call.function.name
    route = routes.get(name)
    if route is None:
        return f"Unknown tool {name!r}", True
    try:
        arguments = json.loads(call.function.arguments)
    except ValueError:
        return "Tool arguments must be a valid JSON object", True
    if not isinstance(arguments, dict):
        return "Tool arguments must be a valid JSON object", True

    if isinstance(route, McpHttpServerSpec):
        result = await _mcp_request(
            client, route, "tools/call", {"name": name, "arguments": arguments}
        )
        content = result.get("content")
        if not isinstance(content, list) or any(not isinstance(item, dict) for item in content):
            raise FatalExecutionError("Invalid MCP tools/call content")
        texts = [item["text"] for item in content if isinstance(item.get("text"), str)]
        return "\n".join(texts), result.get("isError") is True
    if route.handler == "static":
        return _serialize_tool_content(route.static_response), False

    assert route.http_url is not None  # Validated by ToolSpec.
    response = await _post(
        client,
        route.http_url,
        {"tool_name": name, "arguments": arguments},
        headers=route.http_headers,
        timeout=route.http_timeout_seconds,
        service="HTTP tool",
    )
    try:
        value = response.json()
    except ValueError:
        return response.text, False
    return _serialize_tool_content(value), False


class ProtocolRunner:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._settings = settings if settings is not None else Settings()
        self._client_factory = client_factory if client_factory is not None else httpx.AsyncClient

    @property
    def requires_sandbox(self) -> bool:
        return False

    async def run(
        self, request: TrialExecutionRequest, artifact_store: ArtifactStore
    ) -> RunnerResult:
        start = perf_counter()
        keys = AttemptArtifactKeys.for_attempt(request.artifact_prefix, request.attempt)
        execution = ExecutionArtifact(
            runner_type="protocol",
            run_id=request.run_id,
            trial_id=request.trial_id,
            attempt=request.attempt,
            exit_code=0,
            duration_ms=0,
        )
        seq = 0

        async def record(event_type: str, turn: int, payload: dict[str, Any]) -> None:
            nonlocal seq
            event = RunnerEventRecord(
                seq=seq + 1,
                event_type=event_type,
                timestamp=datetime.now(UTC),
                turn=turn,
                payload=payload,
            )
            await artifact_store.append_jsonl(keys.events_jsonl, event.model_dump(mode="json"))
            seq += 1
            execution.artifact_refs["events"] = keys.events_jsonl

        async def save_execution() -> None:
            execution.duration_ms = int((perf_counter() - start) * 1000)
            await artifact_store.put_json(keys.execution_json, execution.model_dump(mode="json"))

        try:
            config = _parse_config(request)
            async with self._client_factory() as client:
                await self._chat_loop(client, request.prompt, config, execution, record)
        except (FatalExecutionError, RetryableExecutionError) as exc:
            execution.exit_code = 1
            execution.error_type = type(exc).__name__
            execution.error_message = str(exc)
            await save_execution()
            raise
        await save_execution()
        return RunnerResult(
            **execution.model_dump(
                include={
                    "exit_code",
                    "duration_ms",
                    "input_tokens",
                    "output_tokens",
                    "cache_read_tokens",
                    "cost_usd",
                    "turn_count",
                    "output_summary",
                }
            ),
            metadata={**execution.metadata, "artifact_refs": execution.artifact_refs},
        )

    async def _chat_loop(
        self,
        client: httpx.AsyncClient,
        prompt: str,
        config: ProtocolConfig,
        execution: ExecutionArtifact,
        record: Callable[[str, int, dict[str, Any]], Awaitable[None]],
    ) -> None:
        base_url = config.base_url or self._settings.openai_base_url or "https://api.openai.com/v1"
        env_key = os.environ.get(config.api_key_env) if config.api_key_env else None
        api_key = config.api_key or env_key or self._settings.openai_api_key
        headers = httpx.Headers({"Authorization": f"Bearer {api_key}"} if api_key else {})
        headers.update(config.extra_headers)

        tools, routes = await _discover_tools(client, config)
        messages = []
        if config.system_prompt is not None:
            messages.append({"role": "system", "content": config.system_prompt})
        messages.extend(config.extra_messages)
        messages.append({"role": "user", "content": prompt})
        body = {**config.extra_body, "model": config.model, "messages": messages}
        if config.temperature is not None:
            body["temperature"] = config.temperature
        if config.max_tokens is not None:
            body["max_tokens"] = config.max_tokens
        if tools:
            body["tools"] = tools

        for turn in range(1, config.max_turns + 1):
            turn_payload: dict[str, Any] = {"model": config.model}
            if turn == 1:
                turn_payload["messages"] = messages
            await record("turn_start", turn, turn_payload)
            start = perf_counter()
            response = await _post(
                client,
                f"{base_url.rstrip('/')}/chat/completions",
                body,
                headers=headers,
                timeout=config.request_timeout_seconds,
                service="OpenAI Chat Completions",
            )
            latency_ms = int((perf_counter() - start) * 1000)
            try:
                completion = _Completion.model_validate_json(response.content)
            except ValidationError as exc:
                raise FatalExecutionError("Invalid OpenAI Chat Completions response") from exc

            usage = completion.usage or _ChatUsage()
            cost = usage.cost_usd if usage.cost_usd is not None else completion.cost_usd
            input_tokens = usage.prompt_tokens or 0
            output_tokens = usage.completion_tokens or 0
            cache_read_tokens = usage.cached_tokens
            execution.input_tokens += input_tokens
            execution.output_tokens += output_tokens
            execution.cache_read_tokens += cache_read_tokens
            execution.cost_usd += cost or Decimal("0")
            execution.turn_count = turn

            message = completion.choices[0].message
            calls = message.tool_calls or []
            await record(
                "llm_response",
                turn,
                {
                    "model": completion.model or config.model,
                    "latency_ms": latency_ms,
                    "message": message.content,
                    "tool_calls": [call.model_dump(mode="json") for call in calls],
                    "usage": {
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "cache_read_tokens": cache_read_tokens,
                        "cost_usd": str(cost) if cost is not None else None,
                    },
                },
            )
            if not calls:
                summary = message.content if message.content is not None else message.refusal
                execution.output_summary = (
                    summary[:_SUMMARY_LENGTH] if summary is not None else None
                )
                break

            messages.append(message.model_dump(mode="json", exclude_none=True))
            for call in calls:
                started = perf_counter()
                error = None
                try:
                    content, is_error = await _call_tool(client, call, routes)
                except (FatalExecutionError, RetryableExecutionError) as exc:
                    error = exc
                    content, is_error = str(exc), True
                await record(
                    "tool_result",
                    turn,
                    {
                        "tool_call_id": call.id,
                        "tool_name": call.function.name,
                        "content": content,
                        "is_error": is_error,
                        "latency_ms": int((perf_counter() - started) * 1000),
                    },
                )
                if error is not None:
                    raise error
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        else:
            execution.metadata["max_turns_reached"] = True

        await record("final", execution.turn_count, execution.metadata)

    async def cleanup(
        self, trial_id: UUID, artifact_prefix: str, *, attempt: int | None = None
    ) -> None:
        return None
