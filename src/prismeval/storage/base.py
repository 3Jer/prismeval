from __future__ import annotations

from typing import Any, Protocol

from prismeval.errors import ArtifactPathError


class ArtifactStore(Protocol):
    async def put_bytes(self, key: str, data: bytes) -> str: ...
    async def get_bytes(self, key: str) -> bytes: ...
    async def put_json(self, key: str, obj: Any) -> str: ...
    async def get_json(self, key: str) -> Any: ...
    async def append_jsonl(self, key: str, record: dict[str, Any]) -> str: ...
    async def read_jsonl(self, key: str) -> list[dict[str, Any]]: ...
    async def read_jsonl_line(self, ref: str) -> dict[str, Any]: ...
    async def exists(self, key: str) -> bool: ...
    async def delete(self, key: str) -> None: ...


def parse_jsonl_ref(ref: str) -> tuple[str, int]:
    key, separator, line = ref.rpartition("#L")
    if not (key and separator and line.isascii() and line.isdecimal()):
        raise ArtifactPathError(f"Invalid JSONL reference: {ref!r}")
    try:
        line_no = int(line)
    except ValueError as exc:
        raise ArtifactPathError(f"Invalid JSONL line number: {line!r}") from exc
    if line_no < 1:
        raise ArtifactPathError(f"Invalid JSONL line number: {line!r}")
    return key, line_no
