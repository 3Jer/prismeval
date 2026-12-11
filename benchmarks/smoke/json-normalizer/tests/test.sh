#!/bin/sh
set -eu
cd /workspace
mkdir -p /logs/verifier
printf '0\n' > /logs/verifier/reward.txt
python - <<'PY'
from normalizer import normalize

result = normalize({'z': [{'b': 2, 'a': False, 'empty': None}, None], 'a': 0, 'drop': None})
assert list(result) == ['a', 'z']
assert list(result['z'][0]) == ['a', 'b']
assert result == {'a': 0, 'z': [{'a': False, 'b': 2}, None]}
PY
printf '1\n' > /logs/verifier/reward.txt
