#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
python - <<'PY'
import json, subprocess, sys
def run(lines):
    return json.loads(subprocess.check_output(
        [sys.executable, "log_agg.py", "1", "3"], input="\n".join(lines), text=True))
def row(ts, status, ms):
    return json.dumps(dict(ts=ts,status=status,latency_ms=ms))
empty = {"counts": {}, "p95": None}
assert run([]) == empty
assert run(["bad","null","{}",row(2,600,1),row(2,200,-1),row(True,200,1)]) == empty
assert run([row(0,200,1),row(3,200,5)]) == empty
assert run([row(1,201,0),"bad",row(2,503,7)]) == {"counts":{"2xx":1,"5xx":1},"p95":7}
assert run([row(2,404,i) for i in range(20,0,-1)]) == {"counts":{"4xx":20},"p95":19}
PY
echo 1 > /logs/verifier/reward.txt
