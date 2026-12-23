# Task Spec: EvalRun 测试数据导出与删除（Export & Delete）

> 执行前请先阅读仓库根目录 `AGENTS.md` 与 `ARCHITECTURE.md`。

## 1. 目标与边界

### 本次做什么
- [ ] **L1 存储前缀能力**：为 `ArtifactStore` 协议与 `LocalArtifactStore` 增加安全的 `list_keys(prefix)` 与 `delete_prefix(prefix)`，供导出归档与删除清理复用（禁止在 `storage/local.py` 外裸读写 `artifacts/`）。
- [ ] **L1 终态 Run 删除**：在 `EvalRunRepository` 新增 `delete_run(run_id)`，在事务行锁内校验存在性与终态约束（拒绝 `pending` / `running` 及仍含活跃 Trial 的 Run，返回 `ConflictError` / HTTP 409），通过外键 `ON DELETE CASCADE` 级联清理 `trials` / `trace_spans` / `grade_results`。
- [ ] **L6 统一导出与删除服务**：新增 `src/prismeval/analytics/run_data.py`（`RunDataService`），供 API 与 CLI 共享：
  - 支持 `json`（结构化汇总 + Trials + Grades + Artifact 索引）、`csv`（扁平 Trial 指标与各维度评分报表）、`archive`（`.tar.gz` 完整归档包，含 `manifest.json`、`run.json`、`trials.csv`、`spans.jsonl` 与全部冷存储产物文件）。
  - 支持 `delete_run(run_id)`：先事务删除 DB 记录，再通过 `ArtifactStore.delete_prefix` 清理 `runs/<run_id>` 及各 Trial 自定义前缀下的冷存储文件。
- [ ] **API / CLI / Makefile 入口**：
  - `GET /api/v1/runs/{run_id}/export?format=json|csv|archive&pass_mode=overall|outcome`
  - `DELETE /api/v1/runs/{run_id}`
  - `prismeval export-run <run_id> [--format json|csv|archive] [--pass-mode overall|outcome] [--output <path>]`
  - `prismeval delete-run <run_id> [--yes] [--format table|json]`
  - `Makefile` 快捷目标 `export-run`、`delete-run`。
- [ ] **Web UI（Runs Console）**：
  - 在 Run 详情顶部提供导出菜单（JSON / CSV / Archive `.tar.gz`）与带二次确认弹窗的 Delete Run 按钮（活跃 Run 禁用删除并给出提示；删除成功后更新左侧列表、清理 Compare 选中状态并切换视图）。

### 明确不做什么（严禁越界）
- 不实现 `Dataset` 或单条 `Trial` 的删除与导出。
- 不支持自动强制取消并删除活跃（`pending` / `running`）Run（须先调用既有 Cancel，进入终态后再删除）。
- 不新增数据库表或 Alembic 迁移（复用现有外键 `ON DELETE CASCADE` 约束）。
- 不修改 Harbor 隔离边界（`harbor_runner.py` / `treejcode_agent.py`）。

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：
- `src/prismeval/storage/base.py`：在 `ArtifactStore` Protocol 增加 `list_keys`、`delete_prefix`
- `src/prismeval/storage/local.py`：实现防符号链接穿越的 `list_keys`、`delete_prefix`
- `src/prismeval/db/repositories/eval_run.py`：新增 `DeletedRunRecord` 与 `EvalRunRepository.delete_run`
- `src/prismeval/analytics/run_data.py`（新增）：`ExportFormat`、`RunExportData`、`RunDeleteResult`、`RunDataService`、JSON/CSV/tar.gz 序列化逻辑
- `src/prismeval/api/schemas/eval_run.py`：新增 `EvalRunDeleteResponse`
- `src/prismeval/api/deps.py`：新增 `get_run_data_service` / `RunData` 依赖注入
- `src/prismeval/api/routers/runs.py`：新增 `GET /{run_id}/export` 与 `DELETE /{run_id}`
- `src/prismeval/cli.py`：新增 `export-run` 与 `delete-run` 子命令
- `Makefile`：新增 `export-run`、`delete-run` 快捷目标与 `.PHONY` 声明
- `web/src/types/api.ts`、`web/src/lib/api.ts`、`web/src/pages/RunsConsolePage.tsx`：前端导出与二次确认删除
- `tests/unit/test_architecture_boundaries.py`：允许 L6 `analytics` 调用 L1 `storage`（符合 `AGENTS.md` §4.1）
- `tests/unit/test_artifact_store.py`：补充 `list_keys` / `delete_prefix` 及防路径/符号链接穿越测试
- `tests/unit/test_run_export_and_delete.py`（新增）：覆盖 DB 终态约束、409/404、JSON/CSV/tar.gz 导出内容、冷存储清理、API 与 CLI 行为
- `tests/unit/test_makefile_contract.py`：覆盖 `export-run`、`delete-run` 合同
- `web/src/lib/__tests__/api.test.ts`（新增）：覆盖导出文件名解析与删除/导出 API 请求逻辑

## 3. 数据模型 / 接口契约

### 3.1 L1 Storage Protocol
```python
class ArtifactStore(Protocol):
    ...

    async def list_keys(self, prefix: str) -> list[str]: ...
    async def delete_prefix(self, prefix: str) -> int: ...
```
- `prefix` 须为合法的相对路径（同 `_resolve_key` 校验规则，拒绝空串、`..`、绝对路径、反斜杠、NUL 字节、符号链接）。
- `list_keys(prefix)`：前缀不存在返回 `[]`；存在时递归返回相对 `root` 的 POSIX key 升序列表（仅常规文件；遇到符号链接目录或文件抛 `ArtifactPathError`）。
- `delete_prefix(prefix)`：前缀不存在幂等返回 `0`；存在时安全删除该前缀下所有常规文件并清理空子目录（防符号链接逃逸，不删除存储根目录），返回删除的文件数。

### 3.2 L1 Repository Delete Contract
```python
@dataclass(frozen=True, slots=True)
class DeletedRunRecord:
    run_id: UUID
    run_name: str
    status: EvalRunStatus
    deleted_trials: int
    artifact_prefixes: tuple[str, ...]
```
- `EvalRunRepository.delete_run(run_id: UUID) -> DeletedRunRecord`：
  - 使用 `SELECT ... FROM eval_runs WHERE id = :run_id FOR UPDATE` 加行锁读取。
  - 不存在 → `NotFoundError`。
  - `run.status in {EvalRunStatus.PENDING, EvalRunStatus.RUNNING}` → `ConflictError`。
  - 若存在 `Trial.status in {TrialStatus.PENDING, TrialStatus.RUNNING, TrialStatus.GRADING}` → `ConflictError`。
  - 读取关联 Trial 数量及去重后的 `artifact_prefix` 列表，删除 `EvalRun` 并提交事务。

### 3.3 L6 Service & HTTP API
- `GET /api/v1/runs/{run_id}/export`
  - Query: `format: Literal["json", "csv", "archive"] = "json"`, `pass_mode: PassMode = PassMode.OVERALL`
  - Response:
    - `json`: `200 OK`, `Content-Type: application/json; charset=utf-8`, `Content-Disposition: attachment; filename="run-<slug>-<short_id>.json"`
    - `csv`: `200 OK`, `Content-Type: text/csv; charset=utf-8`, `Content-Disposition: attachment; filename="run-<slug>-<short_id>.csv"`
    - `archive`: `200 OK`, `Content-Type: application/gzip`, `Content-Disposition: attachment; filename="run-<slug>-<short_id>.tar.gz"`
  - Errors: `404`（Run 不存在）、`422`（参数非法）。
- `DELETE /api/v1/runs/{run_id}`
  - Response `200 OK`:
    ```json
    {
      "run_id": "<uuid>",
      "run_name": "...",
      "status": "completed",
      "deleted_trials": 54,
      "deleted_artifact_files": 420
    }
    ```
  - Errors: `404`（Run 不存在）、`409`（Run 处于活跃状态或仍有活跃 Trial）。

### 3.4 Archive `.tar.gz` 结构
根前缀 `<archive_root>/`（如 `run-<slug>-<short_id>/`）：
- `manifest.json`：导出 schema 版本、时间戳、run/dataset 元信息、文件统计
- `run.json`：结构化导出（`run`, `dataset`, `summary`, `trials` 含各维度 `grades` 及 `artifact_keys`）
- `trials.csv`：扁平 Trial 指标与维度评分表
- `spans.jsonl`：该 Run 全部 `TraceSpan`（按 `trial_id`, `started_at`, `span_id` 排序，NDJSON）
- `artifacts/<key>`：从 `ArtifactStore` 读取的冷存储原始文件

### 3.5 CLI 契约
- `prismeval export-run <run_id> [--format json|csv|archive] [--pass-mode overall|outcome] [--output <path>]`
  - `json`/`csv` 未指定 `--output` 时写入 `stdout`；指定 `--output` 时写文件并在 `stderr` 打印路径。
  - `archive` 未指定 `--output` 时自动写入 `./run-<slug>-<short_id>.tar.gz` 并输出保存路径，避免向终端输出二进制流。
- `prismeval delete-run <run_id> [--yes] [--format table|json]`
  - 未传 `--yes` 时拒绝执行（交互终端询问确认；非交互终端返回非零退出码并提示传 `--yes`）。

## 4. 关键边界条件与不变量
1. **终态保护与行锁**：`delete_run` 必须在事务内锁定 `eval_runs` 行再复核状态与活跃 Trial，防止并发 Worker 正在写入。
2. **先 DB 后冷存储**：数据库删除事务提交成功后再清理冷存储前缀，避免 DB 事务回滚导致冷存储丢失；若个别冷存储清理失败，记录 warning 日志但不破坏已提交的 DB 一致性。
3. **CSV 注入与编码安全**：使用 Python 标准 `csv.writer` 正确转义换行/引号/逗号，UTF-8 编码。
4. **文件名安全**：导出下载文件名对 `run.name` 做白名单字符清理（仅保留 ASCII 字母数字与 `-`/`_`，截断长度），防止 `Content-Disposition` 注入与路径穿越。
5. **全链路异步**：压缩打包、文件写入、本地目录扫描/删除均经 `asyncio.to_thread` 隔离，不阻塞 FastAPI 事件循环。
6. **单向依赖**：`api/` 仅做参数校验与依赖注入；`analytics`（L6）调用 `db`、`storage`、`grader`、`tracer` 公开接口，无反向依赖。

## 5. 验收标准（必须可自动验证）

交付前必须运行并通过以下全部命令：

```bash
cd /home/yefei/projects/prismeval && make check
```

包含：
- `uv run ruff check .`
- `uv run ruff format --check .`
- `uv run pytest tests/unit -v`（覆盖架构边界、storage 前缀安全、DB 终态删除、JSON/CSV/tar.gz 导出、API/CLI、Makefile 合同）
- `cd web && npm run typecheck && npm run test && npm run build`
