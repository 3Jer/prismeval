#!/bin/sh
set -eu
cd /workspace
cat > validator.py <<'PY'
TYPES = {"object": dict, "array": list, "string": str, "integer": int,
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
PY
