#!/bin/sh
set -eu
cd /workspace
cat > normalizer.py <<'PY'
def normalize(data):
    if isinstance(data, dict):
        return {key: normalize(value) for key, value in sorted(data.items()) if value is not None}
    if isinstance(data, list):
        return [normalize(value) for value in data]
    return data
PY
