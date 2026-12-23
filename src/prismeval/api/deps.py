from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from prismeval.analytics.badcases import BadcaseService
from prismeval.analytics.run_data import RunDataService
from prismeval.analytics.service import AnalyticsService
from prismeval.config import Settings
from prismeval.db.engine import probe_database
from prismeval.db.repositories import DatasetRepository, EvalRunRepository
from prismeval.grader.pairwise import PairwiseJudgeService
from prismeval.grader.pipeline import DefaultGraderPipeline
from prismeval.grader.query import GradeQueryService
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.store import SchedulerStore
from prismeval.storage.base import ArtifactStore
from prismeval.tracer import TraceQueryService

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


def get_analytics_service(session: Session) -> AnalyticsService:
    return AnalyticsService(session)


Analytics = Annotated[AnalyticsService, Depends(get_analytics_service)]


def get_artifact_store(request: Request) -> ArtifactStore:
    return request.app.state.artifact_store


ArtifactStoreDep = Annotated[ArtifactStore, Depends(get_artifact_store)]


def get_trace_query_service(
    session: Session, artifact_store: ArtifactStoreDep
) -> TraceQueryService:
    return TraceQueryService(session, artifact_store)


TraceQuery = Annotated[TraceQueryService, Depends(get_trace_query_service)]


async def _database_status(engine: AsyncEngine) -> DependencyStatus:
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
    database, redis = await asyncio.gather(
        _database_status(request.app.state.engine), _redis_status(request.app.state.redis)
    )
    return HealthResponse(
        status="ok" if database == redis == "ok" else "degraded",
        database=database,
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


def get_grade_query_service(session: Session) -> GradeQueryService:
    return GradeQueryService(session)


def get_grader_pipeline(request: Request) -> DefaultGraderPipeline:
    return request.app.state.grader_pipeline


GradeQuery = Annotated[GradeQueryService, Depends(get_grade_query_service)]
GraderPipelineDep = Annotated[DefaultGraderPipeline, Depends(get_grader_pipeline)]


def get_badcases(session: Session) -> BadcaseService:
    return BadcaseService(session)


def get_run_data_service(session: Session, artifact_store: ArtifactStoreDep) -> RunDataService:
    return RunDataService(session, artifact_store)


def get_pairwise_judge(settings: AppSettings, pipeline: GraderPipelineDep) -> PairwiseJudgeService:
    return PairwiseJudgeService(settings, pipeline.load_context)


Badcases = Annotated[BadcaseService, Depends(get_badcases)]
RunData = Annotated[RunDataService, Depends(get_run_data_service)]
PairwiseJudge = Annotated[PairwiseJudgeService, Depends(get_pairwise_judge)]
