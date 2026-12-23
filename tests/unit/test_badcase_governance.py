from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from prismeval.api.app import create_app
from prismeval.cli import _parser
from prismeval.db.enums import TrialStatus
from prismeval.db.models import Case, Trial
from prismeval.grader.base import TrialGradesResult


def test_loop_routes_and_cli() -> None:
    paths = create_app().openapi()["paths"]
    for prefix in ("/api", "/api/v1"):
        assert "get" in paths[prefix + "/runs/{run_id}/badcases"]
        assert "post" in paths[prefix + "/trials/{trial_id}/promote-badcase"]
        assert "post" in paths[prefix + "/analytics/pairwise-diff"]
    uid = str(uuid4())
    parser = _parser()
    assert parser.parse_args(["badcases", uid, "--failure-tag", "X"]).failure_tag == "X"
    args = parser.parse_args(
        ["promote-badcase", uid, "--target-dataset", "reg:v1", "--external-id", "foo"]
    )
    assert args.external_id == "foo"
    assert parser.parse_args(["pairwise-diff", uid, uid, "--rubric", "r"]).concurrency == 4


def test_grouping_filters_and_deduplicates_cases() -> None:
    from prismeval.analytics.badcases import BadcaseTrialItem, group_badcases, render_badcases

    run_id = uuid4()
    case_id = uuid4()
    trials = [
        BadcaseTrialItem(
            trial_id=uuid4(),
            case_id=case_id,
            case_external_id="a",
            case_title="A",
            sample_index=i,
            primary_failure_tag=tag,
            failure_tags=[tag] if tag else [],
            evidence_span_ids=["span1"],
            attribution_reason="reason",
            duration_ms=None,
            cost_usd=Decimal("0.1"),
        )
        for i, tag in enumerate([None, "B", "A", "B"])
    ]
    result = group_badcases(run_id, trials)
    assert [(g.failure_tag, g.count, g.case_count) for g in result.groups] == [
        ("B", 2, 1),
        ("A", 1, 1),
        ("Uncategorized", 1, 1),
    ]
    assert group_badcases(run_id, trials, "Uncategorized").total_failed_trials == 1
    assert group_badcases(run_id, trials, "Missing").groups == []
    for fmt in ("markdown", "table", "json"):
        assert "span1" in render_badcases(result, fmt)


@pytest.mark.parametrize(
    ("status", "passed", "expected"),
    [
        ("pending", None, False),
        ("succeeded", True, False),
        ("succeeded", None, False),
        ("succeeded", False, True),
        ("timeout", None, True),
        ("failed", None, True),
    ],
)
def test_failure_selection_and_provenance(status: str, passed: bool | None, expected: bool) -> None:
    from prismeval.analytics.badcases import is_badcase, regression_case

    source = Case(
        id=uuid4(),
        external_id="orig",
        title="title",
        prompt="help",
        tags=["a", "badcase"],
        input_payload={"harbor": {"task_path": "task"}},
        grader_config={"outcome": {}},
    )
    trial = Trial(id=uuid4(), case_id=source.id, run_id=uuid4(), status=TrialStatus(status))
    grades = TrialGradesResult(
        trial_id=trial.id,
        graded=passed is not None,
        overall_passed=passed,
        primary_failure_tag="SafetyViolation",
        evidence_span_ids=["s"],
    )
    assert is_badcase(trial, grades) is expected
    if expected:
        copy = regression_case(source, trial, grades, uuid4(), "custom", ["badcase", "extra"])
        assert copy.tags == ["a", "badcase", "failure:SafetyViolation", "extra"]
        assert copy.external_id == "custom" and copy.grader_config == source.grader_config
        assert copy.input_payload["_badcase_source"] == {
            "source_run_id": str(trial.run_id),
            "source_trial_id": str(trial.id),
            "primary_failure_tag": "SafetyViolation",
            "evidence_span_ids": ["s"],
        }
        assert "_badcase_source" not in source.input_payload


def test_ungraded_timeout_and_failed_trial_attribution() -> None:
    from prismeval.analytics.badcases import regression_case
    from prismeval.grader.query import build_trial_grades

    trial_id = uuid4()
    timeout_grades = build_trial_grades(
        trial_id,
        [],
        trial_status=TrialStatus.TIMEOUT,
        error_type="ExecutionTimeout",
    )
    assert not timeout_grades.graded
    assert timeout_grades.overall_passed is None
    assert timeout_grades.primary_failure_tag == "ExecutionTimeout"
    assert timeout_grades.failure_tags == ["ExecutionTimeout"]
    assert timeout_grades.attribution_reason == "Trial timed out (ExecutionTimeout)"

    failed_grades = build_trial_grades(
        trial_id,
        [],
        trial_status=TrialStatus.FAILED,
        error_type="FatalExecutionError",
        error_message="container crashed",
    )
    assert failed_grades.primary_failure_tag == "ExecutionError"
    assert failed_grades.failure_tags == ["ExecutionError"]
    assert (
        failed_grades.attribution_reason == "Trial failed (FatalExecutionError): container crashed"
    )

    pending_grades = build_trial_grades(trial_id, [], trial_status=TrialStatus.PENDING)
    assert pending_grades.primary_failure_tag is None
    assert pending_grades.failure_tags == []

    source = Case(
        id=uuid4(),
        external_id="slow-task",
        title="Slow Task",
        prompt="solve",
        tags=["bench"],
        input_payload={},
        grader_config={},
    )
    trial = Trial(
        id=trial_id,
        case_id=source.id,
        run_id=uuid4(),
        status=TrialStatus.TIMEOUT,
        error_type="ExecutionTimeout",
    )
    promoted = regression_case(source, trial, timeout_grades, uuid4(), "slow-task", [])
    assert promoted.tags == ["bench", "badcase", "failure:ExecutionTimeout"]
    assert promoted.input_payload["_badcase_source"]["primary_failure_tag"] == "ExecutionTimeout"
