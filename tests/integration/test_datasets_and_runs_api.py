from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.api.app import create_app
from prismeval.config import Settings

pytestmark = pytest.mark.integration


def case_data(external_id: str) -> dict[str, str]:
    return {"external_id": external_id, "title": "Example case", "prompt": "Solve the task"}


async def create_dataset(client: AsyncClient, name: str, *external_ids: str) -> str:
    response = await client.post(
        "/api/v1/datasets",
        json={"name": name, "version": "v1", "cases": [case_data(i) for i in external_ids]},
    )
    assert response.status_code == 201, response.text
    assert response.json()["case_count"] == len(external_ids)
    return response.json()["id"]


def run_data(dataset_id: str, k: int = 1) -> dict[str, str | int]:
    return {
        "name": "Example run",
        "dataset_id": dataset_id,
        "runner_type": "mock",
        "agent_name": "example",
        "agent_version": "v1",
        "k": k,
    }


async def test_health_probes_database_and_redis(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "redis": "ok"}


async def test_dataset_create_and_list_with_inline_cases(client: AsyncClient) -> None:
    dataset_id = await create_dataset(client, "first", "a", "b")
    await create_dataset(client, "second")
    duplicate = await client.post(
        "/api/v1/datasets", json={"name": "first", "version": "v1", "cases": [case_data("c")]}
    )
    assert duplicate.status_code == 409

    dataset = await client.get(f"/api/v1/datasets/{dataset_id}")
    assert dataset.status_code == 200
    assert dataset.json()["case_count"] == 2
    datasets = await client.get("/api/v1/datasets", params={"limit": 1, "offset": 1})
    page = datasets.json()
    assert page["total"] == 2
    assert page["limit"] == page["offset"] == 1
    assert len(page["items"]) == 1
    assert (await client.get(f"/api/v1/datasets/{uuid4()}")).status_code == 404


async def test_add_cases_and_roll_back_conflicting_batches(client: AsyncClient) -> None:
    dataset_id = await create_dataset(client, "cases")
    url = f"/api/v1/datasets/{dataset_id}/cases"

    single = await client.post(url, json=case_data("single"))
    assert single.status_code == 201
    assert single.json()["external_id"] == "single"
    assert (await client.post(url, json=case_data("single"))).status_code == 409

    batch = await client.post(
        f"{url}/batch", json={"cases": [case_data("batch-one"), case_data("batch-two")]}
    )
    assert batch.status_code == 201
    assert batch.json()["created"] == 2
    assert [case["external_id"] for case in batch.json()["items"]] == ["batch-one", "batch-two"]
    for external_ids in (["new", "single"], ["repeated", "repeated"]):
        response = await client.post(
            f"{url}/batch", json={"cases": [case_data(i) for i in external_ids]}
        )
        assert response.status_code == 409

    cases = await client.get(url)
    assert cases.json()["total"] == 3
    assert {case["external_id"] for case in cases.json()["items"]} == {
        "single",
        "batch-one",
        "batch-two",
    }
    assert (await client.get(f"/api/v1/datasets/{dataset_id}")).json()["case_count"] == 3
    assert (await client.post(f"{url}/batch", json={"cases": []})).status_code == 422


async def test_create_run_fans_out_all_samples(client: AsyncClient) -> None:
    dataset_id = await create_dataset(client, "fanout", "a", "b", "c")
    cases = (await client.get(f"/api/v1/datasets/{dataset_id}/cases")).json()["items"]
    case_ids = {case["id"] for case in cases}
    response = await client.post(
        "/api/v1/runs", json={**run_data(dataset_id, 4), "max_attempts": 5}
    )
    assert response.status_code == 201, response.text
    run = response.json()
    run_id = run["id"]
    assert run["total_trials"] == 12
    assert run["status"] == "pending"
    assert (await client.get(f"/api/v1/runs/{run_id}")).json() == run

    response = await client.get(f"/api/v1/runs/{run_id}/trials")
    assert response.status_code == 200
    page = response.json()
    assert page["total"] == len(page["items"]) == 12
    assert {(trial["case_id"], trial["sample_index"]) for trial in page["items"]} == {
        (case_id, sample) for case_id in case_ids for sample in range(4)
    }
    for trial in page["items"]:
        assert trial["status"] == "pending"
        assert trial["attempt"] == 0
        assert trial["max_attempts"] == 5
        assert trial["artifact_prefix"] == f"runs/{run_id}/trials/{trial['id']}"

    response = await client.get(
        f"/api/v1/runs/{run_id}/trials",
        params={"case_id": min(case_ids), "status": "pending", "limit": 2, "offset": 1},
    )
    assert response.json()["total"] == 4
    assert len(response.json()["items"]) == 2
    runs = await client.get("/api/v1/runs", params={"dataset_id": dataset_id, "status": "pending"})
    assert runs.json()["items"] == [run]
    assert (await client.get("/api/v1/runs", params={"status": "failed"})).json()["total"] == 0
    assert (await client.get(f"/api/v1/runs/{uuid4()}/trials")).status_code == 404


async def test_create_run_with_case_subset_deduplicates_ids(client: AsyncClient) -> None:
    dataset_id = await create_dataset(client, "subset", "a", "b", "c")
    cases = (await client.get(f"/api/v1/datasets/{dataset_id}/cases")).json()["items"]
    first, second = (case["id"] for case in cases[:2])
    response = await client.post(
        "/api/v1/runs", json={**run_data(dataset_id, 3), "case_ids": [first, second, first]}
    )
    assert response.status_code == 201, response.text
    run = response.json()
    assert run["total_trials"] == 6
    trials = (await client.get(f"/api/v1/runs/{run['id']}/trials")).json()["items"]
    assert len(trials) == 6
    assert {trial["status"] for trial in trials} == {"pending"}
    assert {trial["case_id"] for trial in trials} == {first, second}


async def test_invalid_case_selection_leaves_no_runs_or_trials(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    empty = await create_dataset(client, "empty")
    dataset_id = await create_dataset(client, "valid", "a")
    other = await create_dataset(client, "other", "b")
    other_case = (await client.get(f"/api/v1/datasets/{other}/cases")).json()["items"][0]["id"]

    for data in (
        run_data(empty),
        {**run_data(dataset_id), "case_ids": [other_case]},
        {**run_data(dataset_id), "case_ids": [str(uuid4())]},
        {**run_data(dataset_id), "case_ids": []},
    ):
        assert (await client.post("/api/v1/runs", json=data)).status_code == 422

    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM eval_runs")) == 0
        assert await connection.scalar(text("SELECT count(*) FROM trials")) == 0


async def test_health_reports_redis_failure(integration_settings: Settings, tmp_path: Path) -> None:
    app = create_app(
        integration_settings.model_copy(update={"redis_url": f"unix://{tmp_path}/missing.sock"})
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "ok", "redis": "error"}


@pytest.mark.parametrize(
    "body",
    [
        rb'{"name":"bad\u0000name","version":"v1"}',
        rb'{"name":"bad-metadata","version":"v1","metadata":{"nested":["\u0000"]}}',
        rb'{"name":"bad-number","version":"v1","metadata":{"number":1e999}}',
        rb'{"name":"bad-key","version":"v1","metadata":{"nested":[{"\u0000":1}]}}',
    ],
)
async def test_rejects_invalid_dataset_values(client: AsyncClient, body: bytes) -> None:
    response = await client.post(
        "/api/v1/datasets", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert (await client.get("/api/v1/datasets")).json()["total"] == 0


@pytest.mark.parametrize(
    "extra",
    [
        rb'"tags":["\u0000"]',
        rb'"input_payload":{"nested":[{"value":-1e999}]}',
        rb'"grader_config":{"weight":NaN}',
        rb'"grader_config":{"weight":Infinity}',
    ],
)
async def test_rejects_invalid_case_values(client: AsyncClient, extra: bytes) -> None:
    dataset_id = await create_dataset(client, "invalid-case")
    url = f"/api/v1/datasets/{dataset_id}/cases"
    body = b'{"external_id":"a","title":"case","prompt":"test",' + extra + b"}"
    response = await client.post(url, content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert (await client.get(url)).json()["total"] == 0


@pytest.mark.parametrize("parameter", ["limit", "offset"])
async def test_rejects_pagination_outside_bigint(client: AsyncClient, parameter: str) -> None:
    response = await client.get("/api/v1/datasets", params={parameter: str(2**63)})
    assert response.status_code == 422


async def test_large_case_selection_returns_validation_error(client: AsyncClient) -> None:
    dataset_id = await create_dataset(client, "large-selection", "one")
    response = await client.post(
        "/api/v1/runs",
        json={**run_data(dataset_id), "case_ids": [str(uuid4()) for _ in range(33_000)]},
    )

    assert response.status_code == 422
    assert (await client.get("/api/v1/runs")).json()["total"] == 0
