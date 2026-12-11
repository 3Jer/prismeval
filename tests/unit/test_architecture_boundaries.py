from __future__ import annotations

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[2] / "src" / "prismeval"
_SHARED = {"config", "errors"}
_FOUNDATION = _SHARED | {"db", "storage"}
_ALLOWED = {
    "db": _SHARED,
    "storage": _SHARED,
    "runner": _SHARED | {"storage"},
    "scheduler": _FOUNDATION | {"runner.base", "tracer", "grader.base"},
    "tracer": _FOUNDATION,
    "grader": _FOUNDATION | {"tracer"},
    "analytics": _SHARED | {"db", "tracer", "grader"},
}
_HARBOR_ADAPTERS = {"runner/harbor_runner.py", "runner/treejcode_agent.py"}


def _imports(path: Path) -> Iterator[tuple[int, str]]:
    package = ".".join(("prismeval", *path.relative_to(_SOURCE).parts[:-1]))
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}"


def test_layer_and_harbor_import_boundaries() -> None:
    violations = []
    for path in sorted(_SOURCE.rglob("*.py")):
        relative = path.relative_to(_SOURCE)
        layer = relative.parts[0]
        for line, module in _imports(path):
            root, _, dependency = module.partition(".")
            if root == "harbor" and (
                relative.as_posix() not in _HARBOR_ADAPTERS
                or dependency == "job"
                or dependency.startswith("job.")
            ):
                violations.append(f"{relative}:{line} imports {module}")
            if root == "prismeval" and layer in _ALLOWED:
                allowed = _ALLOWED[layer] | {layer}
                if not any(
                    dependency == prefix or dependency.startswith(f"{prefix}.")
                    for prefix in allowed
                ):
                    violations.append(f"{relative}:{line} imports {module}")
    assert violations == []
