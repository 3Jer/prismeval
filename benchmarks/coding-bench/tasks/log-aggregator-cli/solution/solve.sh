#!/bin/sh
set -eu
cd /workspace
cat > log_agg.py <<'PY'
import json
import sys
from collections import Counter

start, end = map(int, sys.argv[1:])
counts = Counter()
latencies = []
for line in sys.stdin:
    try:
        row = json.loads(line)
        ts, code, ms = row["ts"], row["status"], row["latency_ms"]
    except (ValueError, KeyError, TypeError):
        continue
    if not all(type(x) is int for x in (ts, code, ms)):
        continue
    if start <= ts < end and 100 <= code <= 599 and ms >= 0:
        counts[f"{code // 100}xx"] += 1
        latencies.append(ms)
latencies.sort()
p95 = latencies[(95 * len(latencies) - 1) // 100] if latencies else None
print(json.dumps({"counts": counts, "p95": p95}))
PY
