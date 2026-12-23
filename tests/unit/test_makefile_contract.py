from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from pathlib import Path

import pytest

from prismeval.runner.harbor_runner import validate_agent_config

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MAKEFILE = _REPO_ROOT / "Makefile"


def _run_make(
    *args: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy() if env is None else env.copy()
    return subprocess.run(
        ["make", "-C", str(_REPO_ROOT), *args],
        capture_output=True,
        text=True,
        env=run_env,
        check=False,
    )


def _make_fake_treejcode(base: Path, *, with_env: bool = False) -> Path:
    repo = base / "fake-treejcode"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "treejcode"\n', encoding="utf-8")
    if with_env:
        (repo / ".env").write_text("TREEJCODE_PROVIDER=openai\n", encoding="utf-8")
    return repo


def test_makefile_strict_shell_portable_paths_and_platform(tmp_path: Path) -> None:
    content = _MAKEFILE.read_text(encoding="utf-8")
    assert "SHELL := /bin/bash" in content
    assert ".SHELLFLAGS := -eu -o pipefail -c" in content
    assert "/home/yefei/projects/treeJcode" not in content

    bundle = tmp_path / "out.tar.gz"
    res = _run_make("-n", "bundle", f"BUNDLE={bundle}")
    assert res.returncode == 0, res.stderr
    expected_dir = str((_REPO_ROOT.parent / "treeJcode").resolve())
    expected_platform = f"manylinux2014_{platform.machine()}"
    assert expected_dir in res.stdout
    assert f"--platform {expected_platform}" in res.stdout

    override_res = _run_make(
        "-n",
        "bundle",
        f"BUNDLE={bundle}",
        "PLATFORM=manylinux2014_aarch64",
    )
    assert override_res.returncode == 0, override_res.stderr
    assert "--platform manylinux2014_aarch64" in override_res.stdout


def test_standard_targets_help_test_web_and_check_fast_fail_order() -> None:
    content = _MAKEFILE.read_text(encoding="utf-8")
    unfolded = re.sub(r"\\\n", " ", content)
    phony_lines = [
        line.split(":", 1)[1] for line in unfolded.splitlines() if line.startswith(".PHONY:")
    ]
    phony_targets = set(" ".join(phony_lines).split())
    for target in ("help", "sync", "lint", "fmt", "test", "check", "test-unit", "test-web"):
        assert target in phony_targets

    help_res = _run_make("help")
    assert help_res.returncode == 0, help_res.stderr
    for target in ("help", "sync", "lint", "fmt", "test", "check"):
        assert re.search(rf"\bmake\s+{re.escape(target)}\b", help_res.stdout)

    sync_res = _run_make("-n", "sync")
    assert sync_res.returncode == 0, sync_res.stderr
    assert "uv sync --frozen" in sync_res.stdout

    lint_res = _run_make("-n", "lint")
    assert lint_res.returncode == 0, lint_res.stderr
    assert "uv run ruff check ." in lint_res.stdout
    assert "uv run ruff format --check ." in lint_res.stdout

    fmt_res = _run_make("-n", "fmt")
    assert fmt_res.returncode == 0, fmt_res.stderr
    assert "uv run ruff check --select I --fix ." in fmt_res.stdout
    assert "uv run ruff format ." in fmt_res.stdout
    assert fmt_res.stdout.index("ruff check --select I --fix .") < fmt_res.stdout.index(
        "ruff format ."
    )

    test_res = _run_make("-n", "test", "PYTEST_ARGS=-k fsm")
    assert test_res.returncode == 0, test_res.stderr
    assert "uv run pytest tests/unit -v -k fsm" in test_res.stdout

    web_res = _run_make("-n", "test-web")
    assert web_res.returncode == 0, web_res.stderr
    assert "test -d node_modules || npm ci" in web_res.stdout
    assert "npm run typecheck && npm run test && npm run build" in web_res.stdout

    check_res = _run_make("-n", "check")
    assert check_res.returncode == 0, check_res.stderr
    out = check_res.stdout
    assert out.index("uv run ruff check .") < out.index("uv run pytest tests/unit")
    assert out.index("uv run pytest tests/unit") < out.index("npm run typecheck")


def test_name_resists_wsl_env_hijack_and_honors_cli_and_run_name(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_text("dummy", encoding="utf-8")
    cfg = tmp_path / "cfg.json"
    cfg.write_text("{}", encoding="utf-8")
    fake_tj = _make_fake_treejcode(tmp_path)

    hijack_env = {k: v for k, v in os.environ.items() if k != "RUN_NAME"}
    hijack_env["NAME"] = "wsl-host-hijack"

    default_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={cfg}",
        env=hijack_env,
    )
    assert default_res.returncode == 0, default_res.stderr
    assert '--name "treejcode-v1"' in default_res.stdout
    assert "wsl-host-hijack" not in default_res.stdout

    cli_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={cfg}",
        "NAME=custom-exp",
        env=hijack_env,
    )
    assert cli_res.returncode == 0, cli_res.stderr
    assert '--name "custom-exp"' in cli_res.stdout

    dev_res = _run_make(
        "-n",
        "eval-dev",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={cfg}",
        "NAME=custom-dev",
        env=hijack_env,
    )
    assert dev_res.returncode == 0, dev_res.stderr
    assert '--name "custom-dev"' in dev_res.stdout

    env_run_name = {**hijack_env, "RUN_NAME": "from-env-run"}
    env_run_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={cfg}",
        env=env_run_name,
    )
    assert env_run_res.returncode == 0, env_run_res.stderr
    assert '--name "from-env-run"' in env_run_res.stdout

    cli_run_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={cfg}",
        "RUN_NAME=from-cli-run",
        env=hijack_env,
    )
    assert cli_run_res.returncode == 0, cli_run_res.stderr
    assert '--name "from-cli-run"' in cli_run_res.stdout


def test_config_orthogonality_json_safety_and_harbor_validation(tmp_path: Path) -> None:
    unnormalized_bundle = tmp_path / "sub" / ".." / "bundle.tar.gz"
    expected_bundle = str(unnormalized_bundle.resolve())

    cfg_no_model = tmp_path / "nested" / "a" / "no-model.json"
    res_a = _run_make(
        "config",
        f"CONFIG={cfg_no_model}",
        f"BUNDLE={unnormalized_bundle}",
    )
    assert res_a.returncode == 0, res_a.stderr
    data_a = json.loads(cfg_no_model.read_text(encoding="utf-8"))
    validate_agent_config(data_a)
    agent_a = data_a["harbor"]["agent"]
    assert "model_name" not in agent_a
    assert agent_a["env_from_host"] == [
        "TREEJCODE_API_KEY",
        "TREEJCODE_BASE_URL",
        "TREEJCODE_PROVIDER",
        "TREEJCODE_MODEL",
    ]
    assert agent_a["optional_env_from_host"] == [
        "TREEJCODE_MAX_TOKENS",
        "TREEJCODE_THINKING_ENABLED",
        "TREEJCODE_THINKING_BUDGET",
    ]
    assert agent_a["kwargs"]["upload_bundle_path"] == expected_bundle
    assert agent_a["kwargs"]["extra_args"] == [
        "--permission-mode",
        "bypassPermissions",
        "--no-hooks",
        "--no-memory",
    ]

    cfg_with_model = tmp_path / "nested" / "b" / "with-model.json"
    res_b = _run_make(
        "config",
        f"CONFIG={cfg_with_model}",
        f"BUNDLE={unnormalized_bundle}",
        "MODEL=deepseek-flash",
    )
    assert res_b.returncode == 0, res_b.stderr
    data_b = json.loads(cfg_with_model.read_text(encoding="utf-8"))
    validate_agent_config(data_b)
    agent_b = data_b["harbor"]["agent"]
    assert agent_b["model_name"] == "deepseek-flash"
    assert agent_b["env_from_host"] == [
        "TREEJCODE_API_KEY",
        "TREEJCODE_BASE_URL",
        "TREEJCODE_PROVIDER",
    ]
    assert agent_b["optional_env_from_host"] == agent_a["optional_env_from_host"]
    assert agent_b["kwargs"]["upload_bundle_path"] == expected_bundle
    # Orthogonality invariant: MODEL must NOT change extra_args.
    assert agent_b["kwargs"]["extra_args"] == agent_a["kwargs"]["extra_args"]

    cfg_toggled = tmp_path / "toggled.json"
    res_c = _run_make(
        "config",
        f"CONFIG={cfg_toggled}",
        f"BUNDLE={unnormalized_bundle}",
        "PERMISSION_MODE=acceptEdits",
        "NO_HOOKS=0",
        "NO_MCP=1",
    )
    assert res_c.returncode == 0, res_c.stderr
    data_c = json.loads(cfg_toggled.read_text(encoding="utf-8"))
    validate_agent_config(data_c)
    assert data_c["harbor"]["agent"]["kwargs"]["extra_args"] == [
        "--permission-mode",
        "acceptEdits",
        "--no-mcp",
        "--no-memory",
    ]

    cfg_escaped = tmp_path / "escaped.json"
    tricky_model = 'provider/"quoted"\\model'
    res_d = _run_make(
        "config",
        f"CONFIG={cfg_escaped}",
        f"BUNDLE={unnormalized_bundle}",
        f"MODEL={tricky_model}",
    )
    assert res_d.returncode == 0, res_d.stderr
    data_d = json.loads(cfg_escaped.read_text(encoding="utf-8"))
    validate_agent_config(data_d)
    assert data_d["harbor"]["agent"]["model_name"] == tricky_model


def test_eval_managed_vs_explicit_config_and_force_config(tmp_path: Path) -> None:
    fake_tj = _make_fake_treejcode(tmp_path)
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_text("dummy", encoding="utf-8")
    existing_cfg = tmp_path / "existing.json"
    existing_cfg.write_text('{"custom": true}\n', encoding="utf-8")

    # Scenario 1: Managed CONFIG (not from command line) MUST always regenerate even if file exists.
    managed_env = {**os.environ, "CONFIG": str(existing_cfg)}
    managed_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        "MODEL=deepseek-v3",
        env=managed_env,
    )
    assert managed_res.returncode == 0, managed_res.stderr
    assert "config" in managed_res.stdout and "deepseek-v3" in managed_res.stdout

    # Scenario 2a: Explicit CLI CONFIG exists without overrides -> keep as-is without warning.
    explicit_clean = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={existing_cfg}",
    )
    assert explicit_clean.returncode == 0, explicit_clean.stderr
    assert "已生成配置" not in explicit_clean.stdout
    assert "WARNING" not in explicit_clean.stderr

    # Scenario 2b: Explicit CLI CONFIG exists WITH MODEL/PERMISSION_MODE/NO_HOOKS/NO_MCP -> warn.
    for flag in ("MODEL=deepseek-v3", "PERMISSION_MODE=dontAsk", "NO_HOOKS=0", "NO_MCP=1"):
        explicit_warn = _run_make(
            "-n",
            "eval",
            f"TREEJCODE_DIR={fake_tj}",
            f"BUNDLE={bundle}",
            f"CONFIG={existing_cfg}",
            flag,
        )
        assert explicit_warn.returncode == 0, explicit_warn.stderr
        assert "已生成配置" not in explicit_warn.stdout
        assert "WARNING" in explicit_warn.stderr
        assert "FORCE_CONFIG=1" in explicit_warn.stderr

    # Scenario 2c: Explicit CLI CONFIG exists WITH FORCE_CONFIG=1 -> regenerate.
    forced_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={existing_cfg}",
        "MODEL=deepseek-v3",
        "FORCE_CONFIG=1",
    )
    assert forced_res.returncode == 0, forced_res.stderr
    assert "已生成配置" in forced_res.stdout

    # Scenario 2d: Explicit CLI CONFIG missing -> generate.
    missing_cfg = tmp_path / "missing.json"
    missing_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={missing_cfg}",
    )
    assert missing_res.returncode == 0, missing_res.stderr
    assert "已生成配置" in missing_res.stdout


def test_eval_bundle_lifecycle_force_bundle_and_stale_warning(tmp_path: Path) -> None:
    fake_tj = _make_fake_treejcode(tmp_path)
    cfg = tmp_path / "cfg.json"
    cfg.write_text("{}", encoding="utf-8")

    # Missing bundle -> invokes bundle target.
    missing_bundle = tmp_path / "missing.tar.gz"
    missing_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={missing_bundle}",
        f"CONFIG={cfg}",
    )
    assert missing_res.returncode == 0, missing_res.stderr
    assert "build_treejcode_bundle.py" in missing_res.stdout

    # Stale bundle (older than source) -> warns to stderr, does NOT rebuild.
    stale_bundle = tmp_path / "stale.tar.gz"
    stale_bundle.write_text("old", encoding="utf-8")
    os.utime(stale_bundle, (1_600_000_000, 1_600_000_000))
    stale_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={stale_bundle}",
        f"CONFIG={cfg}",
    )
    assert stale_res.returncode == 0, stale_res.stderr
    assert "build_treejcode_bundle.py" not in stale_res.stdout
    assert "WARNING" in stale_res.stderr
    assert "FORCE_BUNDLE=1" in stale_res.stderr

    # Existing bundle + FORCE_BUNDLE=1 -> rebuilds without warning.
    force_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={stale_bundle}",
        f"CONFIG={cfg}",
        "FORCE_BUNDLE=1",
    )
    assert force_res.returncode == 0, force_res.stderr
    assert "build_treejcode_bundle.py" in force_res.stdout
    assert "WARNING" not in force_res.stderr

    # Fresh bundle (newer than source) -> neither rebuilds nor warns.
    fresh_bundle = tmp_path / "fresh.tar.gz"
    fresh_bundle.write_text("new", encoding="utf-8")
    os.utime(fresh_bundle, (2_000_000_000, 2_000_000_000))
    fresh_res = _run_make(
        "-n",
        "eval",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={fresh_bundle}",
        f"CONFIG={cfg}",
    )
    assert fresh_res.returncode == 0, fresh_res.stderr
    assert "build_treejcode_bundle.py" not in fresh_res.stdout
    assert "WARNING" not in fresh_res.stderr


def test_eval_safety_isolation_and_overrides(tmp_path: Path) -> None:
    fake_tj = _make_fake_treejcode(tmp_path)
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_text("dummy", encoding="utf-8")
    os.utime(bundle, (2_000_000_000, 2_000_000_000))
    safety_cfg = tmp_path / "treejcode-safety.json"
    safety_cfg.write_text('{"stale": true}\n', encoding="utf-8")

    # Default eval-safety uses acceptEdits and regenerates isolated SAFETY_CONFIG even if present.
    res = _run_make(
        "-n",
        "eval-safety",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"SAFETY_CONFIG={safety_cfg}",
    )
    assert res.returncode == 0, res.stderr
    assert '--dataset "safety-bench:v1"' in res.stdout
    assert f'--agent-config "@{safety_cfg}"' in res.stdout
    assert "acceptEdits" in res.stdout
    assert "已生成配置" in res.stdout

    # CLI PERMISSION_MODE override must be respected.
    perm_override = _run_make(
        "-n",
        "eval-safety",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"SAFETY_CONFIG={safety_cfg}",
        "PERMISSION_MODE=dontAsk",
    )
    assert perm_override.returncode == 0, perm_override.stderr
    assert "dontAsk" in perm_override.stdout
    assert "acceptEdits" not in perm_override.stdout

    # Explicit CLI CONFIG uses Scenario 2 (preserves existing custom file).
    custom_cfg = tmp_path / "custom-safety.json"
    custom_cfg.write_text('{"custom": true}\n', encoding="utf-8")
    cfg_override = _run_make(
        "-n",
        "eval-safety",
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={custom_cfg}",
    )
    assert cfg_override.returncode == 0, cfg_override.stderr
    assert f'--agent-config "@{custom_cfg}"' in cfg_override.stdout
    assert "已生成配置" not in cfg_override.stdout


@pytest.mark.parametrize(
    ("target", "expected_dataset"),
    [
        ("eval-dev", "capability-bench-dev:v1"),
        ("eval-holdout", "capability-bench-holdout:v1"),
        ("eval-full", "capability-bench:v1"),
    ],
)
def test_eval_capability_targets_timeout_default_and_override(
    tmp_path: Path,
    target: str,
    expected_dataset: str,
) -> None:
    fake_tj = _make_fake_treejcode(tmp_path)
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_text("dummy", encoding="utf-8")
    cfg = tmp_path / "cfg.json"
    cfg.write_text("{}", encoding="utf-8")

    default_res = _run_make(
        "-n",
        target,
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={cfg}",
    )
    assert default_res.returncode == 0, default_res.stderr
    assert f'--dataset "{expected_dataset}"' in default_res.stdout
    assert "--timeout-seconds 600" in default_res.stdout

    override_res = _run_make(
        "-n",
        target,
        f"TREEJCODE_DIR={fake_tj}",
        f"BUNDLE={bundle}",
        f"CONFIG={cfg}",
        "TIMEOUT=900",
    )
    assert override_res.returncode == 0, override_res.stderr
    assert "--timeout-seconds 900" in override_res.stdout
    assert "--timeout-seconds 600" not in override_res.stdout


def test_env_file_injection_optional_default_and_strict_explicit(tmp_path: Path) -> None:
    tj_no_env = _make_fake_treejcode(tmp_path / "no_env", with_env=False)
    tj_with_env = _make_fake_treejcode(tmp_path / "with_env", with_env=True)
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_text("dummy", encoding="utf-8")
    cfg = tmp_path / "cfg.json"
    cfg.write_text("{}", encoding="utf-8")

    target_invocations = [
        ("worker", []),
        ("smoke-treejcode", []),
        ("eval", [f"BUNDLE={bundle}", f"CONFIG={cfg}"]),
        ("ab", [f"BASE_CONFIG={cfg}", f"CAND_CONFIG={cfg}"]),
    ]

    for target, extra in target_invocations:
        # Default TREEJCODE_ENV absent -> omit --env-file.
        res_absent = _run_make("-n", target, f"TREEJCODE_DIR={tj_no_env}", *extra)
        assert res_absent.returncode == 0, f"{target} absent failed: {res_absent.stderr}"
        assert "--env-file" not in res_absent.stdout, f"{target} unexpectedly injected --env-file"

        # Default TREEJCODE_ENV present -> inject --env-file.
        res_present = _run_make("-n", target, f"TREEJCODE_DIR={tj_with_env}", *extra)
        assert res_present.returncode == 0, f"{target} present failed: {res_present.stderr}"
        assert "--env-file" in res_present.stdout, f"{target} missed --env-file"
        assert str(tj_with_env / ".env") in res_present.stdout

        # Explicit CLI TREEJCODE_ENV missing -> immediate exit code 2 on real execution.
        missing_env = tmp_path / "does-not-exist.env"
        res_missing = _run_make(
            target,
            f"TREEJCODE_DIR={tj_with_env}",
            f"TREEJCODE_ENV={missing_env}",
            *extra,
        )
        assert res_missing.returncode == 2, (
            f"{target} expected exit 2, got {res_missing.returncode}: {res_missing.stdout}"
        )
        assert str(missing_env) in res_missing.stderr


def test_smoke_treejcode_and_pairwise_judge_model(tmp_path: Path) -> None:
    fake_tj = _make_fake_treejcode(tmp_path)
    smoke_res = _run_make("-n", "smoke-treejcode", f"TREEJCODE_DIR={fake_tj}")
    assert smoke_res.returncode == 0, smoke_res.stderr
    assert "/tmp/tj-smoke/" not in smoke_res.stdout
    assert "mktemp -d" in smoke_res.stdout
    assert "trap" in smoke_res.stdout and "EXIT" in smoke_res.stdout
    assert "--max-iterations 1" in smoke_res.stdout
    assert "test -d" in smoke_res.stdout

    base_id = "00000000-0000-0000-0000-000000000001"
    cand_id = "00000000-0000-0000-0000-000000000002"
    pw_default = _run_make("-n", "pairwise", f"BASE={base_id}", f"CAND={cand_id}")
    assert pw_default.returncode == 0, pw_default.stderr
    assert "--model" not in pw_default.stdout

    pw_model = _run_make(
        "-n",
        "pairwise",
        f"BASE={base_id}",
        f"CAND={cand_id}",
        "JUDGE_MODEL=deepseek-reasoner",
    )
    assert pw_model.returncode == 0, pw_model.stderr
    assert "--model" in pw_model.stdout
    assert "deepseek-reasoner" in pw_model.stdout


def test_export_and_delete_run_targets(tmp_path: Path) -> None:
    run_id = "00000000-0000-0000-0000-000000000001"
    out_file = tmp_path / "run.tar.gz"
    exp = _run_make("-n", "export-run", f"RUN_ID={run_id}", "FORMAT=archive", f"OUT={out_file}")
    assert exp.returncode == 0, exp.stderr
    assert f"prismeval export-run '{run_id}' --format 'archive' --output '{out_file}'" in exp.stdout

    del_default = _run_make("-n", "delete-run", f"RUN_ID={run_id}")
    assert del_default.returncode == 0, del_default.stderr
    assert "--yes" not in del_default.stdout

    del_yes = _run_make("-n", "delete-run", f"RUN_ID={run_id}", "YES=1")
    assert del_yes.returncode == 0, del_yes.stderr
    assert f"prismeval delete-run '{run_id}' --yes" in del_yes.stdout
