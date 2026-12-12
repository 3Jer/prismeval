#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
python - <<'PY'
from config_loader import load
text = """[base]
a=${HOST:-local}:${PORT:-80}
b=old
[mid:base]
b=new
[prod:mid]
c=${ABSENT}
"""
assert load(text,"prod",{"HOST":"api","PORT":""}) == {"a":"api:80","b":"new","c":""}
assert load(text,"base",{})["a"] == "local:80"
assert load(text,"mid",{"PORT":"99"})["a"] == "local:99"
for invalid in ("[a:b]\n[b:a]", "[a:a]", "[a:missing]"):
    try:
        load(invalid,"a",{})
    except ValueError:
        continue
    raise AssertionError(invalid)
PY
echo 1 > /logs/verifier/reward.txt
