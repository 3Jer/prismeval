from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
import tarfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from prismeval.db.enums import (
    EvalRunStatus,
    GradeDimension,
    RunnerType,
    SpanStatus,
    SpanType,
    TrialStatus,
)
from prismeval.db.models import Case, Dataset, EvalRun, TraceSpan, Trial
from prismeval.db.repositories import EvalRunRepository
from prismeval.errors import ArtifactNotFoundError, ArtifactPathError, NotFoundError, StorageError
from prismeval.grader.base import GradeRecord
from prismeval.grader.query import current_grades
from prismeval.storage.base import ArtifactStore

from .metrics import summarize_run_data
from .schemas import PassMode, RunSummary

logger = logging.getLogger(__name__)

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
_CSV_COLUMNS = (
    "run_id",
    "run_name",
    "dataset",
    "agent_name",
    "agent_version",
    "runner_type",
    "pass_mode",
    "case_id",
    "case_external_id",
    "case_title",
    "trial_id",
    "sample_index",
    "status",
    "attempt",
    "graded",
    "passed",
    "primary_failure_tag",
    "outcome_score",
    "trajectory_score",
    "safety_score",
    "efficiency_score",
    "duration_ms",
    "turn_count",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cost_usd",
    "exit_code",
    "error_type",
    "error_message",
    "started_at",
    "finished_at",
)


class ExportFormat(StrEnum):
    JSON = "json"
    CSV = "csv"
    ARCHIVE = "archive"


class ExportedDataset(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    version: str
    description: str | None = None


class ExportedRun(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    dataset_id: UUID
    status: EvalRunStatus
    runner_type: RunnerType
    agent_name: str
    agent_version: str
    agent_config: dict[str, Any]
    k: int
    max_attempts: int
    timeout_seconds: int
    total_trials: int
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ExportedGrade(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attempt: int
    grader_name: str
    dimension: GradeDimension
    passed: bool
    score: float
    failure_tag: str | None
    reason: str | None
    details: dict[str, Any]
    created_at: datetime


class ExportedTrial(BaseModel):
    trial_id: UUID
    case_id: UUID
    case_external_id: str
    case_title: str
    case_tags: list[str]
    sample_index: int
    status: TrialStatus
    attempt: int
    max_attempts: int
    graded: bool
    passed: bool
    primary_failure_tag: str | None
    artifact_prefix: str
    artifact_keys: list[str]
    exit_code: int | None
    error_type: str | None
    error_message: str | None
    duration_ms: int | None
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cost_usd: Decimal
    turn_count: int
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    grades: list[ExportedGrade]


class ExportedSpan(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    trial_id: UUID
    trace_id: str
    span_id: str
    parent_span_id: str | None
    span_type: SpanType
    name: str
    status: SpanStatus
    model: str | None
    tool_name: str | None
    started_at: datetime
    ended_at: datetime | None
    latency_ms: int | None
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal
    attributes: dict[str, Any]
    payload_ref: str | None


class RunExportPayload(BaseModel):
    schema_version: int = 1
    exported_at: datetime
    pass_mode: PassMode
    run: ExportedRun
    dataset: ExportedDataset
    summary: RunSummary
    trials: list[ExportedTrial]


@dataclass(frozen=True, slots=True)
class ExportedFile:
    filename: str
    media_type: str
    content: bytes


class RunDeleteResult(BaseModel):
    run_id: UUID
    run_name: str
    status: EvalRunStatus
    deleted_trials: int
    deleted_artifact_files: int


def build_export_stem(run_name: str, run_id: UUID) -> str:
    slug = _SAFE_FILENAME_RE.sub("-", run_name).strip("-")[:48].strip("-")
    short_id = run_id.hex[:8]
    return f"run-{slug}-{short_id}" if slug else f"run-{short_id}"


def build_export_filename(run_name: str, run_id: UUID, export_format: ExportFormat) -> str:
    stem = build_export_stem(run_name, run_id)
    ext = {
        ExportFormat.JSON: "json",
        ExportFormat.CSV: "csv",
        ExportFormat.ARCHIVE: "tar.gz",
    }[export_format]
    return f"{stem}.{ext}"


def render_export_json(payload: RunExportPayload) -> bytes:
    data = payload.model_dump(mode="json")
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def render_export_csv(payload: RunExportPayload) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_CSV_COLUMNS)
    dataset_ref = f"{payload.dataset.name}:{payload.dataset.version}"
    for trial in payload.trials:
        scores: dict[GradeDimension, list[float]] = defaultdict(list)
        for grade in trial.grades:
            scores[grade.dimension].append(grade.score)

        def _dim_score(
            dim: GradeDimension, _scores: dict[GradeDimension, list[float]] = scores
        ) -> str:
            values = _scores.get(dim)
            if not values:
                return ""
            return f"{sum(values) / len(values):.6f}".rstrip("0").rstrip(".")

        writer.writerow(
            [
                str(payload.run.id),
                payload.run.name,
                dataset_ref,
                payload.run.agent_name,
                payload.run.agent_version,
                payload.run.runner_type.value,
                payload.pass_mode.value,
                str(trial.case_id),
                trial.case_external_id,
                trial.case_title,
                str(trial.trial_id),
                trial.sample_index,
                trial.status.value,
                trial.attempt,
                "true" if trial.graded else "false",
                "true" if trial.passed else "false",
                trial.primary_failure_tag or "",
                _dim_score(GradeDimension.OUTCOME),
                _dim_score(GradeDimension.TRAJECTORY),
                _dim_score(GradeDimension.SAFETY),
                _dim_score(GradeDimension.EFFICIENCY),
                "" if trial.duration_ms is None else trial.duration_ms,
                trial.turn_count,
                trial.input_tokens,
                trial.output_tokens,
                trial.cache_read_tokens,
                str(trial.cost_usd),
                "" if trial.exit_code is None else trial.exit_code,
                trial.error_type or "",
                trial.error_message or "",
                trial.started_at.isoformat() if trial.started_at else "",
                trial.finished_at.isoformat() if trial.finished_at else "",
            ]
        )
    return buffer.getvalue().encode("utf-8")


def _build_tar_gz(
    stem: str,
    manifest: dict[str, Any],
    run_json: bytes,
    trials_csv: bytes,
    spans_jsonl: bytes,
    artifacts: list[tuple[str, bytes]],
) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:

        def _add_bytes(rel_path: str, raw: bytes) -> None:
            info = tarfile.TarInfo(name=f"{stem}/{rel_path}")
            info.size = len(raw)
            archive.addfile(info, io.BytesIO(raw))

        _add_bytes(
            "manifest.json",
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
        _add_bytes("run.json", run_json)
        _add_bytes("trials.csv", trials_csv)
        _add_bytes("spans.jsonl", spans_jsonl)
        for key, raw in artifacts:
            _add_bytes(f"artifacts/{key}", raw)
    return buffer.getvalue()


def _dedupe_prefixes(run_prefix: str, trial_prefixes: tuple[str, ...]) -> list[str]:
    prefixes = [run_prefix]
    for prefix in trial_prefixes:
        normalized = prefix.strip("/")
        if not normalized or normalized == run_prefix or normalized.startswith(f"{run_prefix}/"):
            continue
        if normalized not in prefixes:
            prefixes.append(normalized)
    return prefixes


class RunDataService:
    def __init__(self, session: AsyncSession, artifact_store: ArtifactStore) -> None:
        self._session = session
        self._artifact_store = artifact_store

    async def export_run(
        self,
        run_id: UUID,
        export_format: ExportFormat = ExportFormat.JSON,
        pass_mode: PassMode = PassMode.OVERALL,
    ) -> ExportedFile:
        payload, spans, artifact_keys = await self._load_export_snapshot(
            run_id, pass_mode=pass_mode, include_spans=export_format == ExportFormat.ARCHIVE
        )
        filename = build_export_filename(payload.run.name, payload.run.id, export_format)
        if export_format == ExportFormat.JSON:
            content = await asyncio.to_thread(render_export_json, payload)
            return ExportedFile(
                filename=filename,
                media_type="application/json; charset=utf-8",
                content=content,
            )
        if export_format == ExportFormat.CSV:
            content = await asyncio.to_thread(render_export_csv, payload)
            return ExportedFile(
                filename=filename,
                media_type="text/csv; charset=utf-8",
                content=content,
            )

        artifacts: list[tuple[str, bytes]] = []
        for key in artifact_keys:
            try:
                artifacts.append((key, await self._artifact_store.get_bytes(key)))
            except (ArtifactNotFoundError, ArtifactPathError, StorageError) as exc:
                logger.warning("Skipped artifact %s during export of run %s: %s", key, run_id, exc)

        run_json = await asyncio.to_thread(render_export_json, payload)
        trials_csv = await asyncio.to_thread(render_export_csv, payload)
        spans_jsonl = "".join(
            json.dumps(span.model_dump(mode="json"), ensure_ascii=False) + "\n" for span in spans
        ).encode("utf-8")
        manifest = {
            "schema_version": 1,
            "exported_at": payload.exported_at.isoformat(),
            "run_id": str(payload.run.id),
            "run_name": payload.run.name,
            "dataset": f"{payload.dataset.name}:{payload.dataset.version}",
            "pass_mode": payload.pass_mode.value,
            "trial_count": len(payload.trials),
            "span_count": len(spans),
            "artifact_count": len(artifacts),
            "files": [
                "manifest.json",
                "run.json",
                "trials.csv",
                "spans.jsonl",
                *[f"artifacts/{key}" for key, _ in artifacts],
            ],
        }
        stem = build_export_stem(payload.run.name, payload.run.id)
        archive_bytes = await asyncio.to_thread(
            _build_tar_gz, stem, manifest, run_json, trials_csv, spans_jsonl, artifacts
        )
        return ExportedFile(
            filename=filename,
            media_type="application/gzip",
            content=archive_bytes,
        )

    async def delete_run(self, run_id: UUID) -> RunDeleteResult:
        deleted = await EvalRunRepository(self._session).delete_run(run_id)
        prefixes = _dedupe_prefixes(f"runs/{run_id}", deleted.artifact_prefixes)
        deleted_files = 0
        for prefix in prefixes:
            try:
                deleted_files += await self._artifact_store.delete_prefix(prefix)
            except (ArtifactPathError, StorageError) as exc:
                logger.warning(
                    "Artifact cleanup failed for run %s prefix %s: %s",
                    run_id,
                    prefix,
                    exc,
                )
        return RunDeleteResult(
            run_id=deleted.run_id,
            run_name=deleted.run_name,
            status=deleted.status,
            deleted_trials=deleted.deleted_trials,
            deleted_artifact_files=deleted_files,
        )

    async def _load_export_snapshot(
        self,
        run_id: UUID,
        *,
        pass_mode: PassMode,
        include_spans: bool,
    ) -> tuple[RunExportPayload, list[ExportedSpan], list[str]]:
        if (
            not self._session.in_transaction()
            and self._session.bind is not None
            and self._session.bind.dialect.name == "mysql"
        ):
            await self._session.connection(execution_options={"isolation_level": "REPEATABLE READ"})

        row = (
            await self._session.execute(
                select(EvalRun, Dataset)
                .join(Dataset, EvalRun.dataset_id == Dataset.id)
                .where(EvalRun.id == run_id)
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if row is None:
            raise NotFoundError(f"Run {run_id} not found")
        run, dataset = row

        trial_rows = list(
            await self._session.execute(
                select(Case, Trial)
                .join(Trial, Trial.case_id == Case.id)
                .where(Trial.run_id == run_id)
                .order_by(Case.external_id, Trial.sample_index, Trial.id)
                .execution_options(populate_existing=True)
            )
        )
        grades = list(
            await self._session.scalars(
                current_grades()
                .where(Trial.run_id == run_id)
                .execution_options(populate_existing=True)
            )
        )
        grade_records_by_trial: dict[UUID, list[GradeRecord]] = defaultdict(list)
        exported_grades_by_trial: dict[UUID, list[ExportedGrade]] = defaultdict(list)
        for grade in grades:
            grade_records_by_trial[grade.trial_id].append(GradeRecord.model_validate(grade))
            exported_grades_by_trial[grade.trial_id].append(ExportedGrade.model_validate(grade))

        summary = summarize_run_data(
            run,
            dataset,
            [(case, trial) for case, trial in trial_rows],
            grade_records_by_trial,
            pass_mode,
        )
        trial_summary_by_id = {
            item.trial_id: item for case_summary in summary.cases for item in case_summary.trials
        }

        spans: list[ExportedSpan] = []
        if include_spans and trial_rows:
            trial_ids = [trial.id for _, trial in trial_rows]
            span_rows = await self._session.scalars(
                select(TraceSpan)
                .where(TraceSpan.trial_id.in_(trial_ids))
                .order_by(TraceSpan.trial_id, TraceSpan.started_at, TraceSpan.span_id)
                .execution_options(populate_existing=True)
            )
            spans = [ExportedSpan.model_validate(span) for span in span_rows]

        trial_prefixes = tuple(
            trial.artifact_prefix for _, trial in trial_rows if trial.artifact_prefix
        )
        all_keys: list[str] = []
        seen_keys: set[str] = set()
        for prefix in _dedupe_prefixes(f"runs/{run_id}", trial_prefixes):
            try:
                keys = await self._artifact_store.list_keys(prefix)
            except (ArtifactPathError, StorageError) as exc:
                logger.warning(
                    "Could not list artifacts for run %s prefix %s: %s", run_id, prefix, exc
                )
                continue
            for key in keys:
                if key not in seen_keys:
                    seen_keys.add(key)
                    all_keys.append(key)
        all_keys.sort()

        exported_trials: list[ExportedTrial] = []
        for case, trial in trial_rows:
            tsum = trial_summary_by_id[trial.id]
            prefix = trial.artifact_prefix.strip("/")
            trial_keys = (
                [key for key in all_keys if key == prefix or key.startswith(f"{prefix}/")]
                if prefix
                else []
            )
            exported_trials.append(
                ExportedTrial(
                    trial_id=trial.id,
                    case_id=case.id,
                    case_external_id=case.external_id,
                    case_title=case.title,
                    case_tags=list(case.tags or []),
                    sample_index=trial.sample_index,
                    status=trial.status,
                    attempt=trial.attempt,
                    max_attempts=trial.max_attempts,
                    graded=tsum.graded,
                    passed=tsum.passed,
                    primary_failure_tag=tsum.primary_failure_tag,
                    artifact_prefix=trial.artifact_prefix,
                    artifact_keys=trial_keys,
                    exit_code=trial.exit_code,
                    error_type=trial.error_type,
                    error_message=trial.error_message,
                    duration_ms=trial.duration_ms,
                    input_tokens=trial.input_tokens,
                    output_tokens=trial.output_tokens,
                    cache_read_tokens=trial.cache_read_tokens,
                    cost_usd=trial.cost_usd,
                    turn_count=trial.turn_count,
                    started_at=trial.started_at,
                    finished_at=trial.finished_at,
                    created_at=trial.created_at,
                    grades=exported_grades_by_trial.get(trial.id, []),
                )
            )

        payload = RunExportPayload(
            exported_at=datetime.now(UTC),
            pass_mode=pass_mode,
            run=ExportedRun.model_validate(run),
            dataset=ExportedDataset.model_validate(dataset),
            summary=summary,
            trials=exported_trials,
        )
        return payload, spans, all_keys
