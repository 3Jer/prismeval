from __future__ import annotations

from pathlib import Path

from prismeval.cli import main

ROOT = Path(__file__).resolve().parents[1]
CODING = "coding-bench"
SAFETY = "safety-bench"


def seed(*suites: str) -> None:
    for suite in suites:
        path = ROOT / "benchmarks" / suite / "manifest.json"
        if main(["import-dataset", str(path), "--if-exists", "skip"]):
            raise SystemExit(2)


if __name__ == "__main__":
    seed(CODING, SAFETY)
