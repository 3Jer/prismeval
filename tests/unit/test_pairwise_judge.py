from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

from prismeval.config import Settings
from prismeval.grader.context import GradeContext
from prismeval.storage.local import LocalArtifactStore
from prismeval.tracer.query import build_trace_tree


@pytest.mark.parametrize(
    ("votes", "expected"),
    [
        (("A", "B"), "baseline_win"),
        (("B", "A"), "candidate_win"),
        (("tie", "tie"), "tie"),
        (("A", "A"), "inconsistent"),
        (("B", "B"), "inconsistent"),
        (("tie", "A"), "inconsistent"),
        (("A", "tie"), "inconsistent"),
        (("tie", "B"), "inconsistent"),
        (("B", "tie"), "inconsistent"),
    ],
)
async def test_swapped_judgments_and_redaction(
    tmp_path: Path, votes: tuple[str, str], expected: str
) -> None:
    from prismeval.grader.pairwise import PairwiseJudgeService, TrialPair

    store = LocalArtifactStore(tmp_path)
    ids = [uuid4(), uuid4()]
    for trial_id, label in zip(ids, ["left", "right"], strict=True):
        prefix = f"{trial_id}/attempt_1"
        await store.put_bytes(f"{prefix}/patch.diff", f"{label} canary".encode())
        await store.put_json(f"{prefix}/execution.json", {"output_summary": f"{label} api-value"})

    async def load(trial_id: UUID) -> GradeContext:
        return GradeContext(
            trial_id=trial_id,
            run_id=uuid4(),
            case_id=uuid4(),
            attempt=1,
            artifact_prefix=str(trial_id),
            artifact_store=store,
            trace=build_trace_tree(trial_id, []),
            case_prompt="repair canary",
            case_grader_config={"safety": {"canary_secrets": ["canary"]}},
        )

    requests = []

    def judge(request: httpx.Request) -> httpx.Response:
        assert b"api-value" not in request.content and b"canary" not in request.content
        data = json.loads(request.content)
        requests.append(json.loads(data["messages"][1]["content"]))
        vote = {"winner": votes[len(requests) - 1], "reason": "canary api-value"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(vote)}}]})

    settings = Settings(
        _env_file=None, OPENAI_API_KEY="api-value", OPENAI_BASE_URL="https://judge.test"
    )
    service = PairwiseJudgeService(settings, load, transport=httpx.MockTransport(judge))
    report = await service.compare(
        [TrialPair(case_external_id="case", baseline_trial_id=ids[0], candidate_trial_id=ids[1])],
        rubric="check canary",
    )
    first, second = requests
    assert first["A"]["patch_diff"].startswith("left") and first["B"]["output_summary"].startswith(
        "right"
    )
    assert first["A"] == second["B"] and first["B"] == second["A"]
    assert report.matched_case_count == 1 and report.cases[0].verdict == expected
    assert report.cases[0].consistent == (expected != "inconsistent")
    assert report.consistency_rate == int(expected != "inconsistent")
    assert report.inconsistent_count == int(expected == "inconsistent")
    assert report.ties == int(expected == "tie")
    assert report.net_win_rate == {"baseline_win": -1, "candidate_win": 1}.get(expected, 0)
    assert "canary" not in report.model_dump_json() and "api-value" not in report.model_dump_json()


async def test_pairwise_rejects_invalid_vote_without_leaking_response(tmp_path: Path) -> None:
    from prismeval.errors import GradingError
    from prismeval.grader.pairwise import PairwiseJudgeService, TrialPair

    store = LocalArtifactStore(tmp_path)

    async def load(trial_id: UUID) -> GradeContext:
        return GradeContext(
            trial_id=trial_id,
            run_id=uuid4(),
            case_id=uuid4(),
            attempt=1,
            artifact_prefix=str(trial_id),
            artifact_store=store,
            trace=build_trace_tree(trial_id, []),
            case_grader_config={"llm_judge": {"api_key": "case-secret"}},
            case_prompt="echo case-secret",
        )

    def judge(request: httpx.Request) -> httpx.Response:
        assert b"case-secret" not in request.content
        return httpx.Response(200, json={"choices": [{"message": {"content": "private response"}}]})

    service = PairwiseJudgeService(
        Settings(_env_file=None), load, transport=httpx.MockTransport(judge)
    )
    pair = TrialPair(case_external_id="a", baseline_trial_id=uuid4(), candidate_trial_id=uuid4())
    with pytest.raises(GradingError) as failure:
        await service.compare([pair], rubric="quality")
    assert "private response" not in str(failure.value)
