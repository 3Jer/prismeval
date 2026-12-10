from __future__ import annotations

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.db.enums import GradeDimension, SpanType
from prismeval.db.models import Case, Dataset, EvalRun, GradeResult, TraceSpan, Trial

pytestmark = pytest.mark.integration


async def test_migration_creates_tables_and_partial_indexes(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        tables = set(
            await connection.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            )
        )
        assert {
            "alembic_version",
            "datasets",
            "cases",
            "eval_runs",
            "trials",
            "trace_spans",
            "grade_results",
        } <= tables
        index_rows = await connection.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'trials'")
        )
        indexes = {name: definition for name, definition in index_rows}
        assert "(status, created_at) WHERE" in indexes["ix_trials_claim"]
        assert "'pending'" in indexes["ix_trials_claim"]
        assert "(status, lease_expires_at) WHERE" in indexes["ix_trials_lease_reaper"]
        assert "'running'" in indexes["ix_trials_lease_reaper"]
        assert "'grading'" in indexes["ix_trials_lease_reaper"]


async def test_trace_and_grade_constraints_and_cascades(
    engine: AsyncEngine, client: AsyncClient
) -> None:
    dataset_response = await client.post(
        "/api/v1/datasets",
        json={
            "name": "schema",
            "version": "v1",
            "cases": [{"external_id": "case", "title": "Example", "prompt": "Example"}],
        },
    )
    assert dataset_response.status_code == 201
    run_response = await client.post(
        "/api/v1/runs",
        json={
            "name": "schema",
            "dataset_id": dataset_response.json()["id"],
            "runner_type": "mock",
            "agent_name": "example",
            "agent_version": "v1",
        },
    )
    assert run_response.status_code == 201
    async with engine.begin() as connection:
        trial_id, run_id, case_id = (
            await connection.execute(select(Trial.id, Trial.run_id, Trial.case_id))
        ).one()
        dataset_id = await connection.scalar(select(Dataset.id))
        span = {
            "trial_id": trial_id,
            "trace_id": "a" * 32,
            "span_id": "b" * 16,
            "span_type": SpanType.TRIAL,
            "name": "trial",
            "payload_ref": "runs/example/events.jsonl#L1",
        }
        grade = {
            "trial_id": trial_id,
            "grader_name": "example",
            "dimension": GradeDimension.OUTCOME,
            "passed": True,
            "score": 1.0,
        }
        await connection.execute(insert(TraceSpan), [span])
        await connection.execute(insert(GradeResult), [grade])
        assert await connection.scalar(select(TraceSpan.payload_ref)) == span["payload_ref"]
        assert await connection.scalar(select(GradeResult.score)) == 1.0

    for statement in (
        insert(TraceSpan).values(**span),
        insert(GradeResult).values(**grade),
        insert(TraceSpan).values(**{**span, "span_type": "invalid", "span_id": "c" * 16}),
        insert(TraceSpan).values(**{**span, "trial_id": uuid4()}),
        insert(GradeResult).values(**{**grade, "grader_name": "bad", "score": 1.1}),
        delete(Case).where(Case.id == case_id),
        delete(Dataset).where(Dataset.id == dataset_id),
    ):
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(statement)

    async with engine.begin() as connection:
        await connection.execute(delete(EvalRun).where(EvalRun.id == run_id))
        for model in (Trial, TraceSpan, GradeResult):
            assert await connection.scalar(select(func.count()).select_from(model)) == 0
        await connection.execute(delete(Dataset).where(Dataset.id == dataset_id))
        assert await connection.scalar(select(func.count()).select_from(Case)) == 0


async def test_repositories_write_after_reads_in_same_session(engine: AsyncEngine) -> None:
    from prismeval.db.engine import create_session_factory
    from prismeval.db.enums import RunnerType
    from prismeval.db.repositories import DatasetRepository, EvalRunRepository

    sessions = create_session_factory(engine)
    async with sessions() as session:
        datasets = DatasetRepository(session)
        runs = EvalRunRepository(session)
        dataset = await datasets.create_dataset(name="reuse", version="v1")
        assert (await datasets.get_dataset(dataset.id)).case_count == 0

        case = await datasets.create_case(dataset.id, external_id="one", title="One", prompt="One")
        assert (await datasets.get_dataset(dataset.id)).case_count == 1
        run = await runs.create_run_with_trials(
            name="reuse",
            dataset_id=dataset.id,
            runner_type=RunnerType.MOCK,
            agent_name="example",
            agent_version="v1",
            case_ids=[case.id],
        )
        assert run.total_trials == 1


async def test_trial_insert_failure_rolls_back_prior_batch_and_run(
    engine: AsyncEngine, client: AsyncClient
) -> None:
    response = await client.post(
        "/api/v1/datasets",
        json={
            "name": "late-failure",
            "version": "v1",
            "cases": [{"external_id": "one", "title": "One", "prompt": "One"}],
        },
    )
    assert response.status_code == 201

    async with engine.begin() as connection:
        await connection.execute(
            text("ALTER TABLE trials ADD CONSTRAINT test_trial_limit CHECK (sample_index < 1000)")
        )
    try:
        with pytest.raises(IntegrityError):
            await client.post(
                "/api/v1/runs",
                json={
                    "name": "late-failure",
                    "dataset_id": response.json()["id"],
                    "runner_type": "mock",
                    "agent_name": "example",
                    "agent_version": "v1",
                    "k": 1001,
                },
            )
        async with engine.connect() as connection:
            assert await connection.scalar(select(func.count()).select_from(EvalRun)) == 0
            assert await connection.scalar(select(func.count()).select_from(Trial)) == 0
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("ALTER TABLE trials DROP CONSTRAINT test_trial_limit"))
