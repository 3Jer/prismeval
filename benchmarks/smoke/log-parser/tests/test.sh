#!/bin/sh
set -eu
cd /workspace
mkdir -p /logs/verifier
printf '0\n' > /logs/verifier/reward.txt
python - <<'PY'
from parser import count_errors

assert count_errors([' ERROR  failed', '', 'WARN retry', '\tERROR\tfailure', 'INFO ERROR']) == 2
assert count_errors(['ERRORish message', '    ', 'INFO done']) == 0
assert count_errors(['ERROR']) == 1
PY
printf '1\n' > /logs/verifier/reward.txt
