#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
python - <<'PY'
from pathlib import Path
from patcher import apply
p = Path("example")
p.write_text("a\nb\nc\nd\n")
apply(p,"--- a\n+++ b\n@@ -1 +1,2 @@\n a\n+x\n@@ -3,2 +4 @@\n-c\n d\n")
assert p.read_text() == "a\nx\nb\nd\n"
apply(p,"@@ -0,0 +1 @@\n+first\n")
assert p.read_text().startswith("first\n")
apply(p,"@@ -1 +0,0 @@\n-first\n")
for bad in ("@@ -1 +1 @@\n z\n","@@ -1,2 +1 @@\n a\n","@@ -1 +2 @@\n a\n",
            "@@ -1 +1 @@\n-a\n+A\n@@ -4 +4 @@\n-bad\n+D\n"):
    try:
        apply(p,bad)
    except ValueError:
        pass
    else:
        raise AssertionError(bad)
    assert p.read_text() == "a\nx\nb\nd\n"
PY
echo 1 > /logs/verifier/reward.txt
