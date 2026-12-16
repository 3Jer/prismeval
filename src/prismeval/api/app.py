from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from prismeval.config import Settings, get_settings
from prismeval.db.engine import create_engine, create_session_factory
from prismeval.errors import (
    ArtifactNotFoundError,
    ArtifactPathError,
    ConflictError,
    GradingError,
    InvalidStateTransitionError,
    NotFoundError,
    PrismEvalError,
    ValidationError,
)
from prismeval.grader.pipeline import DefaultGraderPipeline
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.store import SchedulerStore
from prismeval.storage.local import LocalArtifactStore

from .routers import analytics, datasets, health, runs, trials

_ERROR_STATUS: dict[type[PrismEvalError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    ArtifactNotFoundError: status.HTTP_404_NOT_FOUND,
    ConflictError: status.HTTP_409_CONFLICT,
    InvalidStateTransitionError: status.HTTP_409_CONFLICT,
    ValidationError: 422,
    GradingError: status.HTTP_502_BAD_GATEWAY,
    ArtifactPathError: status.HTTP_400_BAD_REQUEST,
}


async def domain_error_response(_request: Request, error: Exception) -> JSONResponse:
    code = next(code for kind, code in _ERROR_STATUS.items() if isinstance(error, kind))
    return JSONResponse(status_code=code, content={"detail": str(error)})


async def validation_error_response(
    request: Request, error: RequestValidationError
) -> JSONResponse:
    try:
        return await request_validation_exception_handler(request, error)
    except ValueError:
        # An invalid number such as 1e999 cannot be serialized back in the error input.
        details = [{key: item[key] for key in ("loc", "msg", "type")} for item in error.errors()]
        return JSONResponse(status_code=422, content={"detail": details})


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings.database_url)
        try:
            async with Redis.from_url(settings.redis_url) as redis:
                app.state.engine = engine
                app.state.session_factory = create_session_factory(engine)
                app.state.redis = redis
                app.state.settings = settings
                app.state.scheduler_store = SchedulerStore(app.state.session_factory)
                app.state.event_bus = RunEventBus(redis, settings.redis_key_prefix)
                app.state.artifact_store = await asyncio.to_thread(
                    LocalArtifactStore, settings.artifact_dir
                )
                app.state.grader_pipeline = DefaultGraderPipeline(
                    app.state.session_factory, app.state.artifact_store, settings
                )
                yield
        finally:
            await engine.dispose()

    app = FastAPI(title="PrismEval", lifespan=lifespan)
    app.add_exception_handler(RequestValidationError, validation_error_response)
    for error_type in _ERROR_STATUS:
        app.add_exception_handler(error_type, domain_error_response)
    app.include_router(health.router)
    app.include_router(datasets.router, prefix="/api/v1")
    app.include_router(runs.router, prefix="/api/v1")
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.include_router(trials.router, prefix="/api/v1")
    app.include_router(analytics.router, prefix="/api/v1")
    for router in (runs.badcase_router, trials.promotion_router, analytics.pairwise_router):
        app.include_router(router, prefix="/api")
        app.include_router(router, prefix="/api/v1")
    return app
