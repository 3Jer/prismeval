#!/bin/sh
set -eu
cd /workspace
cat > parser.py <<'PY'
def count_errors(lines):
    count = 0
    for line in lines:
        fields = line.split(maxsplit=1)
        if fields and fields[0] == 'ERROR':
            count += 1
    return count
PY
