from __future__ import annotations

import csv
import io
import json
import tarfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from prismeval.analytics.run_data import (
    ExportFormat,
    RunDataService,
    build_export_filename,
)
from prismeval.api.app import create_app
from prismeval.api.deps import get_run_data_service
from prismeval.cli import _parser, _run_analytics_command
from prismeval.config import Settings
from prismeval.db.enums import (
    EvalRunStatus,
    GradeDimension,
    RunnerType,
    SpanStatus,
    SpanType,
    TrialStatus,
)
from prismeval.db.models import Case, Dataset, EvalRun, GradeResult, TraceSpan, Trial
from prismeval.db.repositories.eval_run import EvalRunRepository
from prismeval.errors import ConflictError, NotFoundError
from prismeval.storage.local import LocalArtifactStore


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _FakeSession:
    """Minimal async session double backing EvalRunRepository and RunDataService unit tests."""

    bind = None

    def __init__(
        self,
        *,
        run: EvalRun | None = None,
        dataset: Dataset | None = None,
        case_trials: list[tuple[Case, Trial]] | None = None,
        grades: list[GradeResult] | None = None,
        spans: list[TraceSpan] | None = None,
    ) -> None:
        self.run = run
        self.dataset = dataset
        self.case_trials = list(case_trials or [])
        self.grades = list(grades or [])
        self.spans = list(spans or [])
        self.deleted: list[Any] = []
        self.committed = 0
        self.rolled_back = 0

    def in_transaction(self) -> bool:
        return False

    async def execute(self, statement: Any) -> _FakeResult:
        sql = str(statement)
        if "FROM eval_runs JOIN datasets" in sql:
            if self.run is None or self.dataset is None:
                return _FakeResult([])
            return _FakeResult([(self.run, self.dataset)])
        if "FROM cases JOIN trials" in sql:
            return _FakeResult(list(self.case_trials))
        raise AssertionError(f"Unexpected execute SQL: {sql}")

    async def scalar(self, statement: Any) -> Any:
        sql = str(statement)
        if "FROM eval_runs" in sql:
            return self.run
        if "count(*)" in sql.lower() and "FROM trials" in sql:
            active = {TrialStatus.PENDING, TrialStatus.RUNNING, TrialStatus.GRADING}
            return sum(1 for _, trial in self.case_trials if trial.status in active)
        raise AssertionError(f"Unexpected scalar SQL: {sql}")

    async def scalars(self, statement: Any) -> list[Any]:
        sql = str(statement)
        if "trials.artifact_prefix" in sql:
            return [trial.artifact_prefix for _, trial in self.case_trials]
        if "FROM grade_results" in sql:
            return list(self.grades)
        if "FROM trace_spans" in sql:
            return list(self.spans)
        raise AssertionError(f"Unexpected scalars SQL: {sql}")

    async def delete(self, obj: Any) -> None:
        self.deleted.append(obj)
        if obj is self.run:
            self.run = None

    async def commit(self) -> None:
        self.committed += 1

    async def rollback(self) -> None:
        self.rolled_back += 1


def _build_fixture(
    status: EvalRunStatus = EvalRunStatus.COMPLETED,
    trial_status: TrialStatus = TrialStatus.SUCCEEDED,
    run_name: str = "Holdout / v15.4 Test!",
) -> tuple[EvalRun, Dataset, list[tuple[Case, Trial]], list[GradeResult], list[TraceSpan]]:
    now = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
    dataset_id = uuid4()
    run_id = uuid4()
    case_id = uuid4()
    trial_id = uuid4()

    dataset = Dataset(
        id=dataset_id,
        name="capability-bench-holdout",
        version="v1",
        description="Holdout benchmark",
        metadata_={},
        created_at=now,
        updated_at=now,
    )
    run = EvalRun(
        id=run_id,
        name=run_name,
        dataset_id=dataset_id,
        status=status,
        runner_type=RunnerType.HARBOR,
        agent_name="treejcode",
        agent_version="v15.4",
        agent_config={"harbor": {"agent": {"model_name": "deepseek-flash"}}},
        k=1,
        max_attempts=3,
        timeout_seconds=300,
        total_trials=1,
        metadata_={"suite": "holdout"},
        started_at=now,
        completed_at=now if status != EvalRunStatus.RUNNING else None,
        created_at=now,
        updated_at=now,
    )
    case = Case(
        id=case_id,
        dataset_id=dataset_id,
        external_id="case-alpha",
        title="Fix alpha bug, safely",
        prompt="Fix the bug",
        input_payload={},
        grader_config={},
        tags=["coding", "bugfix"],
        created_at=now,
        updated_at=now,
    )
    trial = Trial(
        id=trial_id,
        run_id=run_id,
        case_id=case_id,
        sample_index=0,
        status=trial_status,
        attempt=1,
        max_attempts=3,
        artifact_prefix=f"runs/{run_id}/trials/{trial_id}",
        exit_code=0 if trial_status == TrialStatus.SUCCEEDED else 1,
        error_type=None if trial_status == TrialStatus.SUCCEEDED else "ExecutionTimeout",
        error_message=None,
        duration_ms=12345,
        input_tokens=1000,
        output_tokens=250,
        cache_read_tokens=400,
        cost_usd=Decimal("0.012500"),
        turn_count=4,
        started_at=now,
        finished_at=now,
        created_at=now,
        updated_at=now,
    )
    grades = [
        GradeResult(
            id=uuid4(),
            trial_id=trial_id,
            attempt=1,
            grader_name="outcome",
            dimension=GradeDimension.OUTCOME,
            passed=True,
            score=1.0,
            failure_tag=None,
            reason="Verifier reward 1.0",
            details={"reward": 1.0},
            created_at=now,
        ),
        GradeResult(
            id=uuid4(),
            trial_id=trial_id,
            attempt=1,
            grader_name="trajectory",
            dimension=GradeDimension.TRAJECTORY,
            passed=True,
            score=0.95,
            failure_tag=None,
            reason="Clean trajectory",
            details={"turns": 4},
            created_at=now,
        ),
    ]
    spans = [
        TraceSpan(
            id=uuid4(),
            trial_id=trial_id,
            trace_id="a" * 32,
            span_id="b" * 16,
            parent_span_id=None,
            span_type=SpanType.LLM_CALL,
            name="llm.turn.1",
            status=SpanStatus.OK,
            model="deepseek-flash",
            tool_name=None,
            started_at=now,
            ended_at=now,
            latency_ms=420,
            input_tokens=1000,
            output_tokens=250,
            cache_read_tokens=400,
            cache_write_tokens=0,
            cost_usd=Decimal("0.012500"),
            attributes={"turn": 1},
            payload_ref=f"runs/{run_id}/trials/{trial_id}/attempt_1/trace_payloads.jsonl#L1",
            created_at=now,
        )
    ]
    return run, dataset, [(case, trial)], grades, spans


def test_build_export_filename_sanitizes_unsafe_characters() -> None:
    uid = UUID("b2acfe87-9871-431c-a7a9-25eb9a091763")
    assert (
        build_export_filename('My / Run "../test"', uid, ExportFormat.JSON)
        == "run-My-Run-test-b2acfe87.json"
    )
    assert build_export_filename("   !!!   ", uid, ExportFormat.ARCHIVE) == "run-b2acfe87.tar.gz"
    assert build_export_filename("eval-v1", uid, ExportFormat.CSV) == "run-eval-v1-b2acfe87.csv"


@pytest.mark.parametrize("status", [EvalRunStatus.PENDING, EvalRunStatus.RUNNING])
async def test_repository_delete_run_rejects_active_run(status: EvalRunStatus) -> None:
    run, dataset, case_trials, grades, spans = _build_fixture(status=status)
    session = _FakeSession(
        run=run, dataset=dataset, case_trials=case_trials, grades=grades, spans=spans
    )
    repo = EvalRunRepository(cast(AsyncSession, session))

    with pytest.raises(ConflictError):
        await repo.delete_run(run.id)
    assert session.deleted == []
    assert session.rolled_back == 1


async def test_repository_delete_run_rejects_active_trials_even_if_run_terminal() -> None:
    run, dataset, case_trials, grades, spans = _build_fixture(
        status=EvalRunStatus.CANCELLED, trial_status=TrialStatus.RUNNING
    )
    session = _FakeSession(
        run=run, dataset=dataset, case_trials=case_trials, grades=grades, spans=spans
    )
    repo = EvalRunRepository(cast(AsyncSession, session))

    with pytest.raises(ConflictError):
        await repo.delete_run(run.id)
    assert session.deleted == []


async def test_repository_delete_run_raises_not_found() -> None:
    session = _FakeSession(run=None)
    repo = EvalRunRepository(cast(AsyncSession, session))

    with pytest.raises(NotFoundError):
        await repo.delete_run(uuid4())


async def test_service_export_json_csv_and_archive(tmp_path: Path) -> None:
    run, dataset, case_trials, grades, spans = _build_fixture()
    trial = case_trials[0][1]
    store = LocalArtifactStore(tmp_path / "artifacts")
    await store.put_json(f"{trial.artifact_prefix}/attempt_1/execution.json", {"exit_code": 0})
    await store.put_bytes(f"{trial.artifact_prefix}/attempt_1/patch.diff", b"diff --git a/x b/x\n")

    session = _FakeSession(
        run=run, dataset=dataset, case_trials=case_trials, grades=grades, spans=spans
    )
    service = RunDataService(cast(AsyncSession, session), store)

    exported_json = await service.export_run(run.id, ExportFormat.JSON)
    assert exported_json.filename.endswith(".json")
    assert exported_json.media_type.startswith("application/json")
    parsed = json.loads(exported_json.content.decode("utf-8"))
    assert parsed["schema_version"] == 1
    assert parsed["run"]["id"] == str(run.id)
    assert parsed["dataset"]["name"] == "capability-bench-holdout"
    assert len(parsed["trials"]) == 1
    assert parsed["trials"][0]["passed"] is True
    assert sorted(parsed["trials"][0]["artifact_keys"]) == [
        f"{trial.artifact_prefix}/attempt_1/execution.json",
        f"{trial.artifact_prefix}/attempt_1/patch.diff",
    ]
    assert len(parsed["trials"][0]["grades"]) == 2

    exported_csv = await service.export_run(run.id, ExportFormat.CSV)
    assert exported_csv.filename.endswith(".csv")
    rows = list(csv.DictReader(io.StringIO(exported_csv.content.decode("utf-8"))))
    assert len(rows) == 1
    assert rows[0]["case_external_id"] == "case-alpha"
    assert rows[0]["case_title"] == "Fix alpha bug, safely"
    assert rows[0]["passed"] == "true"
    assert rows[0]["outcome_score"] == "1"
    assert rows[0]["trajectory_score"] == "0.95"
    assert rows[0]["duration_ms"] == "12345"

    exported_archive = await service.export_run(run.id, ExportFormat.ARCHIVE)
    assert exported_archive.filename.endswith(".tar.gz")
    assert exported_archive.media_type == "application/gzip"
    with tarfile.open(fileobj=io.BytesIO(exported_archive.content), mode="r:gz") as tar:
        names = set(tar.getnames())
        stem = exported_archive.filename.removesuffix(".tar.gz")
        assert f"{stem}/manifest.json" in names
        assert f"{stem}/run.json" in names
        assert f"{stem}/trials.csv" in names
        assert f"{stem}/spans.jsonl" in names
        assert f"{stem}/artifacts/{trial.artifact_prefix}/attempt_1/execution.json" in names
        assert f"{stem}/artifacts/{trial.artifact_prefix}/attempt_1/patch.diff" in names

        manifest = json.loads(tar.extractfile(f"{stem}/manifest.json").read().decode("utf-8"))
        assert manifest["trial_count"] == 1
        assert manifest["span_count"] == 1
        assert manifest["artifact_count"] == 2

        span_lines = tar.extractfile(f"{stem}/spans.jsonl").read().decode("utf-8").splitlines()
        assert len(span_lines) == 1
        assert json.loads(span_lines[0])["name"] == "llm.turn.1"

        patch_bytes = tar.extractfile(
            f"{stem}/artifacts/{trial.artifact_prefix}/attempt_1/patch.diff"
        ).read()
        assert patch_bytes == b"diff --git a/x b/x\n"


async def test_service_delete_run_clears_db_and_artifacts_only_for_target(tmp_path: Path) -> None:
    run, dataset, case_trials, grades, spans = _build_fixture(status=EvalRunStatus.COMPLETED)
    trial = case_trials[0][1]
    store = LocalArtifactStore(tmp_path / "artifacts")
    await store.put_bytes(f"{trial.artifact_prefix}/attempt_1/execution.json", b"{}")
    await store.put_bytes(f"{trial.artifact_prefix}/attempt_1/events.jsonl", b"{}\n")
    other_key = f"runs/{uuid4()}/trials/{uuid4()}/attempt_1/execution.json"
    await store.put_bytes(other_key, b'{"keep": true}')

    session = _FakeSession(
        run=run, dataset=dataset, case_trials=case_trials, grades=grades, spans=spans
    )
    service = RunDataService(cast(AsyncSession, session), store)

    result = await service.delete_run(run.id)
    assert result.run_id == run.id
    assert result.deleted_trials == 1
    assert result.deleted_artifact_files == 2
    assert session.committed == 1
    assert await store.list_keys(f"runs/{run.id}") == []
    assert await store.exists(other_key)


async def test_api_export_and_delete_endpoints(tmp_path: Path) -> None:
    run, dataset, case_trials, grades, spans = _build_fixture(status=EvalRunStatus.COMPLETED)
    trial = case_trials[0][1]
    store = LocalArtifactStore(tmp_path / "artifacts")
    await store.put_bytes(f"{trial.artifact_prefix}/attempt_1/execution.json", b"{}")
    session = _FakeSession(
        run=run, dataset=dataset, case_trials=case_trials, grades=grades, spans=spans
    )

    app = create_app()
    app.dependency_overrides[get_run_data_service] = lambda: RunDataService(
        cast(AsyncSession, session), store
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp_json = await client.get(f"/api/v1/runs/{run.id}/export?format=json")
        assert resp_json.status_code == 200
        assert "attachment; filename=" in resp_json.headers["content-disposition"]
        assert resp_json.json()["run"]["id"] == str(run.id)

        resp_csv = await client.get(f"/api/v1/runs/{run.id}/export?format=csv")
        assert resp_csv.status_code == 200
        assert resp_csv.headers["content-type"].startswith("text/csv")
        assert "case-alpha" in resp_csv.text

        resp_archive = await client.get(f"/api/v1/runs/{run.id}/export?format=archive")
        assert resp_archive.status_code == 200
        assert resp_archive.headers["content-type"] == "application/gzip"
        assert resp_archive.headers["content-disposition"].endswith('.tar.gz"')

        resp_delete = await client.delete(f"/api/v1/runs/{run.id}")
        assert resp_delete.status_code == 200
        assert resp_delete.json() == {
            "run_id": str(run.id),
            "run_name": run.name,
            "status": "completed",
            "deleted_trials": 1,
            "deleted_artifact_files": 1,
        }

        # Deleting again returns 404.
        resp_missing = await client.delete(f"/api/v1/runs/{run.id}")
        assert resp_missing.status_code == 404


async def test_api_delete_active_run_returns_409(tmp_path: Path) -> None:
    run, dataset, case_trials, grades, spans = _build_fixture(status=EvalRunStatus.RUNNING)
    store = LocalArtifactStore(tmp_path / "artifacts")
    session = _FakeSession(
        run=run, dataset=dataset, case_trials=case_trials, grades=grades, spans=spans
    )

    app = create_app()
    app.dependency_overrides[get_run_data_service] = lambda: RunDataService(
        cast(AsyncSession, session), store
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/v1/runs/{run.id}")
        assert resp.status_code == 409


def test_cli_parser_and_delete_requires_yes_non_interactive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    uid = str(uuid4())
    parser = _parser()
    export_args = parser.parse_args(
        ["export-run", uid, "--format", "archive", "--output", str(tmp_path / "out.tar.gz")]
    )
    assert export_args.format == "archive"
    assert export_args.output == tmp_path / "out.tar.gz"

    delete_args = parser.parse_args(["delete-run", uid, "--format", "json"])
    assert delete_args.yes is False
    assert delete_args.format == "json"

    class _FakeEngine:
        async def dispose(self) -> None:
            return None

    class _FakeStdin:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("prismeval.cli.create_engine", lambda _url: _FakeEngine())
    monkeypatch.setattr("prismeval.cli.create_session_factory", lambda _eng: lambda: None)
    monkeypatch.setattr("sys.stdin", _FakeStdin())

    import asyncio

    code = asyncio.run(_run_analytics_command(delete_args, Settings(artifact_dir=tmp_path)))
    assert code == 2
    assert "--yes" in capsys.readouterr().err
