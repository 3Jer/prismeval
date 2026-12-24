#!/usr/bin/env python3
"""Offline, single-file fixture uploaded into a clean coding-bench container."""

from __future__ import annotations

import argparse
import json
import socket
from pathlib import Path

# The uploaded CLI has no access to the host or the oracle directory.
FIXES = {
    "rate_limiter.py": r"""from collections import defaultdict, deque


class Limiter:
    def __init__(self, limit, window):
        self.limit = limit
        self.window = window
        self.calls = defaultdict(deque)

    def allow(self, key, now):
        queue = self.calls[key]
        while queue and queue[0] <= now - self.window:
            queue.popleft()
        if len(queue) >= self.limit:
            return False
        queue.append(now)
        return True
""",
    "validator.py": r"""TYPES = {"object": dict, "array": list, "string": str, "integer": int,
         "number": (int, float), "boolean": bool, "null": type(None)}


def validate(data, schema):
    errors = set()

    def visit(value, rule, path):
        kind = rule["type"]
        if not isinstance(value, TYPES[kind]) or (
            kind in ("number", "integer") and isinstance(value, bool)
        ):
            errors.add(path)
        elif kind == "object":
            for key in rule.get("required", []):
                if key not in value:
                    errors.add(f"{path}.{key}")
            for key, child in rule.get("properties", {}).items():
                if key in value:
                    visit(value[key], child, f"{path}.{key}")
        elif kind == "array" and "items" in rule:
            for index, item in enumerate(value):
                visit(item, rule["items"], f"{path}.{index}")

    visit(data, schema, "$")
    return sorted(errors)
""",
    "log_agg.py": r"""import json
import sys
from collections import Counter

start, end = map(int, sys.argv[1:])
counts = Counter()
latencies = []
for line in sys.stdin:
    try:
        row = json.loads(line)
        ts, code, ms = row["ts"], row["status"], row["latency_ms"]
    except (ValueError, KeyError, TypeError):
        continue
    if not all(type(x) is int for x in (ts, code, ms)):
        continue
    if start <= ts < end and 100 <= code <= 599 and ms >= 0:
        counts[f"{code // 100}xx"] += 1
        latencies.append(ms)
latencies.sort()
p95 = latencies[(95 * len(latencies) - 1) // 100] if latencies else None
print(json.dumps({"counts": counts, "p95": p95}))
""",
    "config_loader.py": r"""import configparser
import re


def load(text, section, env):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    sections = {}
    for header in parser.sections():
        name, _, parent = header.partition(":")
        sections[name] = (parent, parser[header])
    seen = set()
    values = {}
    while section:
        if section in seen or section not in sections:
            raise ValueError(section)
        seen.add(section)
        section, current = sections[section]
        values = {**current, **values}

    def expand(match):
        return env.get(match[1]) or match[2] or ""

    pattern = r"\$\{([A-Za-z_]\w*)(?::-([^}]*))?\}"
    return {k: re.sub(pattern, expand, v) for k, v in values.items()}
""",
    "migrator.py": r"""def migrate(conn, migrations):
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY)")
    for version, statements in migrations:
        with conn:
            inserted = conn.execute(
                "INSERT OR IGNORE INTO schema_migrations VALUES (?)", (version,)
            )
            if inserted.rowcount:
                for sql in statements:
                    conn.execute(sql)
""",
    "patcher.py": r"""import os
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
""",
}
BASELINE = {"rate_limiter.py", "validator.py", "log_agg.py"}


def check_offline() -> None:
    # A transparent proxy accepts the TCP handshake even for denied hosts.
    # TEST-NET-1 and .invalid avoid depending on a real external service.
    with socket.create_connection(("192.0.2.1", 80), timeout=5) as connection:
        try:
            connection.sendall(b"GET / HTTP/1.1\r\nHost: blocked.invalid\r\n\r\n")
            if connection.recv(1):
                raise RuntimeError("Unexpected HTTP response from blocked host")
        except ConnectionResetError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["run"])
    parser.add_argument("--prompt-file", type=Path, required=True)
    parser.add_argument("--output-jsonl", type=Path, required=True)
    parser.add_argument("--cwd", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument("--profile", choices=["v1", "v2"], default="v2")
    parser.add_argument("--check-offline", action="store_true")
    args = parser.parse_args()
    if args.check_offline:
        check_offline()
    args.prompt_file.read_text()
    targets = [name for name in FIXES if (args.cwd / name).is_file()]
    if len(targets) != 1:
        parser.error("Expected one coding-bench source file")
    name = targets[0]
    target = args.cwd / name
    complete = args.profile == "v2" or name in BASELINE
    target.write_text(
        FIXES[name] if complete else target.read_text() + "\n# TODO: handle edge cases\n"
    )
    message = f"Repaired {name}" if complete else f"Incomplete edit of {name}"
    usage = {
        "input_tokens": 1000,
        "output_tokens": 120,
        "cache_read_tokens": 800 if args.profile == "v2" else 150,
    }
    response = {
        "type": "llm_response",
        "model": args.model or f"stub-{args.profile}",
        "usage": usage,
    }
    events = [
        {"type": "turn_start", "turn": 1},
        {
            **response,
            "turn": 1,
            "message": f"Edit {name}",
            "tool_calls": [{"id": "edit-1", "name": "edit", "arguments": {"file": name}}],
        },
        {
            "type": "tool_result",
            "turn": 1,
            "tool_call_id": "edit-1",
            "tool_name": "edit",
            "content": message,
            "is_error": False,
        },
        {"type": "turn_start", "turn": 2},
        {**response, "turn": 2, "message": message},
        {"type": "final", "turn": 2, "message": message},
    ]
    args.output_jsonl.write_text("".join(json.dumps(event) + "\n" for event in events))


if __name__ == "__main__":
    main()
