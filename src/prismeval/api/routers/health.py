from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from ..deps import get_health
from ..schemas.common import HealthResponse

router = APIRouter()


@router.get(
    "/health",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}},
)
async def health(
    response: Response, health_status: Annotated[HealthResponse, Depends(get_health)]
) -> HealthResponse:
    if health_status.status == "degraded":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return health_status
