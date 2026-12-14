from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import delete
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from alembic import command
from prismeval.api.app import create_app
from prismeval.config import Settings
from prismeval.db.engine import create_engine
from prismeval.db.models import Case, Dataset, EvalRun, GradeResult, TraceSpan, Trial


@pytest.fixture(scope="session")
def _test_settings() -> Settings:
    settings = Settings()
    test_url = make_url(settings.test_database_url)
    dev_database = make_url(settings.database_url).database
    if not test_url.database or test_url.database.casefold() in {
        (dev_database or "").casefold(),
        "prismeval",
        "mysql",
        "information_schema",
        "performance_schema",
        "sys",
    }:
        pytest.fail("PRISMEVAL_TEST_DATABASE_URL must point to a separate test database")

    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", settings.test_database_url.replace("%", "%%"))
    command.upgrade(config, "head")
    return settings.model_copy(update={"database_url": settings.test_database_url})


@pytest.fixture
def integration_settings(_test_settings: Settings) -> Settings:
    return _test_settings.model_copy(update={"redis_key_prefix": f"prismeval:test:{uuid4().hex}"})


@pytest.fixture(autouse=True)
async def engine(integration_settings: Settings) -> AsyncIterator[AsyncEngine]:
    database = create_engine(integration_settings.database_url)
    try:
        yield database
    finally:
        try:
            async with database.begin() as connection:
                for model in (GradeResult, TraceSpan, Trial, EvalRun, Case, Dataset):
                    await connection.execute(delete(model))
        finally:
            await database.dispose()


@pytest.fixture
async def client(integration_settings: Settings) -> AsyncIterator[AsyncClient]:
    app = create_app(integration_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client


@pytest.fixture
async def redis_client(integration_settings: Settings) -> AsyncIterator[Redis]:
    async with Redis.from_url(integration_settings.redis_url) as redis:
        try:
            yield redis
        finally:
            async for key in redis.scan_iter(match=f"{integration_settings.redis_key_prefix}:*"):
                await redis.delete(key)
