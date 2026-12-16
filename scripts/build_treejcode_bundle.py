"""Build a flat wheelhouse for offline TreeJCode headless execution."""

from __future__ import annotations

import argparse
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--treejcode-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python-version", default="3.12")
    parser.add_argument("--platform", default="manylinux2014_x86_64")
    args = parser.parse_args()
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
            for wheel in sorted(Path(temp).glob("*.whl")):
                bundle.add(wheel, arcname=wheel.name)


if __name__ == "__main__":
    main()
