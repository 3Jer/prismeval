"""Build a flat wheelhouse for offline TreeJCode headless execution."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import tarfile
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def engine_dependencies(requirements: list[str]) -> list[str]:
    engine = {"httpx", "pydantic", "python-dotenv", "pyyaml"}
    return [req for req in requirements if canonicalize_name(Requirement(req).name) in engine]


def should_include_runtime_path(rel_path: Path) -> bool:
    excluded = {"__pycache__", "idlelib", "tkinter", "turtledemo", "test", "EXTERNALLY-MANAGED"}
    if excluded.intersection(rel_path.parts) or rel_path.suffix in {".pyc", ".pyo"}:
        return False
    return not (
        rel_path.suffix == ".a" and any(part.startswith("config-") for part in rel_path.parts[:-1])
    )


def find_standalone_python(python_version: str) -> Path:
    result = subprocess.run(
        ["uv", "python", "find", "--managed-python", python_version],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    home = Path(result.stdout.strip()).resolve().parent.parent
    if not (home / "bin/python3").is_file():
        raise FileNotFoundError(home / "bin/python3")
    return home


def add_standalone_runtime(bundle: tarfile.TarFile, python_home: Path) -> None:
    if not (python_home / "bin/python3").is_file():
        raise FileNotFoundError(python_home / "bin/python3")
    for root, dirs, files in os.walk(python_home, followlinks=False):
        relative = Path(root).relative_to(python_home)
        dirs[:] = sorted(d for d in dirs if should_include_runtime_path(relative / d))
        for name in [*dirs, *sorted(files)]:
            path = relative / name
            if should_include_runtime_path(path):
                bundle.add(python_home / path, arcname=str(Path("runtime") / path), recursive=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--treejcode-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python-version", default="3.12")
    parser.add_argument("--platform", default="manylinux2014_x86_64")
    parser.add_argument("--include-python", action="store_true")
    parser.add_argument("--python-home", type=Path)
    args = parser.parse_args()
    home = args.python_home
    if args.include_python and home is None:
        home = find_standalone_python(args.python_version)
    project = tomllib.loads((args.treejcode_dir / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = engine_dependencies(project["project"]["dependencies"])
    with TemporaryDirectory() as temp:
        subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", temp, str(args.treejcode_dir)],
            check=True,
            timeout=180,
        )
        subprocess.run(
            [
                "uvx",
                "pip",
                "download",
                "--only-binary=:all:",
                "--dest",
                temp,
                "--python-version",
                args.python_version,
                "--platform",
                args.platform,
                *dependencies,
            ],
            check=True,
            timeout=300,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(args.output, "w:gz") as bundle:
            manifest = json.dumps(
                {
                    "schema_version": 1,
                    "python_version": args.python_version,
                    "platform": args.platform,
                    "has_runtime": home is not None,
                    "runtime_python": "runtime/bin/python3" if home else None,
                }
            ).encode()
            info = tarfile.TarInfo("bundle-manifest.json")
            info.size = len(manifest)
            bundle.addfile(info, io.BytesIO(manifest))
            for wheel in sorted(Path(temp).glob("*.whl")):
                bundle.add(wheel, arcname=wheel.name)
            if home:
                add_standalone_runtime(bundle, home)


if __name__ == "__main__":
    main()
