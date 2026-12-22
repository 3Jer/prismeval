from __future__ import annotations

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.cli import main
from prismeval.config import Settings
from prismeval.db.engine import create_session_factory
from prismeval.db.enums import GradeDimension, TrialStatus
from prismeval.db.models import GradeResult
from prismeval.scheduler.store import SchedulerStore

pytestmark = pytest.mark.integration


async def test_promote_once_under_concurrency(
    client: AsyncClient,
    engine: AsyncEngine,
    integration_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PRISMEVAL_DATABASE_URL", integration_settings.database_url)
    monkeypatch.setenv("TREEJCODE_API_KEY", "fixture-runtime-secret")
    config = {"harbor": {"agent": {"env_from_host": ["TREEJCODE_API_KEY"]}}}
    dataset = await client.post(
        "/api/v1/datasets",
        json={
            "name": "source",
            "version": "v1",
            "cases": [
                {
                    "external_id": "task",
                    "title": "title",
                    "prompt": "fix",
                    "tags": ["code"],
                    "input_payload": {"x": 1},
                }
            ],
        },
    )
    run = await client.post(
        "/api/v1/runs",
        json={
            "name": "test",
            "dataset_id": dataset.json()["id"],
            "runner_type": "harbor",
            "agent_name": "treejcode",
            "agent_config": config,
            "agent_version": "v1",
            "k": 2,
        },
    )
    run_id = run.json()["id"]
    saved = await client.get(f"/api/v1/runs/{run_id}")
    assert saved.json()["agent_config"] == config
    assert "fixture-runtime-secret" not in saved.text
    factory = create_session_factory(engine)
    store = SchedulerStore(factory)
    trial_ids = []
    for passed in (False, True):
        claim = await store.claim_next_trial("owner", 60)
        assert claim
        trial_ids.append(claim.trial_id)
        for before, after in [
            (TrialStatus.RUNNING, TrialStatus.GRADING),
            (TrialStatus.GRADING, TrialStatus.SUCCEEDED),
        ]:
            await store.transition_trial(
                claim.trial_id,
                worker_id="owner",
                attempt=claim.attempt,
                from_status=before,
                to_status=after,
            )
        async with factory() as session:
            session.add(
                GradeResult(
                    trial_id=claim.trial_id,
                    attempt=claim.attempt,
                    dimension=GradeDimension.OUTCOME,
                    grader_name="outcome",
                    passed=passed,
                    score=float(passed),
                    failure_tag=None if passed else "VerifierFailed",
                    details={"evidence_span_ids": ["abc"]},
                )
            )
            await session.commit()
    data = (await client.get(f"/api/runs/{run_id}/badcases")).json()
    assert data["total_failed_trials"] == 1
    assert data["groups"][0]["trials"][0]["evidence_span_ids"] == ["abc"]
    body = {
        "target_dataset_name": "reg",
        "target_dataset_version": "v1",
        "extra_tags": ["code", "new"],
    }

    async def promote(tid: UUID) -> dict:
        response = await client.post(f"/api/trials/{tid}/promote-badcase", json=body)
        assert response.status_code == 200
        return response.json()

    for invalid in (trial_ids[1], uuid4()):
        assert (
            await client.post(f"/api/trials/{invalid}/promote-badcase", json=body)
        ).status_code == 409
    results = await asyncio.gather(*(promote(trial_ids[0]) for _ in range(5)))
    assert sum(row["created"] for row in results) == 1
    assert len({row["case_id"] for row in results}) == 1
    assert not (await promote(trial_ids[0]))["created"]
    url = "/api/v1/datasets/" + results[0]["dataset_id"]
    assert (await client.get(url)).json()["metadata"]["kind"] == "regression"
    (case,) = (await client.get(url + "/cases")).json()["items"]
    assert case["tags"] == ["code", "badcase", "failure:VerifierFailed", "new"]
    assert case["input_payload"]["_badcase_source"]["source_trial_id"] == str(trial_ids[0])

    capsys.readouterr()
    assert (
        await asyncio.to_thread(
            main, ["badcases", run_id, "--failure-tag", "VerifierFailed", "--format", "json"]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == data
    args = [
        "promote-badcase",
        str(trial_ids[0]),
        "--target-dataset",
        "reg:v1",
        "--external-id",
        "custom",
        "--format",
        "json",
    ]
    for created in (True, False):
        assert await asyncio.to_thread(main, args) == 0
        promoted = json.loads(capsys.readouterr().out)
        assert promoted["created"] is created and promoted["external_id"] == "custom"
