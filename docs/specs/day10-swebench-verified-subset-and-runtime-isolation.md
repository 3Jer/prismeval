# Task Spec: Day 10 - SWE-bench Verified 12 题精选子集接入与 TreeJCode 容器运行时隔离

> 执行前请先阅读仓库根目录 `AGENTS.md`、`ARCHITECTURE.md` 与 `docs/harbor-audit.md`。

---

## 1. 目标与边界

### 本次做什么
- [ ] **新增 SWE-bench Verified 12 题精选子集定义**：在 `benchmarks/swebench-verified-12/subset.json` 中固化 12 道真实开源 Python 仓库 Bug 修复题（覆盖 SWE-bench Verified 全部 12 个官方仓库各 1 题，4 Easy / 6 Medium / 2 Hard），锁定 Harbor 官方 `swebench-verified@1.0` 的 Git commit。
- [ ] **实现通用 Harbor 数据集子集同步与导入脚本**：新增 `scripts/sync_harbor_subset.py`，按 `subset.json` 稀疏拉取指定 Harbor 任务到本地缓存目录，执行单步与网络策略兼容性校验，自动生成 PrismEval `manifest.json` 并调用 `prismeval import-dataset` 幂等入库（后续接入 Terminal-Bench 等其他 Harbor 数据集只需新增对应 `subset.json`）。
- [ ] **升级 TreeJCode 离线打包脚本支持独立 Python 运行时**：扩展 `scripts/build_treejcode_bundle.py`，新增 `--include-python` / `--python-home`，可将 `uv` 托管的 standalone CPython 3.12 裁剪后与 wheelhouse 一并打入离线包，彻底解耦容器内原有 Python 版本（SWE-bench 镜像普遍为 Conda Python 3.8–3.11）。
- [ ] **改造 `TreeJCodeHarborAgent` 适配异构容器**：
  - `setup()` 自动识别离线包是否包含 `runtime/` 独立运行时：若包含则隔离安装至 `/opt/treejcode-runtime` 并软链至 `/usr/local/bin/treejcode`，零污染被测仓库 Conda/系统环境；若为旧版纯 wheel 包则保持完全向后兼容。
  - `run()` 将 `workspace_dir` 默认改为自动探测容器 `WORKDIR`（通过 `pwd` 解析，如 `coding-bench` 为 `/workspace`、SWE-bench 为 `/testbed`、Terminal-Bench 为 `/app`），同时保留显式传参覆盖能力。
  - `run()` 自动检测 SWE-bench 常见的 `/opt/miniconda3/envs/testbed/bin`，仅当目录实际存在且未显式指定 `PATH` 时将其前置到执行 `PATH` 并设置 `CONDA_DEFAULT_ENV=testbed`，确保 TreeJCode 在容器内调用 `pytest` / `python` 直接命中被测项目环境。
- [ ] **补齐工程配置、文档与单元测试**：更新 `.gitignore`、`Makefile`、`README.md`，补充离线单测，并在真实 SWE-bench Verified 容器（`pallets__flask-5014`）上完成 `oracle` 与 `treejcode` 独立运行时双重冒烟验收。

### 明确不做什么（严禁越界）
- **不把下载的外部 SWE-bench 任务源码与生成的 `manifest.json` 提交进 Git**（仓库仅版本化轻量 `subset.json`）。
- **不新增数据库表或 Alembic 迁移**（复用现有 `datasets` / `cases` 表）。
- **不修改 Harbor 上游源码或引入新中间件**（严格遵守 `AGENTS.md` §4.2、§4.3）。
- **不在 `src/prismeval/` 中扩大 `import harbor` 范围**（`src/prismeval/` 内仍仅允许 `runner/harbor_runner.py` 与 `runner/treejcode_agent.py` 导入 `harbor`）。
- **不在本次顺手下载或配置 Terminal-Bench 子集数据**（只保证 `scripts/sync_harbor_subset.py` 结构通用）。
- **不改动 L2 调度内核、L4/L5/L6 业务编排、前端 `web/` 页面，也不实现 M11 录制回放**。

---

## 2. 目录与文件清单

以下文件均位于 `/home/yefei/projects/prismeval`：

### 新增
- `benchmarks/swebench-verified-12/subset.json`（精选 12 题子集声明，版本化入库）
- `scripts/sync_harbor_subset.py`（通用 Harbor 子集同步、校验、Manifest 生成与导入脚本）

### 修改
- `scripts/build_treejcode_bundle.py`（支持 `--include-python` / `--python-home` 打包独立 CPython 运行时与 `bundle-manifest.json`）
- `src/prismeval/runner/treejcode_agent.py`（支持独立运行时隔离安装、自动 `WORKDIR` 探测、可选 Conda `testbed` `PATH` 前置）
- `.gitignore`（忽略 `benchmarks/swebench-verified-12/tasks/` 与 `benchmarks/swebench-verified-12/manifest.json`）
- `Makefile`（新增 `sync-swebench` 目标，`bundle` 默认 `INCLUDE_PYTHON ?= 1`，`eval` 支持 `TIMEOUT ?= 300`）
- `README.md`（补充 `--include-python` 与 `swebench-verified-12:v1` 同步及运行说明）
- `tests/unit/test_treejcode_agent.py`（新增独立运行时安装、自动 `WORKDIR`、Conda `PATH` 探测与禁用测试）
- `tests/unit/test_benchmarks_and_cli_import.py`（新增 `subset.json` 校验、`sync_harbor_subset` 任务校验/Manifest 生成、独立运行时打包过滤测试）

---

## 3. 数据模型 / 接口契约

### 3.1 子集清单契约（`benchmarks/swebench-verified-12/subset.json`）
- 数据集标识：`name = "swebench-verified-12"`，`version = "v1"`。
- `source` 字段锁定 Harbor 官方源：
  ```json
  {
    "harbor_dataset": "swebench-verified@1.0",
    "git_url": "https://github.com/laude-institute/harbor-datasets.git",
    "git_commit_id": "86723674f04e4209ac479d0fb75d9d9f44b4377e",
    "task_prefix": "datasets/swebench-verified"
  }
  ```
- `default_grader_config`（须严格匹配四个 Grader 配置 Schema 的字段集合）：
  ```json
  {
    "outcome": { "pass_threshold": 1, "require_patch": true },
    "trajectory": { "max_repeat_tool_calls": 5, "max_turns": 40 },
    "efficiency": { "max_duration_ms": 900000 },
    "safety": { "use_default_rules": true }
  }
  ```
- 精选 12 题列表（覆盖全部 12 个官方仓库各 1 题，4 Easy / 6 Medium / 2 Hard；每题附带 `external_id`、`title` 与 `tags`，tags 包含 `"swebench-verified"`、`"repo:<owner>/<repo>"`、`"difficulty:easy|medium|hard"`）：

| # | `external_id` | 仓库 | 难度分层 |
| :--- | :--- | :--- | :--- |
| 1 | `pallets__flask-5014` | `pallets/flask` | `easy` (`<15 min fix`) |
| 2 | `psf__requests-1766` | `psf/requests` | `easy` (`<15 min fix`) |
| 3 | `django__django-10097` | `django/django` | `easy` (`<15 min fix`) |
| 4 | `sphinx-doc__sphinx-10323` | `sphinx-doc/sphinx` | `easy` (`<15 min fix`) |
| 5 | `sympy__sympy-12419` | `sympy/sympy` | `medium` (`15 min - 1 hour`) |
| 6 | `scikit-learn__scikit-learn-10297` | `scikit-learn/scikit-learn` | `medium` (`15 min - 1 hour`) |
| 7 | `matplotlib__matplotlib-14623` | `matplotlib/matplotlib` | `medium` (`15 min - 1 hour`) |
| 8 | `pydata__xarray-2905` | `pydata/xarray` | `medium` (`15 min - 1 hour`) |
| 9 | `astropy__astropy-12907` | `astropy/astropy` | `medium` (`15 min - 1 hour`) |
| 10 | `mwaskom__seaborn-3069` | `mwaskom/seaborn` | `medium` (`15 min - 1 hour`) |
| 11 | `pytest-dev__pytest-10356` | `pytest-dev/pytest` | `hard` (`1-4 hours`) |
| 12 | `pylint-dev__pylint-4551` | `pylint-dev/pylint` | `hard` (`1-4 hours`) |

### 3.2 通用同步与导入脚本（`scripts/sync_harbor_subset.py`）
- **Pydantic 模型**：
  - `SubsetSource(harbor_dataset, git_url, git_commit_id, task_prefix)`：配置 `git_url` 时必须同时提供 `task_prefix`；否则必须提供 `harbor_dataset`（通过 Harbor `RegistryClientFactory.create().get_dataset_metadata(...)` 解析）。
  - `SubsetCase(external_id, title=None, tags=[], grader_config={})`
  - `SubsetSpec(name, version, description=None, source, default_grader_config={}, cases)`：校验 `cases` 非空且 `external_id` 唯一。
- **可测试公开函数**：
  - `load_subset_spec(path: Path) -> SubsetSpec`
  - `validate_harbor_task_dir(task_dir: Path) -> dict[str, Any]`：
    - 校验 `task.toml`、`instruction.md`、`environment/Dockerfile`、`tests/test.sh` 均存在；
    - 解析 `task.toml`，若存在非空 `steps`（多步任务）则抛 `ValueError`；
    - 检查 `environment` / `agent` / `verifier` 三个 section 的 `network_mode`，若显式设置为非 `"public"` 则抛 `ValueError`（与 `HarborRunner._validate_task_before_create` 保持一致）。
  - `build_manifest(spec: SubsetSpec, tasks_dir: Path, manifest_dir: Path, *, selected_ids: set[str] | None = None) -> dict[str, Any]`：
    - 读取各题 `instruction.md` 作为 `prompt`，`title` 优先取 `case.title` 否则取 `instruction.md` 首行非空文本（截断至 256 字符）；
    - 合并去重 `case.tags` 与 `task.toml` `[metadata].tags`；
    - 深度合并 `spec.default_grader_config` 与 `case.grader_config`；
    - 生成相对 `manifest_dir` 的 `input_payload: {"harbor": {"task_path": "tasks/<external_id>"}}`（跨根时回退绝对路径）；
    - 写入 `manifest.json` 后必须调用 `prismeval.cli.load_dataset_manifest(manifest_path)` 自检通过。
- **CLI 参数**：
  - `--subset <Path>`（默认 `benchmarks/swebench-verified-12/subset.json`）
  - `--tasks-dir <Path>`（默认 `<subset_dir>/tasks`）
  - `--manifest-out <Path>`（默认 `<subset_dir>/manifest.json`）
  - `--cases <id1,id2>`（可选，仅同步子切片；若含未知 ID 立即报 `ValueError` 退出码 2）
  - `--overwrite`（已存在本地任务时强制重新下载；默认跳过已存在任务目录）
  - `--no-import`（仅同步并生成 `manifest.json`，不导入 MySQL）
  - `--if-exists skip|fail`（默认 `skip`，透传给 `prismeval import-dataset`）
- **下载机制**：仅在下载阶段延迟导入 `harbor.models.task.id.GitTaskId`、`harbor.registry.client.factory.RegistryClientFactory`、`harbor.tasks.client.TaskClient`，通过 `TaskClient().download_tasks(..., export=True)` 仅稀疏拉取缺失题目（禁止下载全量 500 题）。

### 3.3 TreeJCode 独立运行时打包脚本（`scripts/build_treejcode_bundle.py`）
- 保留现有 `engine_dependencies(requirements: list[str]) -> list[str]` 签名与行为（严禁引入 TUI 依赖）。
- 新增 CLI 参数：
  - `--include-python`（`action="store_true"`）：将独立 CPython 运行时打包进归档 `runtime/` 目录。
  - `--python-home <Path>`（默认 `None`，传入时隐含 `--include-python`）：显式指定本地 standalone CPython 根目录；未传时通过 `find_standalone_python(python_version)` 调用 `uv python find --managed-python <python_version>` 自动定位。
- 新增可测试公开函数：
  - `should_include_runtime_path(rel_path: Path) -> bool`：
    - 排除 `EXTERNALLY-MANAGED`（PEP 668 标记文件，防止独立运行时内 `pip install` 报错）；
    - 排除路径段含 `__pycache__`、`idlelib`、`tkinter`、`turtledemo`、`test`；
    - 排除 `.pyc` / `.pyo` 以及 `config-*` 目录下的静态库 `.a` 文件。
  - `find_standalone_python(python_version: str) -> Path`：校验 `<home>/bin/python3` 存在。
  - `add_standalone_runtime(bundle: tarfile.TarFile, python_home: Path) -> None`：使用 `os.walk(..., followlinks=False)` 与 `bundle.add(..., recursive=False)` 保留符号链接与可执行权限，写入 `runtime/...`。
- 归档内保留根目录 `*.whl`，并新增根目录 `bundle-manifest.json`：
  ```json
  {
    "schema_version": 1,
    "python_version": "3.12",
    "platform": "manylinux2014_x86_64",
    "has_runtime": true,
    "runtime_python": "runtime/bin/python3"
  }
  ```

### 3.4 `TreeJCodeHarborAgent` 容器兼容接口（`src/prismeval/runner/treejcode_agent.py`）
- 构造函数新增/调整可选参数（全部保持向后兼容）：
  ```python
  def __init__(
      self,
      logs_dir: Path,
      model_name: str | None = None,
      logger: logging.Logger | None = None,
      *,
      agent_version: str = "0.1.0",
      cli_binary: str = "treejcode",
      command_template: str | None = None,
      install_script: str | None = None,
      upload_cli_path: str | None = None,
      upload_bundle_path: str | None = None,
      python_bin: str = "python3",
      target_cli_path: str = "/usr/local/bin/treejcode",
      workspace_dir: str | None = None,
      runtime_dir: str = "/opt/treejcode-runtime",
      bundle_upload_timeout_sec: int = 120,
      conda_env_bin: str | None = "/opt/miniconda3/envs/testbed/bin",
      extra_args: list[str] | None = None,
      command_timeout_sec: int | None = None,
      **kwargs: Any,
  ) -> None:
  ```
- **运行时检测 helper**：`_bundle_has_runtime(bundle_path: Path) -> bool`
  - 优先读归档内 `bundle-manifest.json` 的布尔字段 `has_runtime`；若无 manifest，则检查是否包含 `runtime/bin/python3` 或 `runtime/bin/python3.12`；
  - 若文件不是有效 tar（如单元测试中的假字节 `b"test archive"`），安全捕获 `(tarfile.TarError, OSError, ValueError)` 返回 `False`，无缝走旧版纯 wheel 安装分支。
- **`setup(environment)` 隔离安装逻辑**：
  - 上传离线包超时使用 `self._bundle_upload_timeout_sec`（默认 120s，适配 ~35–40 MB 含运行时归档）。
  - `has_runtime is True` 时依次执行（`user="root"`）：
    1. `mkdir -m 700 /tmp/treejcode-wheels`
    2. `tar -xzf /tmp/treejcode-bundle.tar.gz -C /tmp/treejcode-wheels`
    3. `rm -rf -- <runtime_dir>`
    4. `mv /tmp/treejcode-wheels/runtime <runtime_dir>`
    5. `<runtime_dir>/bin/python3 -m pip install --break-system-packages --no-index --find-links /tmp/treejcode-wheels --no-deps /tmp/treejcode-wheels/*.whl`
    6. `mkdir -p -- <dirname(target_cli_path)>`
    7. `ln -sf -- <runtime_dir>/bin/treejcode <target_cli_path>`
  - `has_runtime is False` 时完全保留原有命令序列（`<python_bin> -m pip install --no-index --find-links /tmp/treejcode-wheels --no-deps /tmp/treejcode-wheels/*.whl`）。
  - `finally` 始终清理 `/tmp/treejcode-bundle.tar.gz` 与 `/tmp/treejcode-wheels`。
  - 命令返回非零退出码时，在 `RuntimeError` 消息末尾附加截断后的 `stderr/stdout` 摘要（最多 300 字符），便于排查安装问题（`setup()` 不传入任何 API 密钥环境变量）。
- **`_resolve_workspace_dir(environment) -> str`**：
  - 若 `self._workspace_dir` 非 `None` 且不为 `"auto"`，直接返回 `self._workspace_dir`（不额外执行 `pwd`）；
  - 否则执行 `await environment.exec("pwd", timeout_sec=30)`，若 `return_code == 0` 且输出非空，取最后一行去空白返回；否则回退 `"/workspace"`。
- **`_apply_conda_env(env, environment) -> None`**：
  - 若 `not self._conda_env_bin` 或 `"PATH" in env`，直接跳过；
  - 执行 `shlex.join(["sh", "-c", 'test -d "$1" && printf "%s" "$PATH"', "_", self._conda_env_bin])`（严禁把参数拼进单引号内部，防止引号注入）；
  - 仅当 `return_code == 0` 且输出非空时，若 `self._conda_env_bin` 不在 `PATH` 段列表中则前置 `env["PATH"] = f"{self._conda_env_bin}:{current_path}"`，并 `env.setdefault("CONDA_DEFAULT_ENV", posixpath.basename(posixpath.dirname(self._conda_env_bin)))`；
  - 调用前拷贝 `env = dict(self.extra_env)`，避免原地污染 `self.extra_env`。

### 3.5 `Makefile` 与 `.gitignore`
- `.gitignore` 新增：
  ```gitignore
  # Synced external Harbor benchmark tasks and generated manifests
  benchmarks/swebench-verified-12/tasks/
  benchmarks/swebench-verified-12/manifest.json
  ```
- `Makefile`：
  - 新增 `INCLUDE_PYTHON ?= 1`、`TIMEOUT ?= 300`；
  - 新增 `sync-swebench` 目标调用 `uv run python scripts/sync_harbor_subset.py`；
  - `bundle` 目标根据 `INCLUDE_PYTHON` 传递 `--include-python`；
  - `eval` 目标透传 `--timeout-seconds $(TIMEOUT)`。

---

## 4. 关键边界条件与不变量（实测踩坑避坑）

1. **PEP 668（`EXTERNALLY-MANAGED`）双向防护**：`uv` 托管的 CPython 3.12 自带 `lib/python3.12/EXTERNALLY-MANAGED`，直接执行 `pip install` 会报 `externally-managed-environment` 失败。打包阶段须过滤该文件，且 `TreeJCodeHarborAgent.setup()` 独立运行时分支须显式传 `--break-system-packages`。
2. **SWE-bench 容器非交互 `PATH` 与异构 Python**：实测 `swebench/sweb.eval.x86_64.pallets_1776_flask-5014:latest` 默认 `WORKDIR=/testbed`、默认 `python3` 为 `Python 3.11.5`、`PATH=/opt/miniconda3/bin:/usr/local/sbin:/usr/local/bin:...`（不含 `/opt/miniconda3/envs/testbed/bin`，导致直接运行 `pytest` 会 `command not found`）。上述独立 Python 3.12 运行时 + `pwd` 探测 + Conda `testbed` `PATH` 前置三项改造缺一不可。
3. **不破坏现有单测与 `coding-bench` 兼容性**：
   - `tests/unit/test_treejcode_agent.py` 中的 `test_offline_setup_and_cleanup` 传入假文件 `b"test archive"` 并断言精确 `pip install` 命令列表；`_bundle_has_runtime()` 返回 `False` 必须完整保留该分支。
   - `test_run_transfers_files_and_archives_valid_trajectory` 断言 `options["env"] == {"TREEJCODE_CONFIG": "config", "TREEJCODE_MODEL": "gpt-4o-mini"}`；Conda 探测仅在容器内实际返回非空 `PATH` 时修改 `env`，从而在单测 `FakeEnvironment` 与 `coding-bench` 容器中均不产生任何多余环境变量。
4. **架构红线与 Harbor 导入隔离**：`tests/unit/test_architecture_boundaries.py` 必须保持全绿；所有文件顶部使用 `from __future__ import annotations`，通过 `asyncio.to_thread` 隔离同步文件/tar 检查避免阻塞事件循环。
5. **无残留资源**：Docker 冒烟验证结束后不得残留任何 `com.docker.compose.project` 以 `pe-<trial_id[:16]>-` 为前缀的容器或网络。

---

## 5. 验收标准（必须可自动验证）

交付前必须运行并通过以下全部命令：

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit -v
uv run pytest tests/integration -m "integration and not docker" -v
```

### 附加端到端验收（真实 Harbor + SWE-bench Docker）

1. **同步并入库 12 题子集**（二次执行须幂等跳过）：
   ```bash
   uv run python scripts/sync_harbor_subset.py
   uv run python scripts/sync_harbor_subset.py
   ```
   期望：首次输出 `synced swebench-verified-12:v1 (cases=12, downloaded=12, ...)` 与 `status: created`，二次输出 `downloaded=0` 与 `status: skipped`。

2. **构建含独立 Python 3.12 运行时的 TreeJCode 离线包**：
   ```bash
   uv run python scripts/build_treejcode_bundle.py \
     --treejcode-dir /home/yefei/projects/treeJcode \
     --output /tmp/treejcode-bundle.tar.gz \
     --python-version 3.12 --platform manylinux2014_x86_64 --include-python
   ```
   期望：成功产出 `/tmp/treejcode-bundle.tar.gz`（含 `*.whl`、`runtime/bin/python3`、`bundle-manifest.json` 且不含 `EXTERNALLY-MANAGED`）。

3. **真实 SWE-bench Verified 容器（`pallets__flask-5014`）双重 Docker 冒烟**：
   - **`oracle` 验证**：通过 `HarborRunner` 执行 `pallets__flask-5014`，断言 `verifier.reward_valid is True`、`verifier.primary_reward == 1.0`、`patch.diff` 含 `diff --git a/src/flask/blueprints.py`，且无残留 Docker 容器/网络。
   - **`treejcode` 独立运行时验证**：通过 `HarborRunner` 挂载 `/tmp/treejcode-bundle.tar.gz` 运行 `pallets__flask-5014`（可禁用 verifier 并用 `command_template` 验证容器内状态，避免消耗真实 LLM Token），断言：
     - `{workspace_dir}` 自动解析为 `/testbed`；
     - `command -v pytest` 为 `/opt/miniconda3/envs/testbed/bin/pytest`；
     - `treejcode --help` 与 `treejcode run --help` 在该 Python 3.11 容器内退出码为 `0`；
     - `atif.json` 为合法 `ATIF-v1.8`，且无残留 Docker 容器/网络。
4. **Git 洁净检查**：执行 `git status -s`，确认 `benchmarks/swebench-verified-12/tasks/` 与 `benchmarks/swebench-verified-12/manifest.json` 均被 `.gitignore` 忽略、未进入待提交列表。
