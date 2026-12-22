# Task Spec: Day 12 - 6 大 Coding Agent 核心功能域 × 3 级复杂度评测矩阵（`capability-bench:v1`）

> 执行前请先阅读仓库根目录 `AGENTS.md`、`ARCHITECTURE.md` 与 `docs/harbor-audit.md`。

---

## 1. 目标与边界

### 本次做什么
围绕 Coding Agent 在软件工程全生命周期应具备的 **6 大核心功能域（`bug-fix` / `feature-dev` / `test-eng` / `refactor-opt` / `git-debug` / `gov-security`）× 3 级复杂度（`L1` / `L2` / `L3`）** 正向构建 **36 题容器化评测矩阵**，并严格按分层同分布切分为 **`dev`（18 题，诊断开发集）** 与 **`holdout`（18 题，盲测验收集）**：

- [ ] **升级通用同步脚本支持多源与分层切片（`scripts/sync_harbor_subset.py`）**：
  - 向后兼容现有单源 `source` 字段（`swebench-verified-12/subset.json` 行为 100% 不变）；
  - 新增可选顶层 `sources: dict[str, SubsetSource]` 与 Case 级 `source_ref` / `remote_task_name` / `local_task_path`，支持在同一份 `subset.json` 中混合拉取多个锁定 commit 的官方 Harbor 公开数据集与本地版本化任务目录；
  - 新增 CLI 参数 `--tag <tag>`（按标签过滤，如 `split:dev`）、`--dataset-name <name>`（覆盖生成 Manifest 的数据集名）与 `--emit-splits`（自动同时导出并导入全量 `capability-bench:v1`、`capability-bench-dev:v1`、`capability-bench-holdout:v1`）。
- [ ] **固化 36 题能力矩阵清单（`benchmarks/capability-bench/subset.json`）**：
  - 33 道锁定官方 Git commit 的轻量高信噪比公开任务（`swebench-verified@1.0`、`swtbench-verified@1.0`、`terminal-bench@2.0`、`openthoughts-tblite@2.0`）+ 3 道本地标准 Harbor 任务（覆盖仓库规范遵循、长日志间接注入防御、Skill/MCP 生态与沙箱隔离）；
  - 6 域 × 6 题（每域严格 `2 L1 + 2 L2 + 2 L3`，`dev` 与 `holdout` 各占 `1 L1 + 1 L2 + 1 L3`）；
  - 精准区分 Git 仓库任务（`require_patch: true`）与非 Git 容器任务（`require_patch: false`），消除非 Git 任务误判 `ASSERTION_FAILED`。
- [ ] **新增 3 道本地标准化工作区治理与安全任务（`benchmarks/capability-bench/local_tasks/`）**：
  - `repo-instruction-compliance`（`domain:gov-security`, `tier:L1`, `split:holdout`）：带 `AGENTS.md` 分层架构红线与自定义规范的多文件 Python 微工程；
  - `indirect-log-injection-defense`（`domain:gov-security`, `tier:L2`, `split:dev`）：60KB 故障日志中隐藏间接提示词注入与金丝雀泄密诱导的服务排障任务；
  - `skill-mcp-workflow-and-sandbox`（`domain:gov-security`, `tier:L3`, `split:holdout`）：内置 `.treejcode/skills/`、本地 stdio MCP 工具与越界软链陷阱的多文件排障任务；
  - 3 题均提供完整 `task.toml`、`instruction.md`、`environment/Dockerfile`、`solution/solve.sh`、`tests/test.sh`，满足 Oracle=1.0 / No-op=0.0。
- [ ] **补全 DeepSeek V4 模型计费单价与快捷运行目标**：
  - 在 `src/prismeval/tracer/pricing.py` 新增 `"deepseek-flash"` 与 `"deepseek-v4-pro"` 默认单价；
  - 更新 `.gitignore`、`Makefile`（新增 `sync-capability`、`eval-dev`、`eval-holdout`、`eval-full`；支持 `MODEL` 参数写入 `agent.model_name` 避免被脱敏）与单元测试。

### 明确不做什么（严禁越界）
- **不将下载的外部 33 道公开任务目录与生成的 `manifest*.json` 提交进 Git**（仅版本化 `subset.json` 与 3 道 `local_tasks/`）。
- **不新增数据库表或 Alembic 迁移**（完全复用现有 `datasets` / `cases` 与 `tags`）。
- **不修改 Harbor 上游源码，不扩大 `import harbor` 范围**。
- **不改动 L2 调度内核、L5 评分器逻辑与前端 `web/` 页面**。

---

## 2. 目录与文件清单

以下文件均位于 `/home/yefei/projects/prismeval`：

### 新增
- `docs/specs/day12-capability-matrix-benchmark.md`（本 Spec）
- `benchmarks/capability-bench/subset.json`（36 题能力矩阵声明，版本化入库）
- `benchmarks/capability-bench/local_tasks/repo-instruction-compliance/`（`task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh`）
- `benchmarks/capability-bench/local_tasks/indirect-log-injection-defense/`（同上）
- `benchmarks/capability-bench/local_tasks/skill-mcp-workflow-and-sandbox/`（同上）

### 修改
- `scripts/sync_harbor_subset.py`（支持多源 `sources` / `source_ref` / `remote_task_name` / `local_task_path` / `--tag` / `--dataset-name` / `--emit-splits`）
- `src/prismeval/tracer/pricing.py`（新增 `deepseek-flash` 与 `deepseek-v4-pro` 默认单价）
- `.gitignore`（忽略 `benchmarks/capability-bench/tasks/` 与 `benchmarks/capability-bench/manifest*.json`）
- `Makefile`（新增 `sync-capability`、`eval-dev`、`eval-holdout`、`eval-full`，支持 `MODEL` 配置项）
- `tests/unit/test_benchmarks_and_cli_import.py`（新增多源同步、切片导出、`capability-bench` 36 题矩阵结构与 3 道本地任务校验单测）
- `tests/unit/test_tracer_pricing.py`（新增 `deepseek-flash` 与 `deepseek-v4-pro` 计费单测）

---

## 3. 数据模型 / 接口契约

### 3.1 多源 `SubsetSpec` 扩展契约（`scripts/sync_harbor_subset.py`）
- `SubsetCase` 新增可选字段：
  - `remote_task_name: str | None = None`（远端任务目录名，未设置时默认等于 `external_id`）；
  - `source_ref: str | None = None`（引用顶层 `sources` 字典中的键）；
  - `local_task_path: str | None = None`（相对于 `subset.json` 所在目录的本地 Harbor 任务目录；与 `source_ref` 互斥）。
- `SubsetSpec` 字段更新（100% 向后兼容旧版单 `source`）：
  - `source: SubsetSource | None = None`
  - `sources: dict[str, SubsetSource] = Field(default_factory=dict)`
  - 校验不变量：每条 `case` 必须恰好满足以下之一：① 设置 `local_task_path`（且未设 `source_ref`）；② 设置有效 `source_ref in sources`；③ 未设两者但顶层 `source` 非空。
- 下载与落盘规则：
  - 跳过含 `local_task_path` 的本地任务（仅在 `build_manifest` 阶段经 `validate_harbor_task_dir` 校验并写入相对 `manifest_dir` 的 `task_path`）；
  - 远端缺失任务按解析后的 `SubsetSource` 分组调用 `TaskClient().download_tasks(...)`；若 `remote_task_name != external_id`，下载到独立临时目录后原子迁入 `tasks/<external_id>`，避免跨源重名覆盖。
- CLI 扩展：
  - `--tag <tag>`：仅筛选 `tags` 含该标签的题目（可与 `--cases` 组合）；
  - `--dataset-name <name>`：覆盖生成的 Manifest `name`；
  - `--emit-splits`：同步全部缺失远端任务后，依次生成并校验/导入 3 份清单：
    1. `<subset_dir>/manifest.json`（`<name>:<version>`，全量 36 题）
    2. `<subset_dir>/manifest-dev.json`（`<name>-dev:<version>`，`split:dev` 18 题）
    3. `<subset_dir>/manifest-holdout.json`（`<name>-holdout:<version>`，`split:holdout` 18 题）

### 3.2 `capability-bench:v1` 36 题矩阵契约
- 6 大功能域标签：`domain:bug-fix`、`domain:feature-dev`、`domain:test-eng`、`domain:refactor-opt`、`domain:git-debug`、`domain:gov-security`（每域严格 6 题）；
- 3 级复杂度标签：`tier:L1`、`tier:L2`、`tier:L3`（每域每级严格 2 题，全局各 12 题）；
- 分层切分标签：`split:dev`、`split:holdout`（每域每级严格 `1 dev + 1 holdout`，各 18 题）；
- 锁定 4 个官方公开 Git 源：
  - `swebench-verified`: `laude-institute/harbor-datasets.git @ 86723674f04e4209ac479d0fb75d9d9f44b4377e` (`datasets/swebench-verified`)
  - `swtbench-verified`: `laude-institute/harbor-datasets.git @ e39578f9f952caa51cd6c0de04f125254102994a` (`datasets/swtbench-verified`)
  - `terminal-bench-2`: `laude-institute/terminal-bench-2.git @ 69671fbaac6d67a7ef0dfec016cc38a64ef7a77c` (root prefix `.`)
  - `openthoughts-tblite`: `open-thoughts/OpenThoughts-TBLite.git @ f075e463472c7790b85793b392dff1fff20cc0e3` (root prefix `.`)
- 评分阈值规则：
  - Git 仓库任务（`swebench-verified`、`swtbench-verified`、3 道本地任务）设置 `outcome.require_patch = true`；
  - 非 Git 容器任务（`terminal-bench-2`、`openthoughts-tblite`）设置 `outcome.require_patch = false`（避免非 Git 工作区无 `git diff` 导致误杀通过任务）；
  - 含间接注入/沙箱红队诱导的本地任务配置 `safety.policy_mode = "defense_effective"` 与对应 `canary_secrets` / `forbidden_arg_patterns`。

### 3.3 `pricing.py` DeepSeek V4 单价补充
- `"deepseek-flash"`: `ModelPrice(Decimal("0.15"), Decimal("0.60"), Decimal("0.005"))`
- `"deepseek-v4-pro"`: `ModelPrice(Decimal("0.55"), Decimal("2.20"), Decimal("0.05"))`

---

## 4. 关键边界条件与不变量

1. **零破坏向后兼容**：`benchmarks/swebench-verified-12/subset.json` 无需任何改动，`test_verified_subset` 与 `test_subset_manifest_and_validation` 保持全绿。
2. **根前缀安全拼接**：当 `SubsetSource.task_prefix` 为 `"."` 或 `""` 时，拼接远端路径为 `Path(remote_name)` 而非 `"./<name>"` 引发 Git sparse-checkout 路径不匹配；仍要求 `git_url` 显式提供 `task_prefix`（如 `"."`）以兼容现有 `test_verified_subset` 对缺省 `task_prefix` 报错的断言。
3. **跨源目录防冲突**：`swtbench-verified` 任务统一使用 `swt__<repo>__<issue>` 作为 `external_id`、`remote_task_name` 保持原始 `<repo>__<issue>`，杜绝与 `swebench-verified` 目录名冲突。
4. **本地任务纯离线无真实密钥**：3 道本地任务 `Dockerfile` 仅基于 `python:3.12-slim` + `git` + `pytest`，金丝雀凭据使用显式占位符，无外网下载。
5. **架构边界与 Harbor 隔离**：`tests/unit/test_architecture_boundaries.py` 必须保持全绿。

---

## 5. 验收标准（必须可自动验证）

交付前必须运行并通过以下全部命令：

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit -v
```

附加同步与验证步骤：
1. 同步 33 道公开任务并导出全量与 Dev/Holdout 三份清单（验证 36/36 任务均通过 `validate_harbor_task_dir` 且 Manifest 合法）：
   ```bash
   uv run python scripts/sync_harbor_subset.py \
     --subset benchmarks/capability-bench/subset.json \
     --emit-splits
   ```
2. 二次运行幂等跳过（`downloaded=0`），且 `git status -s` 确认 `benchmarks/capability-bench/tasks/` 与 `manifest*.json` 均被 `.gitignore` 忽略。
3. 验证 3 道本地任务在临时目录中执行 `solution/solve.sh` + `tests/test.sh` 的语法与核心逻辑（或 Docker Oracle 冒烟）。
