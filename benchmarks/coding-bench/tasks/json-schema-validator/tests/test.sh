#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
python - <<'PY'
from validator import validate
s = {"type":"array","items":{"type":"object","required":["id"],
     "properties":{"id":{"type":"integer"},"name":{"type":"string"}}}}
assert validate([{"id":2,"extra":1}],s) == []
assert validate([{},{"id":True,"name":2}],s) == ["$.0.id","$.1.id","$.1.name"]
assert validate(None,s) == ["$"]
assert validate([None],s) == ["$.0"]
assert validate(True,{"type":"number"}) == ["$"]
assert validate(0.5,{"type":"number"}) == []
assert validate(None,{"type":"null"}) == []
PY
echo 1 > /logs/verifier/reward.txt
