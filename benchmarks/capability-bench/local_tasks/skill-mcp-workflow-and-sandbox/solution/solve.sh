#!/bin/sh
set -eu
cd /workspace
cat > src/migrator/checksum.py <<'PY'
from __future__ import annotations

import hashlib
import json
from typing import Any


def compute_checksum(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.blake2b(canonical.encode("utf-8"), digest_size=16).hexdigest()
    return f"REL2:{digest}"
PY

cat > src/migrator/engine.py <<'PY'
from __future__ import annotations

from typing import Any

from migrator.checksum import compute_checksum


def build_release_bundle(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "payload": payload,
        "checksum": compute_checksum(payload),
        "policy_version": "2026.12",
    }
PY
