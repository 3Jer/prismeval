from __future__ import annotations

import math
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue, field_validator

from .common import ORMResponse

Name128 = Annotated[str, Field(min_length=1, max_length=128)]
Name256 = Annotated[str, Field(min_length=1, max_length=256)]
Version = Annotated[str, Field(min_length=1, max_length=64)]


def _validate_value(value: object) -> None:
    if isinstance(value, str) and "\x00" in value:
        raise ValueError("Strings cannot contain NUL")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numbers must be finite")
    if isinstance(value, dict):
        for key, item in value.items():
            _validate_value(key)
            _validate_value(item)
    elif isinstance(value, list):
        for item in value:
            _validate_value(item)


class _DatasetInput(BaseModel):
    @field_validator("*")
    @classmethod
    def validate_value(cls, value: object) -> object:
        _validate_value(value)
        return value


class CaseCreate(_DatasetInput):
    external_id: Name128
    title: Name256
    prompt: str
    input_payload: dict[str, JsonValue] = Field(default_factory=dict)
    grader_config: dict[str, JsonValue] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


class DatasetCreate(_DatasetInput):
    name: Name128
    version: Version
    description: str | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    cases: list[CaseCreate] = Field(default_factory=list)


class CaseBatchCreate(BaseModel):
    cases: list[CaseCreate] = Field(min_length=1)


class DatasetResponse(ORMResponse):
    id: UUID
    name: str
    version: str
    description: str | None
    metadata: dict[str, JsonValue] = Field(validation_alias="metadata_")
    case_count: int
    created_at: datetime
    updated_at: datetime


class CaseResponse(ORMResponse):
    id: UUID
    dataset_id: UUID
    external_id: str
    title: str
    prompt: str
    input_payload: dict[str, JsonValue]
    grader_config: dict[str, JsonValue]
    tags: list[str]
    created_at: datetime
    updated_at: datetime


class CaseBatchResponse(BaseModel):
    items: list[CaseResponse]
    created: int
