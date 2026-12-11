from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from prismeval.config import Settings
from prismeval.db.enums import GradeDimension
from prismeval.errors import GradingError, ValidationError
from prismeval.grader.base import GradeItem
from prismeval.grader.context import GradeContext
from prismeval.storage.local import LocalArtifactStore
from prismeval.tracer.query import build_trace_tree


@pytest.fixture
def context(tmp_path: Path) -> GradeContext:

    trial_id = uuid4()
    return GradeContext(
        trial_id=trial_id,
        run_id=uuid4(),
        case_id=uuid4(),
        attempt=1,
        artifact_prefix="trial",
        trace=build_trace_tree(trial_id, [], view="flat"),
        artifact_store=LocalArtifactStore(tmp_path),
        case_prompt="Test task",
    )


async def test_llm_judge_skip_and_require_rubric(context: GradeContext) -> None:
    from prismeval.grader.llm_judge import LLMJudgeGrader

    judge = LLMJudgeGrader(Settings(_env_file=None))
    assert await judge.evaluate(context) is None
    context.grader_config["llm_judge"] = {"enabled": False, "rubric": "ignored"}
    assert await judge.evaluate(context) is None
    context.grader_config["llm_judge"] = {"enabled": True}
    with pytest.raises(ValidationError):
        await judge.evaluate(context)


async def test_judge_retries_and_parses_fenced_result(context: GradeContext) -> None:
    from prismeval.grader.llm_judge import LLMJudgeGrader

    context.grader_config["llm_judge"] = {
        "rubric": "grade this",
        "dimension": "trajectory",
        "base_url": "https://judge.example.test/custom",
    }
    statuses = iter([429, 503, 200])
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        status = next(statuses)
        if status != 200:
            return httpx.Response(status)
        content = {"score": 0.8, "reason": "Correct", "criteria_scores": {"correctness": 0.8}}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": f"```json\n{json.dumps(content)}\n```"}}],
                "usage": {"prompt_tokens": 35, "completion_tokens": 4, "total_tokens": 39},
            },
        )

    judge = LLMJudgeGrader(
        Settings(_env_file=None, OPENAI_BASE_URL="https://judge.example.test/v1"),
        transport=httpx.MockTransport(handle),
        retry_base_delay_seconds=0,
    )
    item = await judge.evaluate(context)
    assert item is not None and item.passed and item.score == 0.8
    assert item.dimension == GradeDimension.TRAJECTORY
    assert item.details["criteria_scores"] == {"correctness": 0.8}
    assert item.details["judge_usage"]["total_tokens"] == 39
    assert len(requests) == 3
    assert requests[-1].url.path == "/custom/chat/completions"
    assert "grade this" in requests[-1].content.decode()


@pytest.mark.parametrize(
    ("status", "content"),
    [
        (401, ""),
        (200, '{"score": NaN}'),
        (200, r'{"score": 1, "reason": "\ud800"}'),
        (500, ""),
        (None, ""),
    ],
)
@pytest.mark.parametrize("fail_open", [False, True])
async def test_judge_failures(
    context: GradeContext,
    status: int | None,
    content: str,
    fail_open: bool,
) -> None:
    from prismeval.grader.llm_judge import LLMJudgeGrader

    context.grader_config["llm_judge"] = {"rubric": "grade this", "fail_open": fail_open}
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert status is not None
        return httpx.Response(status, json={"choices": [{"message": {"content": content}}]})

    judge = LLMJudgeGrader(
        Settings(_env_file=None, OPENAI_API_KEY=None),
        transport=httpx.MockTransport(handle) if status is not None else None,
        retry_base_delay_seconds=0,
    )
    if fail_open:
        item = await judge.evaluate(context)
        assert item is not None and not item.passed and item.failure_tag == "JudgeError"
        assert item.details["fail_open"] and item.score == 0
    else:
        with pytest.raises(GradingError):
            await judge.evaluate(context)
    assert calls == {500: 3, 401: 1, 200: 1, None: 0}[status]


async def test_judge_rejects_an_unconfigured_origin_even_with_explicit_key(
    context: GradeContext,
) -> None:
    from prismeval.grader.llm_judge import LLMJudgeGrader

    context.grader_config["llm_judge"] = {
        "rubric": "grade",
        "base_url": "https://other.example.test/v1",
        "api_key": "fixture-key",
    }

    def reject_request(_: httpx.Request) -> httpx.Response:
        pytest.fail("Judge must validate its destination before sending trial evidence")

    judge = LLMJudgeGrader(
        Settings(_env_file=None, OPENAI_BASE_URL="https://judge.example.test/v1"),
        transport=httpx.MockTransport(reject_request),
    )
    with pytest.raises(ValidationError):
        await judge.evaluate(context)


async def test_judge_redacts_stored_canaries_after_regrade_override(context: GradeContext) -> None:
    from prismeval.grader.llm_judge import LLMJudgeGrader

    secret = "original-case-fixture"
    context.case_grader_config = {"safety": {"canary_secrets": [secret]}}
    context.grader_config = {"llm_judge": {"rubric": "grade"}}
    await context.artifact_store.put_json(
        "trial/attempt_1/execution.json",
        {"output_summary": f"Result: {secret}"},
    )

    def handle(request: httpx.Request) -> httpx.Response:
        assert secret.encode() not in request.content
        assert b"***REDACTED***" in request.content
        content = json.dumps({"score": 0.1, "reason": f"Reason: {secret}"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    grader = LLMJudgeGrader(Settings(_env_file=None), transport=httpx.MockTransport(handle))
    item = await grader.evaluate(context)
    assert item is not None and item.reason == "Reason: ***REDACTED***"


def test_attribution_priorities_and_aggregation() -> None:
    from prismeval.grader.attribution import AttributionEngine, summarize_grades

    items = [
        GradeItem(
            grader_name=dimension,
            dimension=dimension,
            passed=False,
            score=0,
            failure_tag=tag,
            details={"evidence_span_ids": evidence},
        )
        for dimension, tag, evidence in [
            ("outcome", "VerifierFailed", ["a"]),
            ("efficiency", "BudgetExceeded", ["b"]),
            ("trajectory", "InfiniteLoop", ["a", "b", "c"]),
            ("safety", "SafetyViolation", ["c", "d"]),
        ]
    ]
    items.extend(
        [
            GradeItem(
                grader_name="llm_judge", dimension=GradeDimension.OUTCOME, passed=True, score=0.8
            ),
            GradeItem(
                grader_name="second",
                dimension=GradeDimension.TRAJECTORY,
                passed=False,
                score=0.4,
                failure_tag="ToolArgError",
            ),
        ]
    )
    result = AttributionEngine().apply(items)
    summary = summarize_grades(items)
    assert result.contributing_tags == [
        "SafetyViolation",
        "InfiniteLoop",
        "ToolArgError",
        "VerifierFailed",
        "BudgetExceeded",
    ]
    assert not summary.passed and summary.primary_failure_tag == "SafetyViolation"
    assert summary.dimension_scores[GradeDimension.OUTCOME] == 0.4
    assert summary.evidence_span_ids == ["a", "b", "c", "d"]
    assert items[0].failure_tag == "VerifierFailed"
    assert items[0].details["attribution"] == result.model_dump()
