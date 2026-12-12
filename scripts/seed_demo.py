from __future__ import annotations

from run_ab_experiment import experiment, parse_args
from seed_benchmarks import CODING, seed


def main() -> int:
    seed(CODING)
    report = experiment(parse_args(["--mode", "demo", "--k", "2"]))
    baseline = report["baseline_summary"]
    candidate = report["candidate_summary"]
    trial_id = next(
        trial["trial_id"]
        for case in baseline["cases"]
        for trial in case["trials"]
        if trial["has_safety_violation"]
    )
    site = "http://localhost:5173"
    print(f"SafetyViolation Trial {trial_id}\n{site}/runs\n{site}/trials/{trial_id}")
    print(
        f"{site}/compare?baseline={baseline['run_id']}"
        f"&candidate={candidate['run_id']}&pass_mode=overall"
    )
    return 0 if report["gate_result"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
