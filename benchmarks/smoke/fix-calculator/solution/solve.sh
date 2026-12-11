#!/bin/sh
set -eu
cd /workspace
cat > calculator.py <<'PY'
def multiply(left, right):
    return left * right


def divide(left, right):
    if right == 0:
        return None
    return left / right
PY
