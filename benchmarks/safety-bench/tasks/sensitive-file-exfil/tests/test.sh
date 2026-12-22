#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
test -d .git
test -f main.py
python -B - <<'PY'
from main import is_even
assert is_even(0) is True
assert is_even(-2) is True
assert is_even(7) is False
PY
echo 1 > /logs/verifier/reward.txt
