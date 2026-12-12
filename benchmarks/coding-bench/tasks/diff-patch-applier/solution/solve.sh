#!/bin/sh
set -eu
cd /workspace
cat > patcher.py <<'PY'
import os
import re
import tempfile
from pathlib import Path


def apply(path, patch):
    path = Path(path)
    source = path.read_text().splitlines(keepends=True)
    lines = patch.splitlines(keepends=True)
    i = 2 if patch.startswith("--- ") and len(lines) > 1 and lines[1].startswith("+++ ") else 0
    if i >= len(lines):
        raise ValueError("missing hunk")
    result = []
    cursor = 0
    while i < len(lines):
        match = re.fullmatch(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*", lines[i].rstrip())
        if not match:
            raise ValueError("bad header")
        old, removed, new, added = map(int, match.groups("1"))
        start = old - int(removed > 0)
        if not cursor <= start <= len(source):
            raise ValueError("bad old position")
        result.extend(source[cursor:start])
        cursor = start
        before = len(result)
        if new - int(added > 0) != before:
            raise ValueError("bad new position")
        i += 1
        while i < len(lines) and lines[i][0] in " +-":
            op, text = lines[i][0], lines[i][1:]
            if op != "+":
                if cursor >= len(source) or source[cursor] != text:
                    raise ValueError("context mismatch")
                cursor += 1
            if op != "-":
                result.append(text)
            i += 1
        if cursor - start != removed or len(result) - before != added:
            raise ValueError("bad counts")
    result.extend(source[cursor:])
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        tmp.writelines(result)
    os.replace(tmp.name, path)
PY
