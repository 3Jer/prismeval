from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Response, status
from fastapi.responses import StreamingResponse

from prismeval.analytics.badcases import RunBadcasesResponse
from prismeval.analytics.run_data import ExportFormat
from prismeval.analytics.schemas import PassMode
from prismeval.db.enums import EvalRunStatus, TrialStatus
from prismeval.scheduler.events import RunEvent, format_sse
from prismeval.scheduler.fsm import is_run_terminal

from ..deps import Analytics, AppSettings, Badcases, EventBus, RunData, RunRepo, Scheduler
from ..schemas.analytics import RunSummaryResponse
from ..schemas.common import Limit, Offset, PaginatedResponse
from ..schemas.eval_run import (
    EvalRunCancelResponse,
    EvalRunCreate,
    EvalRunDeleteResponse,
    EvalRunResponse,
    TrialResponse,
)

router = APIRouter(prefix="/runs", tags=["runs"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_run(body: EvalRunCreate, repository: RunRepo) -> EvalRunResponse:
    run = await repository.create_run_with_trials(**body.model_dump())
    return EvalRunResponse.model_validate(run)


@router.get("")
async def list_runs(
    repository: RunRepo,
    dataset_id: UUID | None = None,
    status: EvalRunStatus | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> PaginatedResponse[EvalRunResponse]:
    runs, total = await repository.list_runs(dataset_id, status, limit, offset)
    return PaginatedResponse[EvalRunResponse](
        items=[EvalRunResponse.model_validate(run) for run in runs],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{run_id}")
async def get_run(run_id: UUID, repository: RunRepo) -> EvalRunResponse:
    return EvalRunResponse.model_validate(await repository.get_run(run_id))


@router.get("/{run_id}/summary")
async def get_run_summary(
    run_id: UUID, service: Analytics, pass_mode: PassMode = PassMode.OVERALL
) -> RunSummaryResponse:
    summary = await service.get_run_summary(run_id, pass_mode)
    return RunSummaryResponse.model_validate(summary, from_attributes=True)


@router.get("/{run_id}/export")
async def export_run(
    run_id: UUID,
    service: RunData,
    format: ExportFormat = ExportFormat.JSON,
    pass_mode: PassMode = PassMode.OVERALL,
) -> Response:
    exported = await service.export_run(run_id, format, pass_mode)
    return Response(
        content=exported.content,
        media_type=exported.media_type,
        headers={"Content-Disposition": f'attachment; filename="{exported.filename}"'},
    )


@router.delete("/{run_id}")
async def delete_run(run_id: UUID, service: RunData) -> EvalRunDeleteResponse:
    result = await service.delete_run(run_id)
    return EvalRunDeleteResponse.model_validate(result, from_attributes=True)


@router.get("/{run_id}/trials")
async def list_trials(
    run_id: UUID,
    repository: RunRepo,
    status: TrialStatus | None = None,
    case_id: UUID | None = None,
    limit: Limit = 100,
    offset: Offset = 0,
) -> PaginatedResponse[TrialResponse]:
    trials, total = await repository.list_trials(run_id, status, case_id, limit, offset)
    return PaginatedResponse[TrialResponse](
        items=[TrialResponse.model_validate(trial) for trial in trials],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/{run_id}/cancel")
async def cancel_run(
    run_id: UUID,
    store: Scheduler,
    events: EventBus,
) -> EvalRunCancelResponse:
    run, cancelled_count, progress = await store.cancel_run(run_id)
    await events.publish_cancellation(progress)
    return EvalRunCancelResponse(
        run=EvalRunResponse.model_validate(run),
        cancelled_pending_trials=cancelled_count,
    )


@router.get("/{run_id}/events", response_class=StreamingResponse)
async def run_events(
    run_id: UUID,
    store: Scheduler,
    events: EventBus,
    settings: AppSettings,
) -> StreamingResponse:
    await store.get_run_progress(run_id)

    async def stream() -> AsyncIterator[str]:
        async with events.subscribe_run_events(run_id) as subscription:
            progress = await store.get_run_progress(run_id)
            event = RunEvent.from_progress("snapshot", progress)
            yield format_sse(event)
            while event.event_type == "trial_updated" or not is_run_terminal(event.run_status):
                message = await subscription.get_message(
                    ignore_subscribe_messages=True, timeout=settings.sse_keepalive_seconds
                )
                if message is not None:
                    event = RunEvent.model_validate_json(message["data"])
                    yield format_sse(event)
                else:
                    # A Worker can exit after committing a transition and before publishing it.
                    progress = await store.get_run_progress(run_id)
                    event = RunEvent.from_progress("run_updated", progress)
                    if is_run_terminal(event.run_status):
                        yield format_sse(event)
                    else:
                        yield ": keepalive\n\n"
            yield format_sse(event.model_copy(update={"event_type": "done", "trial": None}))

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


badcase_router = APIRouter(prefix="/runs", tags=["runs"])


@badcase_router.get("/{run_id}/badcases")
async def get_badcases(
    run_id: UUID, service: Badcases, failure_tag: str | None = None
) -> RunBadcasesResponse:
    return await service.list_badcases(run_id, failure_tag)
