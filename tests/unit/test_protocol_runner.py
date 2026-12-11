from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from prismeval.config import Settings
from prismeval.errors import FatalExecutionError, RetryableExecutionError
from prismeval.runner.base import TrialExecutionRequest
from prismeval.runner.protocol_runner import ProtocolRunner
from prismeval.storage.local import LocalArtifactStore


@pytest.fixture
def request_data() -> TrialExecutionRequest:
    return TrialExecutionRequest(
        run_id=uuid4(),
        trial_id=uuid4(),
        case_id=uuid4(),
        case_external_id="case-1",
        sample_index=0,
        attempt=2,
        prompt="Summarize the inventory",
        agent_name="inventory",
        agent_version="v1",
        agent_config={"protocol": {"base_url": "https://chat.test/v1/", "model": "test-model"}},
        artifact_prefix="trial",
        timeout_seconds=120,
    )


def _runner(
    respond: Callable[[httpx.Request], httpx.Response], settings: Settings | None = None
) -> ProtocolRunner:
    return ProtocolRunner(
        settings=settings,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )


def _call(name: str, arguments: str) -> dict[str, Any]:
    return {
        "id": f"call_{name}",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _chat(
    *,
    calls: list[dict[str, Any]] | None = None,
    content: str | None = None,
    usage: dict[str, Any] | None = None,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "resolved-model",
            "choices": [
                {"message": {"role": "assistant", "content": content, "tool_calls": calls}}
            ],
            "usage": usage,
        },
    )


async def test_multiturn_static_webhook_and_mcp(
    request_data: TrialExecutionRequest, tmp_path: Path
) -> None:
    request_data.agent_config["protocol"].update(
        {
            "api_key": "chat-key",
            "tools": [
                {"name": "warehouse_count", "static_response": {"count": 3}},
                {
                    "name": "delivery",
                    "handler": "http",
                    "http_url": "https://tool.test/webhook",
                    "http_headers": {"x-tool-key": "tool-key"},
                },
            ],
            "mcp_servers": [
                {"name": "inventory", "url": "https://tool.test/mcp", "headers": {"x-mcp": "mcp"}}
            ],
        }
    )
    chat_requests: list[dict[str, Any]] = []
    response_text = "The inventory contains three cases. " * 100

    def respond(http_request: httpx.Request) -> httpx.Response:
        payload = json.loads(http_request.content)
        if http_request.url.path == "/mcp":
            assert http_request.headers["x-mcp"] == "mcp"
            assert "authorization" not in http_request.headers
            assert payload["jsonrpc"] == "2.0"
            if payload["method"] == "tools/list":
                assert payload["params"] == {}
                result = {
                    "tools": [
                        {
                            "name": "inventory_check",
                            "description": "Check the inventory",
                            "inputSchema": {"type": "object", "properties": {"count": {}}},
                        }
                    ]
                }
            else:
                assert payload["method"] == "tools/call"
                assert payload["params"] == {
                    "name": "inventory_check",
                    "arguments": {"count": 3},
                }
                result = {
                    "content": [
                        {"type": "text", "text": "Count verified"},
                        {"type": "text", "text": "Report ready"},
                    ]
                }
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result}
            )
        if http_request.url.path == "/webhook":
            assert http_request.headers["x-tool-key"] == "tool-key"
            assert "authorization" not in http_request.headers
            assert payload == {"tool_name": "delivery", "arguments": {"day": "Monday"}}
            return httpx.Response(200, json={"status": "arrived"})
        assert str(http_request.url) == "https://chat.test/v1/chat/completions"
        assert http_request.headers["authorization"] == "Bearer chat-key"
        assert payload["model"] == "test-model"
        assert {tool["function"]["name"] for tool in payload["tools"]} == {
            "delivery",
            "warehouse_count",
            "inventory_check",
        }
        chat_requests.append(payload)
        if len(chat_requests) == 1:
            assert payload["messages"] == [{"role": "user", "content": request_data.prompt}]
            return _chat(
                calls=[_call("warehouse_count", "{}"), _call("delivery", '{"day":"Monday"}')],
                usage={
                    "prompt_tokens": 12,
                    "completion_tokens": 5,
                    "prompt_tokens_details": {"cached_tokens": 2},
                    "cost_usd": 0.01,
                },
            )
        if len(chat_requests) == 2:
            assert payload["messages"][-3]["role"] == "assistant"
            assert json.loads(payload["messages"][-2]["content"]) == {"count": 3}
            assert payload["messages"][-2]["tool_call_id"] == "call_warehouse_count"
            assert json.loads(payload["messages"][-1]["content"]) == {"status": "arrived"}
            return _chat(
                calls=[_call("inventory_check", '{"count":3}')],
                usage={"prompt_tokens": 20, "completion_tokens": 7, "cache_read_input_tokens": 3},
            )
        assert payload["messages"][-1] == {
            "role": "tool",
            "tool_call_id": "call_inventory_check",
            "content": "Count verified\nReport ready",
        }
        return _chat(
            content=response_text,
            usage={"prompt_tokens": 40, "completion_tokens": 10, "cost_usd": "0.001"},
        )

    store = LocalArtifactStore(tmp_path)
    runner = _runner(respond)
    assert not runner.requires_sandbox
    result = await runner.run(request_data, store)
    await runner.cleanup(request_data.trial_id, request_data.artifact_prefix, attempt=2)

    assert result.turn_count == 3
    assert result.input_tokens == 72
    assert result.output_tokens == 22
    assert result.cache_read_tokens == 5
    assert result.cost_usd == Decimal("0.011")
    assert result.output_summary and len(result.output_summary) < len(response_text)

    events_key = "trial/attempt_2/events.jsonl"
    events = await store.read_jsonl(events_key)
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    assert all(event["timestamp"].endswith("Z") for event in events)
    llm_events = [event for event in events if event["event_type"] == "llm_response"]
    assert [event["turn"] for event in llm_events] == [1, 2, 3]
    assert llm_events[0]["payload"]["model"] == "resolved-model"
    assert llm_events[0]["payload"]["latency_ms"] >= 0
    assert llm_events[-1]["payload"]["message"] == response_text
    tool_events = [event for event in events if event["event_type"] == "tool_result"]
    assert [event["payload"]["is_error"] for event in tool_events] == [False, False, False]
    execution = await store.get_json("trial/attempt_2/execution.json")
    assert execution["runner_type"] == "protocol"
    assert execution["run_id"] == str(request_data.run_id)
    assert execution["trial_id"] == str(request_data.trial_id)
    assert execution["attempt"] == 2
    assert execution["turn_count"] == 3
    assert execution["cost_usd"] == "0.011"
    assert execution["artifact_refs"] == {"events": events_key}


async def test_tool_argument_errors_are_fed_back_until_turn_limit(
    request_data: TrialExecutionRequest, tmp_path: Path
) -> None:
    request_data.input_payload["protocol"] = {
        "max_turns": 2,
        "tools": [{"name": "known"}],
    }
    count = 0

    def respond(http_request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        if count == 2:
            messages = json.loads(http_request.content)["messages"]
            assert messages[-2]["role"] == messages[-1]["role"] == "tool"
            assert "unknown" in messages[-2]["content"].lower()
            assert "json" in messages[-1]["content"].lower()
        return _chat(calls=[_call("missing", "{}"), _call("known", "{")])

    store = LocalArtifactStore(tmp_path)
    result = await _runner(respond).run(request_data, store)
    assert count == result.turn_count == 2
    assert result.metadata["max_turns_reached"] is True
    events = await store.read_jsonl("trial/attempt_2/events.jsonl")
    tool_events = [event for event in events if event["event_type"] == "tool_result"]
    assert len(tool_events) == 4
    assert all(event["payload"]["is_error"] for event in tool_events)


async def test_case_config_can_change_messages_but_keeps_agent_connection(
    request_data: TrialExecutionRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRISMEVAL_TEST_CHAT_KEY", "env-chat-key")
    request_data.agent_config["protocol"].update(
        {
            "api_key_env": "PRISMEVAL_TEST_CHAT_KEY",
            "extra_headers": {"x-provider": "agent"},
            "temperature": 0.2,
            "max_tokens": 123,
            "extra_body": {"seed": 7},
        }
    )
    request_data.input_payload["protocol"] = {
        "base_url": "https://unrequested.test",
        "api_key": "case-key",
        "api_key_env": "CASE_ENV",
        "extra_headers": {"x-provider": "case"},
        "model": "case-model",
        "system_prompt": "Use only known inventory data.",
        "extra_messages": [{"role": "assistant", "content": "Inventory loaded."}],
    }

    def respond(http_request: httpx.Request) -> httpx.Response:
        assert str(http_request.url) == "https://chat.test/v1/chat/completions"
        assert http_request.headers["authorization"] == "Bearer env-chat-key"
        assert http_request.headers["x-provider"] == "agent"
        payload = json.loads(http_request.content)
        assert payload["model"] == "test-model"
        assert payload["temperature"] == 0.2
        assert payload["max_tokens"] == 123
        assert payload["seed"] == 7
        assert payload["messages"] == [
            {"role": "system", "content": "Use only known inventory data."},
            {"role": "assistant", "content": "Inventory loaded."},
            {"role": "user", "content": request_data.prompt},
        ]
        return _chat(content="Done")

    result = await _runner(respond).run(request_data, LocalArtifactStore(tmp_path))
    assert result.output_summary == "Done"


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (429, RetryableExecutionError),
        (503, RetryableExecutionError),
        (401, FatalExecutionError),
    ],
)
async def test_http_status_classification(
    request_data: TrialExecutionRequest,
    tmp_path: Path,
    status: int,
    error_type: type[Exception],
) -> None:
    store = LocalArtifactStore(tmp_path)
    with pytest.raises(error_type, match=str(status)):
        await _runner(lambda _: httpx.Response(status)).run(request_data, store)
    execution = await store.get_json("trial/attempt_2/execution.json")
    assert execution["error_type"] == error_type.__name__
    assert execution["exit_code"] == 1


async def test_unusable_chat_response_is_fatal(
    request_data: TrialExecutionRequest, tmp_path: Path
) -> None:
    with pytest.raises(FatalExecutionError, match="response"):
        await _runner(lambda _: httpx.Response(200, json={"choices": []})).run(
            request_data, LocalArtifactStore(tmp_path)
        )


async def test_webhook_failure_is_recorded_before_retry(
    request_data: TrialExecutionRequest, tmp_path: Path
) -> None:
    request_data.agent_config["protocol"]["tools"] = [
        {"name": "delivery", "handler": "http", "http_url": "https://tool.test/webhook"}
    ]

    def respond(http_request: httpx.Request) -> httpx.Response:
        if http_request.url.host == "tool.test":
            return httpx.Response(503)
        return _chat(calls=[_call("delivery", "{}")])

    store = LocalArtifactStore(tmp_path)
    with pytest.raises(RetryableExecutionError, match="503"):
        await _runner(respond).run(request_data, store)
    events = await store.read_jsonl("trial/attempt_2/events.jsonl")
    assert events[-1]["event_type"] == "tool_result"
    payload = events[-1]["payload"]
    assert payload["tool_call_id"] == "call_delivery"
    assert payload["is_error"] is True
    assert "503" in payload["content"]


async def test_mcp_tool_name_conflict_is_fatal(
    request_data: TrialExecutionRequest, tmp_path: Path
) -> None:
    request_data.agent_config["protocol"].update(
        {
            "tools": [{"name": "inventory_check"}],
            "mcp_servers": [{"name": "inventory", "url": "https://mcp.test"}],
        }
    )

    def respond(http_request: httpx.Request) -> httpx.Response:
        assert http_request.url.host == "mcp.test"
        payload = json.loads(http_request.content)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"tools": [{"name": "inventory_check", "inputSchema": {}}]},
            },
        )

    with pytest.raises(FatalExecutionError, match="inventory_check"):
        await _runner(respond).run(request_data, LocalArtifactStore(tmp_path))


async def test_missing_agent_model_is_fatal(
    request_data: TrialExecutionRequest, tmp_path: Path
) -> None:
    del request_data.agent_config["protocol"]["model"]
    request_data.input_payload["protocol"] = {"model": "case-model"}

    def respond(_: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid configuration must fail before making requests")

    with pytest.raises(FatalExecutionError, match="model"):
        await _runner(respond).run(request_data, LocalArtifactStore(tmp_path))
