from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Query
from pydantic import BaseModel, ConfigDict

_MAX_BIGINT = 2**63 - 1
Limit = Annotated[int, Query(ge=1, le=_MAX_BIGINT)]
Offset = Annotated[int, Query(ge=0, le=_MAX_BIGINT)]
DependencyStatus = Literal["ok", "error"]


class ORMResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PaginatedResponse[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: DependencyStatus
    redis: DependencyStatus
