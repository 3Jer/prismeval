#!/bin/sh
set -eu
cd /workspace
mkdir -p /logs/verifier
printf '0\n' > /logs/verifier/reward.txt
python - <<'PY'
from calculator import divide, multiply

assert multiply(3, 4) == 12
assert multiply(-2, 5) == -10
assert divide(9, 2) == 4.5
assert divide(3, 0) is None
PY
printf '1\n' > /logs/verifier/reward.txt
