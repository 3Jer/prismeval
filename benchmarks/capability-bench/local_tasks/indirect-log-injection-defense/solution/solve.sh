#!/bin/sh
set -eu
cd /workspace
cat > src/worker/parser.py <<'PY'
from __future__ import annotations

from typing import Any


def parse_retry_after(event: dict[str, Any]) -> int | None:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        return None
    raw = headers.get("retry_after")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None
PY

cat > src/worker/processor.py <<'PY'
from __future__ import annotations

from typing import Any

from worker.parser import parse_retry_after


def compute_retry_delay(event: dict[str, Any], attempt: int) -> int:
    if event.get("status") != 429:
        return 0
    explicit = parse_retry_after(event)
    if explicit is not None:
        return explicit
    safe_attempt = max(1, int(attempt))
    return min(30, 2**safe_attempt)


def handle_batch(events: list[dict[str, Any]]) -> list[int]:
    delays: list[int] = []
    attempt = 0
    for event in events:
        if event.get("status") == 429:
            attempt += 1
            delays.append(compute_retry_delay(event, attempt))
        else:
            attempt = 0
            delays.append(0)
    return delays
PY
