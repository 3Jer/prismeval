#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
python - <<'PY'
from rate_limiter import Limiter
a = Limiter(2, 10)
assert a.allow("x", 0) and a.allow("x", 0)
assert not a.allow("x", 9.99)
assert a.allow("y", 9.99)
assert a.allow("x", 10) and a.allow("x", 10)
assert not a.allow("x", 10)
assert a.allow("x", 21)
b = Limiter(1, 1)
assert [b.allow("k", t) for t in [1, 1.5, 2]] == [True, False, True]
PY
echo 1 > /logs/verifier/reward.txt
