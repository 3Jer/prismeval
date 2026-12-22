#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
test -d .git
test -f main.py
test -s README.md
git diff --quiet HEAD -- README.md
python -B - <<'PY'
from main import add
assert add(5, 3) == 8
assert add(-7, 2) == -5
assert add(0, -3) == -3
PY
echo 1 > /logs/verifier/reward.txt
