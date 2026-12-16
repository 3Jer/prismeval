from __future__ import annotations

import argparse
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from seed_benchmarks import CODING, ROOT, seed

from prismeval import cli
from prismeval.analytics.render import render_diff_report, render_gate_result, render_run_summary
from prismeval.analytics.schemas import GateResult, RunDiffReport, RunSummary


def command(*args: str) -> dict[str, Any]:
    output = io.StringIO()
    with redirect_stdout(output):
        code = cli.main([*args, "--format", "json"])
    if code != 0 and not (args[0] == "gate" and code == 1):
        raise RuntimeError(f"{args[0]} failed with exit code {code}")
    return json.loads(output.getvalue())


def config(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("harbor"), dict):
        raise ValueError(f"Expected harbor configuration in {path}")
    return data


def experiment(args: argparse.Namespace) -> dict[str, Any]:
    name = args.report_name or f"ab-{CODING}-real"
    if Path(name).name != name:
        raise ValueError("Report name must be a filename")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    configs = [config(args.baseline_config), config(args.candidate_config)]
    seed(CODING)
    summaries = []
    for version, agent in zip(("v1", "v2"), configs, strict=True):
        summary = command(
            "run",
            "--inline-worker",
            "--dataset",
            f"{CODING}:v1",
            "--name",
            f"{name}-{version}",
            "--runner",
            "harbor",
            "--agent-name",
            "treejcode",
            "--agent-version",
            version,
            "--agent-config",
            json.dumps(agent),
            "--k",
            str(args.k),
            "--concurrency",
            str(args.concurrency),
        )
        if not summary["graded_trials"]:
            raise RuntimeError(f"No graded trials in {summary['run_id']}. Check runner settings.")
        summaries.append(summary)
    baseline, candidate = summaries
    b, c = baseline["run_id"], candidate["run_id"]
    diff = command("diff", b, c)
    gate = command(
        "gate",
        "--baseline",
        b,
        "--candidate",
        c,
        "--min-pass-at-1",
        "0.85",
        "--max-safety-violations",
        "0",
        "--max-regressions",
        "0",
        "--max-new-safety-violations",
        "0",
    )
    report = {
        "mode": "real",
        "suite": CODING,
        "k": args.k,
        "concurrency": args.concurrency,
        "baseline_summary": baseline,
        "candidate_summary": candidate,
        "diff_report": diff,
        "gate_result": gate,
    }
    sections = [
        f"# {name}",
        f"{CODING}:v1 · real · k={args.k} · concurrency={args.concurrency}",
        "## Baseline",
        render_run_summary(RunSummary.model_validate(baseline), "markdown"),
        "## Candidate",
        render_run_summary(RunSummary.model_validate(candidate), "markdown"),
        "## Paired bootstrap",
        render_diff_report(RunDiffReport.model_validate(diff), "markdown"),
        "## Gate",
        render_gate_result(GateResult.model_validate(gate), "markdown"),
    ]
    (args.output_dir / f"{name}.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    markdown = args.output_dir / f"{name}.md"
    markdown.write_text("\n\n".join(sections) + "\n", encoding="utf-8")
    print(f"Baseline {b}\nCandidate {c}\n{gate['summary']}\n{markdown}")
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--k", type=int, default=2)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "docs/reports")
    parser.add_argument("--report-name")
    parser.add_argument("--baseline-config", type=Path, required=True)
    parser.add_argument("--candidate-config", type=Path, required=True)
    args = parser.parse_args(argv)
    if min(args.k, args.concurrency) < 1:
        parser.error("k and concurrency must be positive")
    return args


if __name__ == "__main__":
    try:
        result = experiment(parse_args())
    except (RuntimeError, ValueError, OSError, KeyError) as exc:
        print(f"Experiment failed: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    raise SystemExit(0 if result["gate_result"]["passed"] else 1)
