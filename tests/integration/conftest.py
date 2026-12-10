from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from alembic import command
from prismeval.api.app import create_app
from prismeval.config import Settings
from prismeval.db.engine import create_engine


@pytest.fixture(scope="session")
def integration_settings() -> Settings:
    settings = Settings()
    test_url = make_url(settings.test_database_url)
    dev_database = make_url(settings.database_url).database
    if not test_url.database or test_url.database in {
        dev_database,
        "prismeval",
        "postgres",
        "template0",
        "template1",
    }:
        pytest.fail("PRISMEVAL_TEST_DATABASE_URL must point to a separate test database")

    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", settings.test_database_url.replace("%", "%%"))
    command.upgrade(config, "head")
    return settings.model_copy(update={"database_url": settings.test_database_url})


@pytest.fixture(autouse=True)
async def engine(integration_settings: Settings) -> AsyncIterator[AsyncEngine]:
    database = create_engine(integration_settings.database_url)
    try:
        yield database
    finally:
        try:
            async with database.begin() as connection:
                await connection.execute(
                    text(
                        "TRUNCATE grade_results, trace_spans, trials, eval_runs, cases, datasets "
                        "RESTART IDENTITY CASCADE"
                    )
                )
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
