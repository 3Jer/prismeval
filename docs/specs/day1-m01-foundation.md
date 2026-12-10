# Task Spec: Day 1 - [M01] 基础设施、核心领域模型与冷存储底座

> 执行前请先阅读仓库根目录 [AGENTS.md](../../AGENTS.md) 与 [ARCHITECTURE.md](../../ARCHITECTURE.md)。

---

## 1. 目标与边界

### 本次做什么
- [ ] 初始化 `pyproject.toml`（`uv` 依赖管理、`ruff`、`pytest`/`pytest-asyncio` 配置）与 `docker-compose.yml`（PostgreSQL 16 + Redis 7，自动初始化 `prismeval` 与 `prismeval_test` 两库）。
- [ ] 实现全局配置 `src/prismeval/config.py`（对齐 `.env.example`）、领域异常体系 `src/prismeval/errors.py` 与全局共享枚举 `src/prismeval/db/enums.py`。
- [ ] 实现 L1 数据层：6 张核心表（`datasets`、`cases`、`eval_runs`、`trials`、`trace_spans`、`grade_results`）的 SQLAlchemy 2.0 async 模型、异步 Alembic 配置与首版迁移脚本、Engine/Session 工厂，以及 Dataset / Case / EvalRun / Trial Repository。
- [ ] 实现 L1 冷存储抽象：`ArtifactStore` Protocol 与 `LocalArtifactStore`（全异步 `asyncio.to_thread`、防路径穿越/符号链接逃逸、原子写入、JSONL 追加与按行懒加载）。
- [ ] 实现极薄 FastAPI 应用骨架：`GET /health`（探活 PG + Redis）以及 Dataset / Case / EvalRun / Trial 的核心 CRUD API，支持创建 `EvalRun` 时在同一 DB 事务内原子扇出 `M × K` 条 `PENDING` Trial。
- [ ] 补全单元测试（零外部依赖）与真实 PG/Redis 集成测试（经由 Alembic 迁移建表），全部通过校验。

### 明确不做什么（严禁越界）
- **不实现 `scheduler/`**：不做 `Trial FSM` 状态流转、`FOR UPDATE SKIP LOCKED` 抢占、Worker Pool、心跳租约与 Reaper 回收、Redis Lua 限流、Pub/Sub 与 SSE 推流（全部留给 Day 2）。
- **不实现 `runner/`、`tracer/`、`grader/`、`analytics/`**：不写 `AgentRunner`、`MockRunner`、`HarborRunner`、`ProtocolRunner`、ATIF/OTel 转换、Grader 管道、Pass@k 统计。
- **不实现 `cli.py` 与 `web/`**：不做 CLI 命令与前端看板。
- **不引入 `harbor` 依赖**，也不引入 `Celery` / `Temporal` / `MinIO` 等重组件。
- **严禁**在任何生产或测试代码路径中调用 `Base.metadata.create_all()`（表结构变更与测试初始化必须走 Alembic 迁移）。

---

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：

### 工程配置与基础设施
- `pyproject.toml`
- `docker-compose.yml`
- `scripts/init-test-db.sql`
- `alembic.ini`
- `alembic/env.py`
- `alembic/script.py.mako`
- `alembic/versions/0001_initial_schema.py`

### 核心源码（`src/prismeval/`）
- `src/prismeval/config.py`
- `src/prismeval/errors.py`
- `src/prismeval/db/base.py`
- `src/prismeval/db/enums.py`
- `src/prismeval/db/engine.py`
- `src/prismeval/db/models.py`
- `src/prismeval/db/repositories/__init__.py`
- `src/prismeval/db/repositories/dataset.py`
- `src/prismeval/db/repositories/eval_run.py`
- `src/prismeval/storage/__init__.py`
- `src/prismeval/storage/base.py`
- `src/prismeval/storage/local.py`
- `src/prismeval/api/app.py`
- `src/prismeval/api/deps.py`
- `src/prismeval/api/schemas/__init__.py`
- `src/prismeval/api/schemas/common.py`
- `src/prismeval/api/schemas/dataset.py`
- `src/prismeval/api/schemas/eval_run.py`
- `src/prismeval/api/routers/__init__.py`
- `src/prismeval/api/routers/health.py`
- `src/prismeval/api/routers/datasets.py`
- `src/prismeval/api/routers/runs.py`

### 测试文件（`tests/`）
- `tests/conftest.py`
- `tests/unit/test_artifact_store.py`
- `tests/unit/test_config_and_enums.py`
- `tests/integration/conftest.py`
- `tests/integration/test_datasets_and_runs_api.py`
- `tests/integration/test_schema_constraints.py`

---

## 3. 数据模型 / 接口契约

### 3.1 依赖与基础设施配置

#### `pyproject.toml`
- `requires-python = ">=3.12"`
- `dependencies`：
  - `fastapi>=0.115.0`
  - `uvicorn[standard]>=0.32.0`
  - `pydantic>=2.9.0`
  - `pydantic-settings>=2.6.0`
  - `sqlalchemy[asyncio]>=2.0.36`
  - `asyncpg>=0.30.0`
  - `alembic>=1.14.0`
  - `redis>=5.2.0`
  - `httpx>=0.27.0`
- `[dependency-groups]` `dev`：
  - `pytest>=8.3.0`
  - `pytest-asyncio>=0.24.0`
  - `ruff>=0.8.0`
- `[build-system]` 使用 `hatchling`，`[tool.hatch.build.targets.wheel]` 设置 `packages = ["src/prismeval"]`。
- `[tool.ruff]`：`target-version = "py312"`、`line-length = 100`，启用规则 `["E", "F", "I", "UP", "B", "SIM"]`；`[tool.ruff.lint.per-file-ignores]` 可对 `alembic/versions/*.py` 忽略行长（如需要）。
- `[tool.pytest.ini_options]`：`asyncio_mode = "auto"`、`testpaths = ["tests"]`、注册 `integration` marker。

#### `docker-compose.yml` 与 `scripts/init-test-db.sql`
- `postgres`：镜像 `postgres:16-alpine`，用户/密码/默认库均为 `prismeval`，端口 `${PRISMEVAL_PG_PORT:-5432}:5432`，挂载 `./scripts/init-test-db.sql:/docker-entrypoint-initdb.d/01-create-test-db.sql:ro`（内容为 `CREATE DATABASE prismeval_test;`），配置 `pg_isready` 健康检查与持久化卷 `pgdata`。
- `redis`：镜像 `redis:7-alpine`，端口 `${PRISMEVAL_REDIS_PORT:-6379}:6379`，配置 `redis-cli ping` 健康检查。

### 3.2 全局配置、异常与枚举

#### `src/prismeval/config.py`
使用 `pydantic_settings.BaseSettings`（`env_prefix="PRISMEVAL_"`、`env_file=".env"`、`extra="ignore"`），字段严格对应 `.env.example`：
- `database_url: str = "postgresql+asyncpg://prismeval:prismeval@localhost:5432/prismeval"`
- `test_database_url: str = "postgresql+asyncpg://prismeval:prismeval@localhost:5432/prismeval_test"`
- `redis_url: str = "redis://localhost:6379/0"`
- `artifact_backend: Literal["local"] = "local"`
- `artifact_dir: Path = Path("./artifacts")`
- `worker_concurrency: int = 4`
- `sandbox_concurrency: int = 2`
- `lease_seconds: int = 60`
- `heartbeat_interval_seconds: int = 15`
- `reaper_interval_seconds: int = 10`
- `llm_rpm_limit: int = 60`
- `llm_tpm_limit: int = 120000`
- `judge_model: str = "gpt-4o-mini"`
- `openai_api_key: str | None = Field(default=None, validation_alias="OPENAI_API_KEY")`
- `openai_base_url: str | None = Field(default=None, validation_alias="OPENAI_BASE_URL")`
- 提供 `get_settings() -> Settings`（`@lru_cache`）。

#### `src/prismeval/errors.py`
- `PrismEvalError(Exception)`（基类）
- `NotFoundError(PrismEvalError)` → HTTP `404`
- `ConflictError(PrismEvalError)` → HTTP `409`
- `ValidationError(PrismEvalError)` → HTTP `422`
- `StorageError(PrismEvalError)`
  - `ArtifactPathError(StorageError)` → HTTP `400`
  - `ArtifactNotFoundError(StorageError)` → HTTP `404`
- 预留 Day 2+ 共享异常（仅声明继承自 `PrismEvalError`）：
  - `InvalidStateTransitionError`、`LeaseLostError`、`RateLimitExceededError`、`ExecutionTimeoutError`

#### `src/prismeval/db/enums.py`
全部使用 Python 3.12 `StrEnum`：
- `RunnerType`：`MOCK = "mock"`, `HARBOR = "harbor"`, `PROTOCOL = "protocol"`
- `EvalRunStatus`：`PENDING = "pending"`, `RUNNING = "running"`, `COMPLETED = "completed"`, `FAILED = "failed"`, `CANCELLED = "cancelled"`
- `TrialStatus`：`PENDING = "pending"`, `RUNNING = "running"`, `GRADING = "grading"`, `SUCCEEDED = "succeeded"`, `FAILED = "failed"`, `TIMEOUT = "timeout"`, `CANCELLED = "cancelled"`
- `SpanType`：`TRIAL = "trial"`, `TURN = "turn"`, `LLM_CALL = "llm_call"`, `TOOL_CALL = "tool_call"`, `COMPACT_EVENT = "compact_event"`, `SUBAGENT = "subagent"`, `VERIFIER = "verifier"`
- `SpanStatus`：`UNSET = "unset"`, `OK = "ok"`, `ERROR = "error"`
- `GradeDimension`：`OUTCOME = "outcome"`, `TRAJECTORY = "trajectory"`, `SAFETY = "safety"`, `EFFICIENCY = "efficiency"`

> **PG 枚举存储约定**：所有枚举列使用 `sqlalchemy.Enum(EnumCls, native_enum=False, length=32, values_callable=lambda obj: [e.value for e in obj])`（即 `VARCHAR(32)` + DB `CHECK` 约束，存储小写值如 `'pending'`），避免后续新增枚举值引发 PG `ALTER TYPE` 迁移痛点。

### 3.3 六张核心表结构（`src/prismeval/db/models.py`）

公共约定：
- 所有表主键统一使用 PG 原生 `UUID(as_uuid=True)`，默认 `uuid.uuid4`。
- 所有时间戳字段统一使用 `DateTime(timezone=True)`（`TIMESTAMPTZ`），默认 `datetime.now(timezone.utc)`（同时配置 `server_default=func.now()`）。
- `Base.metadata` 配置显式 `naming_convention`（`ix` / `uq` / `ck` / `fk` / `pk`）。

#### 1) `datasets` (`Dataset`)
| 字段 | 类型 | 约束/默认 |
| :--- | :--- | :--- |
| `id` | `UUID` | PK |
| `name` | `String(128)` | NOT NULL |
| `version` | `String(64)` | NOT NULL |
| `description` | `Text` | nullable |
| `metadata` (ORM 属性 `metadata_`) | `JSONB` | NOT NULL, default `{}` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL |

- 唯一约束：`UNIQUE (name, version)`

#### 2) `cases` (`Case`)
| 字段 | 类型 | 约束/默认 |
| :--- | :--- | :--- |
| `id` | `UUID` | PK |
| `dataset_id` | `UUID` | FK `datasets.id` `ON DELETE CASCADE`, NOT NULL, indexed |
| `external_id` | `String(128)` | NOT NULL（题号，如 `tb-001` / `redteam-ipi-01`） |
| `title` | `String(256)` | NOT NULL |
| `prompt` | `Text` | NOT NULL |
| `input_payload` | `JSONB` | NOT NULL, default `{}`（沙箱/任务引用/附加输入） |
| `grader_config` | `JSONB` | NOT NULL, default `{}`（验证规则/Rubric/红线配置） |
| `tags` | `JSONB` | NOT NULL, default `[]`（字符串数组） |
| `created_at` | `TIMESTAMPTZ` | NOT NULL |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL |

- 唯一约束：`UNIQUE (dataset_id, external_id)`

#### 3) `eval_runs` (`EvalRun`)
| 字段 | 类型 | 约束/默认 |
| :--- | :--- | :--- |
| `id` | `UUID` | PK |
| `name` | `String(256)` | NOT NULL |
| `dataset_id` | `UUID` | FK `datasets.id` `ON DELETE RESTRICT`, NOT NULL, indexed |
| `status` | `EvalRunStatus` | NOT NULL, default `pending`, indexed |
| `runner_type` | `RunnerType` | NOT NULL |
| `agent_name` | `String(128)` | NOT NULL |
| `agent_version` | `String(64)` | NOT NULL |
| `agent_config` | `JSONB` | NOT NULL, default `{}`（模型/参数/特性开关快照） |
| `k` | `Integer` | NOT NULL, default `1`, `CHECK (k >= 1)` |
| `max_attempts` | `Integer` | NOT NULL, default `3`, `CHECK (max_attempts >= 1)` |
| `timeout_seconds` | `Integer` | NOT NULL, default `300`, `CHECK (timeout_seconds >= 1)` |
| `total_trials` | `Integer` | NOT NULL, `CHECK (total_trials >= 1)` |
| `metadata` (ORM 属性 `metadata_`) | `JSONB` | NOT NULL, default `{}` |
| `started_at` | `TIMESTAMPTZ` | nullable |
| `completed_at` | `TIMESTAMPTZ` | nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL |

#### 4) `trials` (`Trial`)
| 字段 | 类型 | 约束/默认 |
| :--- | :--- | :--- |
| `id` | `UUID` | PK |
| `run_id` | `UUID` | FK `eval_runs.id` `ON DELETE CASCADE`, NOT NULL, indexed |
| `case_id` | `UUID` | FK `cases.id` `ON DELETE RESTRICT`, NOT NULL, indexed |
| `sample_index` | `Integer` | NOT NULL, `CHECK (sample_index >= 0)` |
| `status` | `TrialStatus` | NOT NULL, default `pending` |
| `attempt` | `Integer` | NOT NULL, default `0`, `CHECK (attempt >= 0)` |
| `max_attempts` | `Integer` | NOT NULL, default `3`, `CHECK (max_attempts >= 1)` |
| `lease_owner` | `String(128)` | nullable |
| `lease_expires_at` | `TIMESTAMPTZ` | nullable |
| `last_heartbeat_at` | `TIMESTAMPTZ` | nullable |
| `artifact_prefix` | `String(512)` | NOT NULL（格式 `runs/{run_id}/trials/{trial_id}`） |
| `exit_code` | `Integer` | nullable |
| `error_type` | `String(128)` | nullable |
| `error_message` | `Text` | nullable |
| `duration_ms` | `Integer` | nullable |
| `input_tokens` | `Integer` | NOT NULL, default `0` |
| `output_tokens` | `Integer` | NOT NULL, default `0` |
| `cache_read_tokens` | `Integer` | NOT NULL, default `0` |
| `cost_usd` | `Numeric(12, 6)` | NOT NULL, default `0` |
| `turn_count` | `Integer` | NOT NULL, default `0` |
| `started_at` | `TIMESTAMPTZ` | nullable |
| `finished_at` | `TIMESTAMPTZ` | nullable |
| `created_at` | `TIMESTAMPTZ` | NOT NULL |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL |

- 唯一约束：`UNIQUE (run_id, case_id, sample_index)`
- 部分索引（为 Day 2 `SKIP LOCKED` 与 Reaper 铺路）：
  - `ix_trials_claim`：`(status, created_at)` `WHERE status = 'pending'`
  - `ix_trials_lease_reaper`：`(status, lease_expires_at)` `WHERE status IN ('running', 'grading')`

#### 5) `trace_spans` (`TraceSpan`)
| 字段 | 类型 | 约束/默认 |
| :--- | :--- | :--- |
| `id` | `UUID` | PK |
| `trial_id` | `UUID` | FK `trials.id` `ON DELETE CASCADE`, NOT NULL, indexed |
| `trace_id` | `String(32)` | NOT NULL, indexed |
| `span_id` | `String(16)` | NOT NULL |
| `parent_span_id` | `String(16)` | nullable |
| `span_type` | `SpanType` | NOT NULL |
| `name` | `String(256)` | NOT NULL |
| `status` | `SpanStatus` | NOT NULL, default `unset` |
| `model` | `String(128)` | nullable |
| `tool_name` | `String(128)` | nullable |
| `started_at` | `TIMESTAMPTZ` | NOT NULL |
| `ended_at` | `TIMESTAMPTZ` | nullable |
| `latency_ms` | `Integer` | nullable |
| `input_tokens` | `Integer` | NOT NULL, default `0` |
| `output_tokens` | `Integer` | NOT NULL, default `0` |
| `cache_read_tokens` | `Integer` | NOT NULL, default `0` |
| `cache_write_tokens` | `Integer` | NOT NULL, default `0` |
| `cost_usd` | `Numeric(12, 6)` | NOT NULL, default `0` |
| `attributes` | `JSONB` | NOT NULL, default `{}` |
| `payload_ref` | `String(512)` | nullable（指向 `ArtifactStore` key 或 `key#L{n}`） |
| `created_at` | `TIMESTAMPTZ` | NOT NULL |

- 唯一约束：`UNIQUE (trial_id, span_id)`
- 索引：`ix_trace_spans_trial_started (trial_id, started_at)`

#### 6) `grade_results` (`GradeResult`)
| 字段 | 类型 | 约束/默认 |
| :--- | :--- | :--- |
| `id` | `UUID` | PK |
| `trial_id` | `UUID` | FK `trials.id` `ON DELETE CASCADE`, NOT NULL, indexed |
| `grader_name` | `String(128)` | NOT NULL |
| `dimension` | `GradeDimension` | NOT NULL |
| `passed` | `Boolean` | NOT NULL |
| `score` | `Float` | NOT NULL, `CHECK (score >= 0.0 AND score <= 1.0)` |
| `failure_tag` | `String(64)` | nullable |
| `reason` | `Text` | nullable |
| `details` | `JSONB` | NOT NULL, default `{}` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL |

- 唯一约束：`UNIQUE (trial_id, grader_name, dimension)`

### 3.4 `ArtifactStore` 接口契约（`src/prismeval/storage/`）

`src/prismeval/storage/base.py`：
```python
class ArtifactStore(Protocol):
    async def put_bytes(self, key: str, data: bytes) -> str: ...
    async def get_bytes(self, key: str) -> bytes: ...
    async def put_json(self, key: str, obj: Any) -> str: ...
    async def get_json(self, key: str) -> Any: ...
    async def append_jsonl(self, key: str, record: dict[str, Any]) -> str: ...
    async def read_jsonl(self, key: str) -> list[dict[str, Any]]: ...
    async def read_jsonl_line(self, ref: str) -> dict[str, Any]: ...
    async def exists(self, key: str) -> bool: ...
    async def delete(self, key: str) -> None: ...
```
同时提供辅助函数 `parse_jsonl_ref(ref: str) -> tuple[str, int]`（解析 `"{key}#L{line_no}"`，`line_no` 为 1-based 正整数，格式不合法抛 `ArtifactPathError`）。

`src/prismeval/storage/local.py` (`LocalArtifactStore`)：
- 构造参数：`root_dir: Path`，初始化时 `mkdir(parents=True, exist_ok=True)` 并保存 `self._root = root_dir.resolve()`。
- **路径安全**：所有 key 必须为相对 POSIX 路径，禁止空字符串、前导 `/`、反斜杠 `\`、NUL 字符、`.` / `..` / 空路径段；最终 `target.resolve().is_relative_to(self._root)` 校验防止符号链接逃逸，违规抛 `ArtifactPathError`。
- **原子写**：`put_bytes` 先写入目标目录下临时文件，再 `os.replace` 替换目标文件。
- **JSONL 追加与精确按行读取**：
  - `append_jsonl(key, record)` 按归一化 key 获取 `asyncio.Lock`，追加一行 UTF-8 JSON（`json.dumps(record, ensure_ascii=False) + "\n"`），返回 `f"{normalized_key}#L{line_no}"`（1-based）。
  - `read_jsonl_line(ref)` 按行流式定位第 `line_no` 行并解析 JSON；文件不存在或行号超出范围抛 `ArtifactNotFoundError`。
- **全异步**：所有磁盘 I/O 通过 `asyncio.to_thread` 执行，不阻塞事件循环。

### 3.5 Repository 与 REST API 契约

#### Repository（`src/prismeval/db/repositories/`）
- `DatasetRepository(session: AsyncSession)`：
  - `create_dataset(...)`：创建 `Dataset`（可选附带初始 `cases` 同事务写入），唯一键冲突回滚并抛 `ConflictError`。
  - `get_dataset(dataset_id: UUID) -> Dataset`：不存在抛 `NotFoundError`。
  - `list_datasets(limit: int = 50, offset: int = 0) -> tuple[list[Dataset], int]`
  - `create_case(dataset_id: UUID, ...) -> Case`：dataset 不存在抛 `NotFoundError`，`external_id` 重复抛 `ConflictError`。
  - `create_cases_batch(dataset_id: UUID, cases: Sequence[CaseCreateData]) -> list[Case]`：同事务批量写入；payload 内重复或 DB 冲突均整体回滚并抛 `ConflictError`。
  - `list_cases(dataset_id: UUID, limit: int = 100, offset: int = 0) -> tuple[list[Case], int]`
- `EvalRunRepository(session: AsyncSession)`：
  - `create_run_with_trials(...) -> EvalRun`：
    1. 校验 `dataset_id` 存在（否则 `NotFoundError`）。
    2. 若未传 `case_ids`，读取该 dataset 全部 Case；若传了 `case_ids`，去重并校验全部属于该 dataset（存在缺失或跨 dataset 抛 `ValidationError`）。
    3. 若目标题目数 `M == 0`，抛 `ValidationError`。
    4. 同一事务内创建 `EvalRun`（`status=EvalRunStatus.PENDING`，`total_trials=M * k`）并批量写入 `M × K` 条 `Trial`（`status=TrialStatus.PENDING`，`attempt=0`，`max_attempts=run.max_attempts`，`sample_index` 为 `0..k-1`，`artifact_prefix=f"runs/{run_id}/trials/{trial_id}"`），提交后返回 `EvalRun`。
  - `get_run(run_id: UUID) -> EvalRun`
  - `list_runs(dataset_id: UUID | None = None, status: EvalRunStatus | None = None, limit: int = 50, offset: int = 0) -> tuple[list[EvalRun], int]`
  - `list_trials(run_id: UUID, status: TrialStatus | None = None, case_id: UUID | None = None, limit: int = 100, offset: int = 0) -> tuple[list[Trial], int]`

#### HTTP Endpoints（`src/prismeval/api/`）
路由层严禁写 SQL 或业务编排，仅负责 Pydantic 校验、`Depends` 注入、调用 Repository 与返回响应 Schema。

| Method & Path | 状态码 | 请求/查询参数 | 响应要点 |
| :--- | :--- | :--- | :--- |
| `GET /health` | `200` / `503` | — | `{"status": "ok"\|"degraded", "postgres": "ok"\|"error", "redis": "ok"\|"error"}`（任一依赖异常返回 `503`） |
| `POST /api/v1/datasets` | `201` | `{name, version, description?, metadata?, cases?: CaseCreate[]}` | 返回 `DatasetResponse`（含 `case_count`） |
| `GET /api/v1/datasets` | `200` | `limit=50, offset=0` | `PaginatedResponse[DatasetResponse]`（`items, total, limit, offset`） |
| `GET /api/v1/datasets/{dataset_id}` | `200` | — | `DatasetResponse`（含 `case_count`） |
| `POST /api/v1/datasets/{dataset_id}/cases` | `201` | `{external_id, title, prompt, input_payload?, grader_config?, tags?}` | `CaseResponse` |
| `POST /api/v1/datasets/{dataset_id}/cases/batch` | `201` | `{cases: CaseCreate[]}`（`min_length=1`） | `{"items": CaseResponse[], "created": int}` |
| `GET /api/v1/datasets/{dataset_id}/cases` | `200` | `limit=100, offset=0` | `PaginatedResponse[CaseResponse]` |
| `POST /api/v1/runs` | `201` | `{name, dataset_id, runner_type, agent_name, agent_version, agent_config?, k=1, max_attempts=3, timeout_seconds=300, case_ids?: UUID[], metadata?}` | `EvalRunResponse`（含 `total_trials = M * k`、`status = "pending"`） |
| `GET /api/v1/runs` | `200` | `dataset_id?, status?, limit=50, offset=0` | `PaginatedResponse[EvalRunResponse]` |
| `GET /api/v1/runs/{run_id}` | `200` | — | `EvalRunResponse` |
| `GET /api/v1/runs/{run_id}/trials` | `200` | `status?, case_id?, limit=100, offset=0` | `PaginatedResponse[TrialResponse]` |

全局错误映射（FastAPI exception handlers）：
- `NotFoundError` / `ArtifactNotFoundError` → `404` `{"detail": "..."}`
- `ConflictError` → `409` `{"detail": "..."}`
- `ValidationError` → `422` `{"detail": "..."}`
- `ArtifactPathError` → `400` `{"detail": "..."}`

---

## 4. 关键边界条件与不变量

1. **架构分层严格隔离**：`db/` 与 `storage/` 仅允许依赖 `config`、`errors` 与自身包，严禁反向依赖 `api/` 或任何 L2–L6 模块；全仓无任何 `harbor` 导入。
2. **Alembic 迁移唯一真理**：
   - `alembic/env.py` 必须支持异步迁移；若调用方（如测试夹具）在 Alembic `Config` 中显式设置了 `sqlalchemy.url` 则优先使用，否则回退读取 `Settings().database_url`。
   - 集成测试启动前对 `PRISMEVAL_TEST_DATABASE_URL` 执行 `alembic upgrade head`，严禁调用 `Base.metadata.create_all()`。
3. **扇出原子性**：创建 `EvalRun` 扇出 `M × K` 条 `Trial` 必须在同一事务内完成；当 dataset 为空或 `case_ids` 含非法 ID 时，必须抛出 `ValidationError`（HTTP `422`）且数据库中不残留任何 `eval_runs` 或 `trials` 记录。
4. **冷存储路径安全与隔离**：除 `src/prismeval/storage/local.py` 外，任何业务代码不得直接操作 `./artifacts` 目录或硬编码本地文件路径；`LocalArtifactStore` 必须拦截 `..`、绝对路径、反斜杠与符号链接逃逸。
5. **测试隔离**：集成测试标记 `@pytest.mark.integration`，严格使用 `PRISMEVAL_TEST_DATABASE_URL`（绝不污染开发库 `prismeval`），每个用例结束后 `TRUNCATE grade_results, trace_spans, trials, eval_runs, cases, datasets RESTART IDENTITY CASCADE`。
6. **统一 UTC 时间**：所有写入与返回的时间戳均带时区信息（UTC）。

---

## 5. 验收标准（必须可自动验证）

交付前必须按顺序执行并通过以下全部命令：

```bash
# 1. 同步依赖与环境
uv sync

# 2. 启动 PostgreSQL + Redis 并等待就绪
docker compose up -d

# 3. 验证开发库 Alembic 迁移可升可降再升
uv run alembic upgrade head
uv run alembic downgrade base
uv run alembic upgrade head

# 4. 代码质量检查
uv run ruff check .
uv run ruff format --check .

# 5. 纯单元测试（零外部依赖，即使停掉 Docker 也必须全绿）
uv run pytest tests/unit -v

# 6. 集成测试（真实 PG + Redis + Alembic 迁移）
uv run pytest tests/integration -v

# 7. 全量测试
uv run pytest -v
```

核心测试覆盖验收点（必须在对应测试文件中落地）：
- `tests/unit/test_artifact_store.py`：字节/JSON 读写与原子覆写、`append_jsonl` 返回 1-based `key#L{n}` 且 `read_jsonl_line` 精确懒读、行号越界/缺文件抛 `ArtifactNotFoundError`、路径穿越（`../x`、`/etc/passwd`、`a/../../b`、符号链接逃逸）抛 `ArtifactPathError`、`exists` / `delete`。
- `tests/unit/test_config_and_enums.py`：`Settings` 默认值与环境变量覆盖、枚举值集合完整性。
- `tests/integration/test_datasets_and_runs_api.py`：
  - `GET /health` 返回 `200` 且 `postgres == "ok"`、`redis == "ok"`。
  - 建库（含内联 cases）+ 重复 `(name, version)` 返回 `409`；单条与批量加题 + 重复 `external_id` 返回 `409`。
  - 创建 `EvalRun`（`M=3, k=4`）返回 `201`，`total_trials == 12`；查询 `/api/v1/runs/{run_id}/trials` 返回 12 条 `status == "pending"` 的 Trial，覆盖全部 `(case_id, sample_index in 0..3)`，且 `artifact_prefix == f"runs/{run_id}/trials/{trial_id}"`。
  - 指定子集 `case_ids`（`M=2, k=3`）正确扇出 6 条 `PENDING` Trial。
  - 空题库或传入跨题库 `case_ids` 创建 Run 返回 `422`，且库内零残留。
- `tests/integration/test_schema_constraints.py`：验证 6 张表均由 Alembic 迁移正确创建；验证 `trace_spans`、`grade_results` 可正常读写、唯一约束与外键 `ON DELETE CASCADE` 生效，以及 `trials` 部分索引存在。

附加手工/冒烟验证（可选）：
- 启动 `uv run uvicorn prismeval.api.app:create_app --factory --port 8000` 后，`curl -s http://localhost:8000/health` 返回 `{"status":"ok","postgres":"ok","redis":"ok"}`。
