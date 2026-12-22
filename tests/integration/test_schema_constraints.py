from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.db.engine import create_session_factory, mysql_error_code
from prismeval.db.enums import GradeDimension, RunnerType, SpanType
from prismeval.db.models import Case, Dataset, EvalRun, GradeResult, TraceSpan, Trial
from prismeval.db.repositories import DatasetRepository, EvalRunRepository
from prismeval.errors import ValidationError

pytestmark = pytest.mark.integration


async def test_mysql_session_and_schema(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        assert (
            await connection.scalar(text("SELECT @@SESSION.transaction_isolation"))
            == "READ-COMMITTED"
        )
        assert await connection.scalar(text("SELECT @@SESSION.time_zone")) == "+00:00"
        assert (
            await connection.scalar(text("SELECT @@SESSION.collation_connection"))
            == "utf8mb4_0900_as_cs"
        )
        tables = await connection.execute(
            text(
                "SELECT table_name, engine, table_collation FROM information_schema.tables "
                "WHERE table_schema = DATABASE()"
            )
        )
        assert {name: (engine, collation) for name, engine, collation in tables} == {
            name: ("InnoDB", "utf8mb4_0900_as_cs")
            for name in (
                "alembic_version",
                "datasets",
                "cases",
                "eval_runs",
                "trials",
                "trace_spans",
                "grade_results",
            )
        }
        indexes = await connection.execute(
            text(
                "SELECT index_name, GROUP_CONCAT(column_name ORDER BY seq_in_index) "
                "FROM information_schema.statistics WHERE table_schema = DATABASE() "
                "AND table_name = 'trials' GROUP BY index_name"
            )
        )
        columns = dict(indexes.all())
        assert columns["ix_trials_claim"] == "status,created_at"
        assert columns["ix_trials_lease_reaper"] == "status,lease_expires_at"


async def test_case_ids_are_case_sensitive_and_prompts_allow_long_text(client: AsyncClient) -> None:
    prompt = "数据" * 12000
    response = await client.post(
        "/api/v1/datasets",
        json={
            "name": "case-sensitive",
            "version": "v1",
            "cases": [
                {"external_id": name, "title": name, "prompt": prompt}
                for name in ("CaseA", "casea")
            ],
        },
    )
    assert response.status_code == 201
    cases = (await client.get(f"/api/v1/datasets/{response.json()['id']}/cases")).json()["items"]
    assert {case["external_id"] for case in cases} == {"CaseA", "casea"}
    assert all(case["prompt"] == prompt for case in cases)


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
        # Use fixed microseconds so a rounded timestamp cannot pass by chance.
        created_at = datetime(2026, 1, 1, 0, 0, 0, 654321)
        await connection.execute(
            update(Trial).where(Trial.id == trial_id).values(created_at=created_at)
        )
        stored_creation = await connection.scalar(select(Trial.created_at))
        assert stored_creation.tzinfo is UTC
        assert stored_creation == created_at.replace(tzinfo=UTC)
        started_at = datetime(2026, 1, 1, 8, 0, 0, 123456, tzinfo=timezone(timedelta(hours=8)))
        span = {
            "started_at": started_at,
            "trial_id": trial_id,
            "trace_id": "a" * 32,
            "span_id": "b" * 16,
            "span_type": SpanType.TRIAL,
            "name": "trial",
            "payload_ref": "runs/example/events.jsonl#L1",
        }
        grade = {
            "trial_id": trial_id,
            "attempt": 0,
            "grader_name": "example",
            "dimension": GradeDimension.OUTCOME,
            "passed": True,
            "score": 0.8,
        }
        await connection.execute(insert(TraceSpan), [span])
        await connection.execute(insert(GradeResult), [grade])
        assert await connection.scalar(select(TraceSpan.payload_ref)) == span["payload_ref"]
        assert await connection.scalar(select(GradeResult.score)) == 0.8
        stored = await connection.scalar(select(TraceSpan.started_at))
        assert stored.tzinfo is UTC and stored == started_at.astimezone(UTC)

    for statement, errno in (
        (insert(TraceSpan).values(**span), 1062),
        (insert(GradeResult).values(**grade), 1062),
        (insert(TraceSpan).values(**{**span, "span_type": "invalid", "span_id": "c" * 16}), 3819),
        (insert(TraceSpan).values(**{**span, "trial_id": uuid4()}), 1452),
        (insert(GradeResult).values(**{**grade, "grader_name": "bad", "score": 1.1}), 3819),
        (delete(Case).where(Case.id == case_id), 1451),
        (delete(Dataset).where(Dataset.id == dataset_id), 1451),
    ):
        with pytest.raises(DBAPIError) as failure:
            async with engine.begin() as connection:
                await connection.execute(statement)
        assert mysql_error_code(failure.value) == errno

    async with engine.begin() as connection:
        await connection.execute(delete(EvalRun).where(EvalRun.id == run_id))
        for model in (Trial, TraceSpan, GradeResult):
            assert await connection.scalar(select(func.count()).select_from(model)) == 0
        await connection.execute(delete(Dataset).where(Dataset.id == dataset_id))
        assert await connection.scalar(select(func.count()).select_from(Case)) == 0


async def test_repo_rolls_back_unserializable_json(engine: AsyncEngine) -> None:
    async with create_session_factory(engine)() as session:
        repo = DatasetRepository(session)
        with pytest.raises(ValidationError, match="cannot be stored in MySQL"):
            await repo.create_dataset(name="bad", version="v1", metadata={"n": float("nan")})
        assert await repo.list_datasets() == ([], 0)


async def test_repositories_write_after_reads_in_same_session(engine: AsyncEngine) -> None:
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
        with pytest.raises(DBAPIError) as failure:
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
        assert mysql_error_code(failure.value) == 3819
        async with engine.connect() as connection:
            assert await connection.scalar(select(func.count()).select_from(EvalRun)) == 0
            assert await connection.scalar(select(func.count()).select_from(Trial)) == 0
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("ALTER TABLE trials DROP CONSTRAINT test_trial_limit"))
