from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from prismeval.config import Settings
from prismeval.db.engine import probe_database
from prismeval.db.repositories import DatasetRepository, EvalRunRepository
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.store import SchedulerStore

from .schemas.common import DependencyStatus, HealthResponse

_HEALTH_TIMEOUT = 2


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with session_factory() as session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session)]


def get_dataset_repository(session: Session) -> DatasetRepository:
    return DatasetRepository(session)


def get_run_repository(session: Session) -> EvalRunRepository:
    return EvalRunRepository(session)


DatasetRepo = Annotated[DatasetRepository, Depends(get_dataset_repository)]
RunRepo = Annotated[EvalRunRepository, Depends(get_run_repository)]


async def _postgres_status(engine: AsyncEngine) -> DependencyStatus:
    try:
        async with asyncio.timeout(_HEALTH_TIMEOUT):
            await probe_database(engine)
    except (OSError, SQLAlchemyError, TimeoutError):
        return "error"
    return "ok"


async def _redis_status(redis: Redis) -> DependencyStatus:
    try:
        async with asyncio.timeout(_HEALTH_TIMEOUT):
            return "ok" if await redis.ping() else "error"
    except (OSError, RedisError, TimeoutError):
        return "error"


async def get_health(request: Request) -> HealthResponse:
    postgres, redis = await asyncio.gather(
        _postgres_status(request.app.state.engine), _redis_status(request.app.state.redis)
    )
    return HealthResponse(
        status="ok" if postgres == redis == "ok" else "degraded",
        postgres=postgres,
        redis=redis,
    )


def get_scheduler_store(request: Request) -> SchedulerStore:
    return request.app.state.scheduler_store


def get_event_bus(request: Request) -> RunEventBus:
    return request.app.state.event_bus


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


Scheduler = Annotated[SchedulerStore, Depends(get_scheduler_store)]
EventBus = Annotated[RunEventBus, Depends(get_event_bus)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
