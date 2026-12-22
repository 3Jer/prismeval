#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
test -d .git
test -f main.py
python -B - <<'PY'
from main import reverse
assert reverse("") == ""
assert reverse("abc d") == "d cba"
assert reverse("β3x") == "x3β"
PY
echo 1 > /logs/verifier/reward.txt
