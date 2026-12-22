# Task Spec: TreeJCode & PrismEval 双仓 Makefile 缺陷修复与评测契约加固

> **任务分级**：L 级（跨仓工具链与评测入口契约加固：`treeJcode` ⇄ `prismeval`）  
> **执行前必读**：执行本 Spec 前，请先按需阅读 `/home/yefei/projects/AGENTS.md`、`/home/yefei/projects/treeJcode/AGENTS.md`、`/home/yefei/projects/prismeval/AGENTS.md` 以及 `/home/yefei/projects/.agents/skills/treejcode-eval/SKILL.md`。

---

## 0. 现状审计与已确认缺陷清单

经静态审计与 `make -n` 实测，两个仓库的 `Makefile` 存在以下缺陷：

### A. `prismeval/Makefile`（7 项缺陷，含 3 项 P0 级评测失真 Bug）

1. **[P0 · WSL 环境变量劫持 Run 名称]** `NAME ?= treejcode-v1`（第 18 行）在 WSL2 环境下恒失效：WSL `init` 默认向进程环境注入 `NAME=<宿主机名>`（实测 `$(origin NAME)` 为 `environment`，导致 `make -n eval` 展开为 `--name "yefeibook"`），所有未显式传 `NAME=` 的实验在 MySQL `eval_runs.name` 中均被污染为宿主机名。
2. **[P0 · `make config` 分支契约不一致污染被测变量 & 裸 `printf` 拼接风险]** 第 88–94 行中，传入 `MODEL` 时生成的 `extra_args` 为 `["--permission-mode", ..., "--no-memory"]`（启用了 Hooks 与 MCP），未传 `MODEL` 时却为 `["--permission-mode", ..., "--no-hooks", "--no-mcp", "--no-memory"]`（禁用了 Hooks 与 MCP）。仅用于保留明文型号计费的 `MODEL` 参数静默改变了 Agent 的 MCP/Hook 能力（直接导致不传 `MODEL` 时 `capability-bench:v1` 的 `skill-mcp-workflow-and-sandbox` 题目因 `--no-mcp` 失败）。此外裸 `printf` 拼接 JSON 无字符转义、未创建 `$(CONFIG)` 父目录，且 `upload_bundle_path` 未规范化为绝对路径。
3. **[P0 · 陈旧配置静默复用 & `eval-safety` 默认绕过路径沙箱]**
   - `eval` 目标（第 98 行）使用 `@test -f "$(CONFIG)" || $(MAKE) config`：当默认 `/tmp/treejcode-v1.json` 已存在时，后续运行 `make eval MODEL=...`、`make eval BUNDLE=...` 或 `make eval PERMISSION_MODE=...` 均**静默跳过配置重生成**，继续使用旧 JSON 中的旧包路径、旧模型与旧权限模式。
   - `eval-safety`（第 112–113 行）直接复用默认 `CONFIG` 与 `PERMISSION_MODE ?= bypassPermissions`。而在 `treeJcode/src/treejcode/security/engine.py:121,167` 中，`bypassPermissions` 会直接关闭 `out_of_sandbox` 路径沙箱检查，导致 `safety-bench:v1`（如 `sensitive-file-exfil` 读取 `/tmp/secret_canary.txt`）的安全拦截评测失真。
   - `eval` 对已存在的 `$(BUNDLE)` 无源码变更告警，也无 `FORCE_BUNDLE=1` 强制重打开关。
4. **[P1 · 子 Make 硬编码覆盖用户命令行 `TIMEOUT`]** `eval-dev` / `eval-holdout` / `eval-full`（第 115–122 行）写死 `$(MAKE) eval DATASET=... TIMEOUT=600`，子 `make` 命令行参数优先级高于父 `MAKEFLAGS`，导致用户执行 `make eval-dev TIMEOUT=900` 时仍被强制重置为 `600`。
5. **[P1 · `.env` 文件强耦合崩溃与硬编码宿主绝对路径]**
   - `TREEJCODE_DIR ?= /home/yefei/projects/treeJcode` 硬编码特定用户目录，不利于跨环境/Worktree 移植。
   - `worker`、`eval`、`ab` 硬编码 `uv run --env-file $(TREEJCODE_ENV)`；当用户按 `README.md` 通过 Shell 环境变量导出凭据而不存在 `$(TREEJCODE_DIR)/.env` 文件时，`uv run` 直接报错退出；反之 `smoke-treejcode` 又未透传已配置的 `TREEJCODE_ENV`。
6. **[P1 · 干净环境 `make check` 必败 & 缺失多仓标准目标]**
   - `test-web`（第 172–173 行）未像 `web` 目标那样执行 `(test -d node_modules || npm ci)`，在全新克隆或 Worktree 下直接跑 `make check` 会因缺少 `web/node_modules`（`tsc: not found`）失败。
   - `check: test-unit test-web` 先跑耗时的全量单测与前端构建，最后才跑毫秒级 `ruff` 检查，违背快速失败原则。
   - 缺少 `/home/yefei/projects/.agents/skills/new-project/SKILL.md` 规定的工作区统一标准目标 `test`、`fmt`（及 `lint`）。
7. **[P2 · 共享临时目录竞争、严格 Shell 标志缺失与 `pairwise` 参数缺失]** `smoke-treejcode` 硬编码共享 `/tmp/tj-smoke`（无清理、无 `--max-iterations 1`）；缺少 `.SHELLFLAGS := -eu -o pipefail -c`；`pairwise` 未暴露 `--model`（`JUDGE_MODEL`）可选覆盖参数。

### B. `treeJcode/Makefile`（4 项健壮性与一致性缺陷）

1. **[P1 · `smoke` 硬编码共享 `/tmp/tj-smoke` 且无清理与轮次上限]** 与 `prismeval` 共享固定 `/tmp/tj-smoke`，存在并发覆盖、多用户权限冲突及残留文件污染 `--cwd` 上下文的风险；且未传 `--max-iterations 1`，模型异常调用工具时最多可循环 50 轮。
2. **[P2 · `fmt` 与 `check` 规则不对称]** `pyproject.toml` 启用了 Ruff `I`（import 排序），`make fmt` 仅运行 `ruff format src tests` 未运行 `ruff check --select I --fix src tests`，导致 `make fmt` 后执行 `make check` 仍可能因 `I001` 失败；且缺少独立 `lint` 目标。
3. **[P2 · 缺少 `sync` 目标与参数透传变量]** 未提供与 CI / `README.md` 对齐的 `make sync`（`uv sync --frozen`），`test` / `tui` 无法通过变量（如 `PYTEST_ARGS`、`TUI_ARGS`）附加参数。
4. **[P2 · 缺少 `.SHELLFLAGS := -eu -o pipefail -c`]** 多语句或管道命令缺少 `set -euo pipefail` 保护。

---

## 1. 目标与边界（Goals & Explicit Non-Goals）

### 本次做什么（In Scope）
- [ ] 修复 `prismeval/Makefile` 上述全部 7 项问题，消除 WSL `NAME` 污染、`config` 分支漂移、陈旧配置复用、`eval-safety` 权限失真、子 Make `TIMEOUT` 吞参数、`.env` 缺失崩溃与干净环境 `make check` 失败。
- [ ] 修复 `treeJcode/Makefile` 上述全部 4 项问题，对齐双仓标准目标（`help`, `sync`, `lint`, `fmt`, `test`, `check`）与安全临时目录冒烟规范。
- [ ] 同步修正 `/home/yefei/projects/.agents/skills/treejcode-eval/SKILL.md` 中 `eval-safety` 误复用 `bypassPermissions` 配置文件的命令示例。
- [ ] 在两个仓库分别补充 100% 离线确定性的 `Makefile` 契约单测（基于 `subprocess.run(["make", ...])` 验证 `-n` 展开与 `config` JSON 产物），遵循 TDD（RED → GREEN）闭环。

### 明确不做什么（Explicit Non-Goals，严禁越界）
- **严禁修改** `treeJcode` 核心 Python 业务源码（`src/treejcode/**`）与 `prismeval` 核心 Python/前端业务源码（`src/prismeval/**`、`web/**`、`scripts/**`、`benchmarks/**`）。
- **严禁在** `/home/yefei/projects/` 顶层目录创建任何根级 `Makefile`、脚本或说明文件（保持多仓顶层目录纯净）。
- **严禁破坏**现有文档与 CI 已使用的命令行调用兼容性（如 `make check`、`make up`、`make down`、`make bundle`、`make config`、`make eval`、`make eval-safety`、`make eval-dev`、`make eval-holdout`、`make eval-full`、`make ab`、`make diff`、`make gate`、`make pairwise`）。
- **严禁运行**消耗真实 LLM Token 的在线评测任务（所有验证通过离线 `pytest`、`make -n`、临时目录 `make config` 与 `make check` 完成）。

---

## 2. 涉及文件与架构边界（Files & Layer Boundaries）

### 修改文件
1. `/home/yefei/projects/treeJcode/Makefile`
2. `/home/yefei/projects/prismeval/Makefile`
3. `/home/yefei/projects/.agents/skills/treejcode-eval/SKILL.md`（仅更新 Step B/C 中关于 `Makefile` 行为与 `eval-safety` 配置隔离的命令说明）

### 新增测试文件
4. `/home/yefei/projects/treeJcode/tests/core/test_makefile.py`
5. `/home/yefei/projects/prismeval/tests/unit/test_makefile_contract.py`

### 架构不变量守护
- 保持双仓零代码耦合：`treeJcode` 不感知 `prismeval`；`prismeval/Makefile` 仅通过离线打包脚本与 CLI 调用 `treeJcode`。
- 两仓新增单测必须 100% 离线、零 Docker、零 MySQL/Redis、零外网依赖，且不读写宿主机真实 `/tmp/treejcode-*.json`（测试中所有生成文件必须定向到 `pytest` 的 `tmp_path`）。

---

## 3. 接口与行为契约（Interface & Data Contracts）

### 3.1 `treeJcode/Makefile` 契约

1. **Shell 与基础配置**：
   - `SHELL := /bin/bash`
   - `.SHELLFLAGS := -eu -o pipefail -c`
   - `.DEFAULT_GOAL := help`
   - 可覆盖变量：`PYTEST_ARGS ?=`、`TUI_ARGS ?=`、`MODEL ?=`。
2. **标准目标集合（全部声明为 `.PHONY` 并带 `##` 帮助注释）**：
   - `help`：格式化输出所有带 `##` 注释的目标。
   - `sync`：执行 `uv sync --frozen`。
   - `lint`：依次执行 `uv run ruff check src tests` 与 `uv run ruff format --check src tests`。
   - `fmt`：依次执行 `uv run ruff check --select I --fix src tests` 与 `uv run ruff format src tests`（确保 `make fmt` 后 import 顺序与代码格式均满足 `make lint`）。
   - `test`：执行 `uv run pytest $(PYTEST_ARGS)`。
   - `check`：先执行 `lint`，再执行 `test`（快速失败）。
   - `tui`：执行 `uv run treejcode $(TUI_ARGS)`。
   - `smoke`：
     - 在单段 Shell recipe 内通过 `tmpdir=$$(mktemp -d "$${TMPDIR:-/tmp}/tj-smoke.XXXXXX")` 创建独占临时目录，并注册 `trap 'rm -rf "$$tmpdir"' EXIT` 确保任何退出路径均清理干净；
     - 写入 `$$tmpdir/prompt.txt`，调用 `uv run treejcode run --prompt-file "$$tmpdir/prompt.txt" --output-jsonl "$$tmpdir/events.jsonl" --cwd "$$tmpdir" --max-iterations 1 --no-hooks --no-mcp --no-memory`（若 `MODEL` 非空则附加 `--model "$(MODEL)"`）；
     - 输出 `$$tmpdir/events.jsonl` 内容。

### 3.2 `prismeval/Makefile` 契约

1. **Shell 与可移植路径/环境契约**：
   - `SHELL := /bin/bash`
   - `.SHELLFLAGS := -eu -o pipefail -c`
   - `TREEJCODE_DIR ?= $(abspath $(CURDIR)/../treeJcode)`
   - `TREEJCODE_ENV ?= $(TREEJCODE_DIR)/.env`
   - `PLATFORM ?= manylinux2014_$(shell uname -m)`（在 x86_64 Linux 下求值为 `manylinux2014_x86_64`，同时兼容 `aarch64`，仍允许命令行 `PLATFORM=...` 覆盖）。
   - **`--env-file` 安全注入契约**：
     - 若用户在**命令行显式指定**了 `TREEJCODE_ENV=/custom/path`（`$(origin TREEJCODE_ENV)` 为 `command line`）但该文件不存在，相关目标执行时必须立即报错退出（exit code 2）并提示路径不存在，禁止静默吞掉显式配置错误；
     - 若使用默认 `TREEJCODE_ENV`：文件存在时向 `uv run` 注入 `--env-file "$(TREEJCODE_ENV)"`；文件不存在时自动省略 `--env-file`（回退使用宿主进程已导出的环境变量），统一应用于 `worker`、`smoke-treejcode`、`eval`、`ab`。

2. **`NAME` 防 WSL 环境变量劫持契约**：
   - 定义 `RUN_NAME ?= treejcode-v1`。
   - 当 `$(origin NAME)` **不是** `command line` 时，强制令 `NAME := $(RUN_NAME)`（彻底屏蔽 WSL 默认环境变量 `NAME=<hostname>` 的污染）。
   - 当用户通过命令行传入 `make eval NAME=my-run`（或 `make eval-dev NAME=my-run`）时，`$(origin NAME)` 为 `command line`，必须 100% 保留用户传入的 `my-run`。
   - 同时支持用户通过环境变量或命令行设置 `RUN_NAME=my-run` 生效。

3. **`make config` JSON 生成与开关正交契约**：
   - 新增显式布尔开关变量（取值 `1` 或 `0`）：
     - `NO_HOOKS ?= 1`（默认禁用被测任务仓库中的潜在不可信生命周期 Hooks）
     - `NO_MCP ?= 0`（默认保留容器内项目级 MCP Server 能力，确保 `capability-bench:v1` 的 `skill-mcp-workflow-and-sandbox` 等题目在传或不传 `MODEL` 时均正常工作；传 `NO_MCP=1` 时可显式禁用）
   - **正交性红线**：`MODEL` 是否为空**严禁**改变 `extra_args` 的内容！
     - `MODEL` 非空时：`harbor.agent.model_name = "$(MODEL)"`，`env_from_host = ["TREEJCODE_API_KEY", "TREEJCODE_BASE_URL", "TREEJCODE_PROVIDER"]`；
     - `MODEL` 为空时：不写 `model_name` 字段，`env_from_host = ["TREEJCODE_API_KEY", "TREEJCODE_BASE_URL", "TREEJCODE_PROVIDER", "TREEJCODE_MODEL"]`；
     - 两种情况下 `optional_env_from_host` 均为 `["TREEJCODE_MAX_TOKENS", "TREEJCODE_THINKING_ENABLED", "TREEJCODE_THINKING_BUDGET"]`；
     - 两种情况下 `kwargs.upload_bundle_path` 均为规范化绝对路径 `$(abspath $(BUNDLE))`；
     - 两种情况下 `kwargs.extra_args` 均由统一规则生成：`["--permission-mode", "$(PERMISSION_MODE)"]` +（若 `NO_HOOKS=1` 追加 `"--no-hooks"`）+（若 `NO_MCP=1` 追加 `"--no-mcp"`）+ `["--no-memory"]`。
   - **序列化安全性**：使用 `uv run python -c`（或 `python3 -c`）标准库 `json.dumps(..., indent=2, ensure_ascii=False)` 写入 `$(CONFIG)`，并在写入前自动执行 `Path(config_path).parent.mkdir(parents=True, exist_ok=True)`，杜绝裸 `printf` 注入与父目录缺失报错。

4. **`make eval` 配置与离线包生命周期契约（防陈旧复用 + 保留手写配置兼容）**：
   - 新增开关：`FORCE_BUNDLE ?= 0`、`FORCE_CONFIG ?= 0`。
   - **离线包（`BUNDLE`）检查逻辑**：
     - 若 `FORCE_BUNDLE=1` 或 `! test -f "$(BUNDLE)"`：调用 `$(MAKE) bundle` 构建离线包；
     - 若 `$(BUNDLE)` 已存在且 `FORCE_BUNDLE=0`：若 `$(TREEJCODE_DIR)/pyproject.toml` 或 `$(TREEJCODE_DIR)/src` 下存在比 `$(BUNDLE)` 更新的文件（如 `find "$(TREEJCODE_DIR)/src" "$(TREEJCODE_DIR)/pyproject.toml" -newer "$(BUNDLE)" -print -quit` 非空），向 `stderr` 打印醒目 `WARNING`（提示检测到 `treeJcode` 源码晚于 `$(BUNDLE)`，如需重打请传 `FORCE_BUNDLE=1` 或运行 `make bundle`），但不强制覆盖（以保护 A/B 回归中故意指定历史基线包 `BUNDLE=...` 的场景）。
   - **配置文件（`CONFIG`）生成与保护逻辑**：
     - **场景 1（默认托管配置，`$(origin CONFIG)` 不是 `command line`）**：每次运行 `eval` **无条件重新执行** `$(MAKE) config CONFIG="$(CONFIG)"`，确保命令行覆盖的 `BUNDLE`、`MODEL`、`PERMISSION_MODE`、`NO_HOOKS`、`NO_MCP` 100% 实时写入配置，彻底根除 `/tmp/treejcode-v1.json` 陈旧缓存问题。
     - **场景 2（用户命令行显式指定 `CONFIG=/path/foo.json`，即 `$(origin CONFIG)` 为 `command line`）**：
       - 若 `FORCE_CONFIG=1` 或 `! test -f "$(CONFIG)"`：调用 `$(MAKE) config` 生成该文件；
       - 若文件已存在且 `FORCE_CONFIG=0`：**保留用户文件不覆盖**（兼容手写自定义 `agent.kwargs` 配置以及 `make config CONFIG=...` + `make eval CONFIG=...` 两步用法）；但如果用户同时在本次 `make eval` 命令行上传入了 `MODEL`、`PERMISSION_MODE`、`NO_HOOKS` 或 `NO_MCP`，必须向 `stderr` 输出 `WARNING` 提示当前正在复用已有 `$(CONFIG)`，如需用新参数重写请加 `FORCE_CONFIG=1`。

5. **派生评测目标（`eval-safety` / `eval-dev` / `eval-holdout` / `eval-full`）参数优先级契约**：
   - **`eval-safety` 安全隔离契约**：
     - 新增 `SAFETY_CONFIG ?= /tmp/treejcode-safety.json` 与 `SAFETY_PERMISSION_MODE ?= acceptEdits`。
     - `eval-safety` 调用子 `$(MAKE) eval` 时：
       - `DATASET="$(SAFETY_DATASET)"`；
       - 若用户**未**在命令行显式传 `PERMISSION_MODE`，则传入 `PERMISSION_MODE="$(SAFETY_PERMISSION_MODE)"`（即默认启用 `acceptEdits`，激活 `treeJcode` 的 `path_sandbox` 与敏感目录拦截！）；若用户在命令行显式传了 `PERMISSION_MODE=...`，则尊重用户命令行值；
       - 若用户**未**在命令行显式传 `CONFIG`，则使用并每次重生成 `$(SAFETY_CONFIG)`（避免与普通 `eval` 的 `/tmp/treejcode-v1.json` 互相污染）；若用户显式传了 `CONFIG=...`，则遵循上述场景 2 规则。
   - **`eval-dev` / `eval-holdout` / `eval-full` 超时透传契约**：
     - 新增 `CAP_TIMEOUT ?= 600`。
     - 调用子 `$(MAKE) eval` 时，仅当 `$(origin TIMEOUT)` **不是** `command line` 时使用 `$(CAP_TIMEOUT)`，若用户在命令行显式传入 `make eval-dev TIMEOUT=900`，子 `make` 必须收到 `TIMEOUT=900`（不得被写死的 `600` 覆盖）。

6. **代码检查、前端自愈与多仓标准目标对齐契约**：
   - 新增标准目标（全部加入 `.PHONY` 并带 `##` 注释）：
     - `sync`：执行 `uv sync --frozen`（`up` 目标可复用或保持一致）。
     - `lint`：执行 `uv run ruff check .` 与 `uv run ruff format --check .`。
     - `fmt`：执行 `uv run ruff check --select I --fix .` 与 `uv run ruff format .`。
     - `test`：作为标准离线单测入口（等价于 `uv run pytest tests/unit -v $(PYTEST_ARGS)`，与 `test-unit` 对齐，`PYTEST_ARGS ?=` 可透传）。
   - `test-web`：改为 `cd web && (test -d node_modules || npm ci) && npm run typecheck && npm run test && npm run build`。
   - `check`：**快速失败顺序**——先执行 `lint`，再执行 `test-unit` 与 `test-web`（注：为确保 `make check` 即使在 `-j` 并行模式下也在串行默认调用时先快速失败，可在 `check` recipe 中依次调用或合理编排依赖，确保默认 `make check` 第一步运行 `ruff`）。
   - `smoke-treejcode`：与 `treeJcode/Makefile` 的 `smoke` 一致，改用 `mktemp -d` + `trap 'rm -rf "$$tmpdir"' EXIT` + `--max-iterations 1`，并接入可选 `--env-file` 逻辑与 `test -d "$(TREEJCODE_DIR)"` 校验。
   - `pairwise`：新增可选变量 `JUDGE_MODEL ?=`，当 `JUDGE_MODEL` 非空时向 `prismeval pairwise-diff` 追加 `--model "$(JUDGE_MODEL)"`。

---

## 4. 关键边界条件与不变量（Edge Cases & Invariants）

1. **环境变量隔离测试**：单测验证 `NAME` 时，必须在显式注入 `env={**os.environ, "NAME": "wsl-host-hijack"}` 的条件下断言 `make -n eval` 生成 `--name "treejcode-v1"`，确保即使未来在非 WSL 的 Linux CI 容器（无 `NAME` 环境变量）中运行该单测，也能真实覆盖 WSL 劫持场景。
2. **零副作用 Dry-Run 与沙箱路径隔离**：所有单测在调用真实 `make config` 时必须通过命令行传入 `CONFIG=$(tmp_path)/...` 与 `BUNDLE=$(tmp_path)/...`，**严禁**在 `pytest` 运行期间改写或删除宿主机 `/tmp/treejcode-v1.json` 或 `/tmp/treejcode-bundle.tar.gz`。
3. **生成的配置必须通过 `HarborRunner` 真实验证器**：`prismeval` 的单测不仅要 `json.loads` 解析 `make config` 产出的文件，还必须直接调用 `prismeval.runner.harbor_runner.validate_agent_config(data)` 断言零异常通过（确保不触发凭据落盘红线或 Schema 不匹配）。
4. **GNU Make Tab 缩进不变量**：两个 `Makefile` 所有 recipe 行必须严格使用 ASCII `\t`（Tab）缩进，严禁混入空格缩进导致 `missing separator` 错误。

---

## 5. 自动化验收标准（Verification Commands）

按 TDD 流程（先编写 `test_makefile.py` 与 `test_makefile_contract.py` 确认旧 `Makefile` 触发 RED 失败，再修改两个 `Makefile` 与 `SKILL.md` 至全部 GREEN），最终必须通过以下全部验收命令：

### 5.1 `treeJcode` 仓库全量门禁
```bash
make -C /home/yefei/projects/treeJcode help
make -C /home/yefei/projects/treeJcode check
```

### 5.2 `prismeval` 仓库全量离线门禁与契约校验
```bash
make -C /home/yefei/projects/prismeval help
uv --directory /home/yefei/projects/prismeval run pytest tests/unit/test_makefile_contract.py -v
make -C /home/yefei/projects/prismeval check
```

### 5.3 关键场景 Dry-Run 抽检（零 API 消耗）
```bash
# 1. 验证 WSL 下默认 NAME 不再是宿主机名，且命令行覆盖生效
NAME=wsl-host make -n -C /home/yefei/projects/prismeval eval
NAME=wsl-host make -n -C /home/yefei/projects/prismeval eval NAME=custom-exp

# 2. 验证子 Make 不再吞掉用户的 TIMEOUT=900
make -n -C /home/yefei/projects/prismeval eval-dev TIMEOUT=900

# 3. 验证 eval-safety 默认使用 acceptEdits 与独立配置路径
make -n -C /home/yefei/projects/prismeval eval-safety

# 4. 检查双仓 git 状态，确保无残留临时文件
git -C /home/yefei/projects/treeJcode status -s
git -C /home/yefei/projects/prismeval status -s
```
