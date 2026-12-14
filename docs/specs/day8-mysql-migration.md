# Task Spec: Day 8 - 关系型数据库底座迁移（PostgreSQL → MySQL 8.4 InnoDB）

> 执行前请先阅读仓库根目录 [AGENTS.md](../../AGENTS.md) 与 [ARCHITECTURE.md](../../ARCHITECTURE.md)。  
> 本文档定义将 PrismEval 关系型数据库从 PostgreSQL 16 (`asyncpg`) **完整替换为 MySQL 8.4 LTS InnoDB (`aiomysql`)** 的精确契约与验收标准。

---

## 1. 目标与边界

### 本次做什么
- [ ] **基础设施与依赖切换**：将 `pyproject.toml`、`docker-compose.yml`、`.env.example`、`scripts/init-test-db.sql`、`.github/workflows/ci.yml` 全面切换为 **MySQL 8.4 + `aiomysql` + `cryptography`**，并显式固定服务端与客户端的 `READ COMMITTED` 隔离级别、UTC 时区（`+00:00`）与大小写敏感字符序（`utf8mb4_0900_as_cs`）。
- [ ] **L1 数据层与 Alembic 重构**：
  - 新增 `src/prismeval/db/types.py`，提供 `UTCDateTime`（`DATETIME(6)` + UTC aware 自动转换）、`LongText`（`MEDIUMTEXT`）以及类型化 MySQL 服务端时间表达式（`db_now()`、`db_clock_now()`、`db_now_plus_seconds()`）。
  - 重构 `src/prismeval/db/engine.py`、`src/prismeval/db/models.py`、`src/prismeval/db/repositories/dataset.py`、`src/prismeval/db/repositories/eval_run.py`，彻底移除全部 `sqlalchemy.dialects.postgresql` 依赖与 PG 专属语法。
  - 重写初始迁移脚本 `alembic/versions/0001_initial_schema.py` 为标准 MySQL 8.4 DDL（支持完整 `upgrade()` 与 `downgrade()`）。
- [ ] **L2 / L4 / L5 SQL 与锁语义适配**：
  - 重构 `src/prismeval/scheduler/store.py`，消灭全部 `RETURNING`、可写 CTE、`FOR UPDATE OF` 多表 JOIN 锁父表风险以及 PG 时间函数，严格保持 `FOR UPDATE SKIP LOCKED` 并发互斥、租约心跳、Fencing 防僵尸写与 `cancel_run` 语义不变量。
  - 适配 `src/prismeval/tracer/writer.py`、`src/prismeval/grader/writer.py`、`src/prismeval/grader/pipeline.py` 的时间函数与批量插入回读。
- [ ] **API 契约与前端健康状态同步**：
  - 将 `GET /health` 响应字段 `postgres` 统一改为 `database`，同步更新 `web/src/types/api.ts` 与 `web/src/components/Layout.tsx`。
  - 在 Pydantic Schema 层显式拒绝字符串中的 NUL 字符（`\x00`）与非有限浮点数（`NaN`/`Infinity`），保持 API `422` 校验行为不退化。
- [ ] **测试与顶层文档同步**：
  - 适配全部受影响的单元测试与真实 MySQL + Redis 集成测试，新增 MySQL 关键特性（`READ COMMITTED`、UTC 微秒精度、64-bit `DOUBLE`、`utf8mb4_0900_as_cs` 大小写敏感）回归断言。
  - 同步更新 `ARCHITECTURE.md`、`AGENTS.md`、`README.md` 中关于 PostgreSQL 的描述为 MySQL 8.4 (InnoDB)。

### 明确不做什么（严禁越界）
- **不做 PostgreSQL + MySQL 双库兼容**：彻底移除 `asyncpg` 与 `sqlalchemy.dialects.postgresql`，不维护双迁移分支或双 CI 矩阵。
- **不改动业务算法与外层功能**：不修改 Trial FSM 转移矩阵（`scheduler/fsm.py`）、Redis Lua 限流脚本（`scheduler/lua/token_bucket.lua`）、`storage/`、`runner/`、`analytics/` 计算逻辑及前端页面交互流程。
- **不破坏 6 层单向依赖红线与 Harbor 隔离边界**：`tests/unit/test_architecture_boundaries.py` 必须保持全绿。
- **不修改历史 Spec 文件**（`docs/specs/day1-*.md` ~ `docs/specs/day7-*.md` 保持原样作为演进记录）。
- **严禁调用 `Base.metadata.create_all()`**：测试与开发建表必须全部经由 `alembic upgrade head`。

---

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：

### 依赖、环境与 CI 配置（修改）
- `pyproject.toml`
- `uv.lock`（经 `uv sync` 自动更新）
- `docker-compose.yml`
- `.env.example`
- `scripts/init-test-db.sql`
- `.github/workflows/ci.yml`

### 核心后端源码（新增 / 修改）
- `src/prismeval/config.py`
- `src/prismeval/db/types.py`（**新增**）
- `src/prismeval/db/engine.py`
- `src/prismeval/db/models.py`
- `src/prismeval/db/repositories/dataset.py`
- `src/prismeval/db/repositories/eval_run.py`
- `src/prismeval/scheduler/store.py`
- `src/prismeval/tracer/writer.py`
- `src/prismeval/grader/writer.py`
- `src/prismeval/grader/pipeline.py`
- `src/prismeval/api/schemas/common.py`
- `src/prismeval/api/schemas/dataset.py`
- `src/prismeval/api/deps.py`
- `alembic/versions/0001_initial_schema.py`（重写）

### 前端看板（修改）
- `web/src/types/api.ts`
- `web/src/components/Layout.tsx`

### 测试文件（修改）
- `tests/unit/test_config_and_enums.py`
- `tests/integration/conftest.py`
- `tests/integration/test_schema_constraints.py`
- `tests/integration/test_datasets_and_runs_api.py`
- `tests/integration/test_scheduler_skip_locked_and_fencing.py`
- `tests/integration/test_tracer_and_api.py`
- `tests/integration/test_grader_pipeline_and_api.py`

### 顶层文档（修改）
- `ARCHITECTURE.md`
- `AGENTS.md`
- `README.md`

---

## 3. 数据模型 / 接口契约

### 3.1 依赖、容器与连接配置

#### `pyproject.toml`
- 移除 `"asyncpg>=0.30.0"`。
- 新增：
  - `"aiomysql>=0.2.0"`
  - `"cryptography>=43.0.0"`（MySQL 8.4 默认 `caching_sha2_password` 认证插件必需，缺少会在建连时抛出 `RuntimeError`）
- `[tool.pytest.ini_options]` 的 `markers` 更新为：
  - `"integration: requires MySQL and Redis"`

#### `docker-compose.yml` 与 `scripts/init-test-db.sql`
- 将 `postgres` 服务替换为 `mysql`（`redis` 保持不变）：
  - `image: mysql:8.4`
  - `command`:
    ```yaml
    command:
      - --default-time-zone=+00:00
      - --transaction-isolation=READ-COMMITTED
      - --character-set-server=utf8mb4
      - --collation-server=utf8mb4_0900_as_cs
    ```
  - `environment`:
    - `MYSQL_ROOT_PASSWORD: prismeval_root`
    - `MYSQL_DATABASE: prismeval`
    - `MYSQL_USER: prismeval`
    - `MYSQL_PASSWORD: prismeval`
  - `ports`: `["${PRISMEVAL_MYSQL_PORT:-3306}:3306"]`
  - `volumes`:
    - `mysqldata:/var/lib/mysql`
    - `./scripts/init-test-db.sql:/docker-entrypoint-initdb.d/01-create-test-db.sql:ro`
  - `healthcheck`:
    - `test: ["CMD", "mysqladmin", "ping", "-h", "127.0.0.1", "-u", "prismeval", "-pprismeval"]`
    - `interval: 5s`, `timeout: 3s`, `retries: 15`
  - `volumes` 节将 `pgdata:` 替换为 `mysqldata:`。
- `scripts/init-test-db.sql` 内容：
  ```sql
  CREATE DATABASE IF NOT EXISTS prismeval_test
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_0900_as_cs;
  GRANT ALL PRIVILEGES ON prismeval_test.* TO 'prismeval'@'%';
  FLUSH PRIVILEGES;
  ```

#### `src/prismeval/config.py` 与 `.env.example`
- 默认连接串更新为：
  - `database_url: str = "mysql+aiomysql://prismeval:prismeval@localhost:3306/prismeval?charset=utf8mb4"`
  - `test_database_url: str = "mysql+aiomysql://prismeval:prismeval@localhost:3306/prismeval_test?charset=utf8mb4"`
- `.env.example` 同步更新注释与上述两个默认值（若本地 `.env` 存在，执行者需同步更新或提示重建）。

---

### 3.2 L1 数据库类型、引擎与异常工具

#### `src/prismeval/db/types.py`（新增）
统一封装 MySQL 8.4 的时间、文本与服务端时间表达式，禁止在业务层散落裸 SQL 字符串：

1. **`UTCDateTime(TypeDecorator[datetime])`**：
   - `impl = mysql.DATETIME(fsp=6)`
   - `cache_ok = True`
   - `process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None`：
     - `value is None` → 返回 `None`。
     - 若 `value.tzinfo is not None`，转换为 UTC：`value.astimezone(timezone.utc).replace(tzinfo=None)`。
     - 若 `value.tzinfo is None`，直接返回 `value`（视为 UTC）。
   - `process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None`：
     - `value is None` → 返回 `None`。
     - 若 `value.tzinfo is None`，返回 `value.replace(tzinfo=timezone.utc)`；否则返回 `value.astimezone(timezone.utc)`。
2. **`LongText`**：
   - `Text().with_variant(mysql.MEDIUMTEXT(), "mysql")`（避免 MySQL `TEXT` 64 KB 上限截断长 prompt 或长错误堆栈）。
3. **服务端微秒时间表达式**（注意：MySQL 要求 `NOW(6)`/`SYSDATE(6)` 的小数位 `6` 必须是 SQL 字面量，不能用 `func.now(6)` 或 `func.sysdate(6)`，因为 SQLAlchemy 会将 `func.sysdate(6)` 吞参编译成秒级 `SYSDATE()`、将 `func.now(6)` 编译成非法 `now(%s)`）：
   - `db_now() -> ColumnElement[datetime]`：
     `type_coerce(literal_column("NOW(6)"), UTCDateTime())`（语句开始时间，等价 PG `statement_timestamp()`）
   - `db_clock_now() -> ColumnElement[datetime]`：
     `type_coerce(literal_column("SYSDATE(6)"), UTCDateTime())`（函数实时求值时间，等价 PG `clock_timestamp()`，用于行锁等待后的过期复验）
   - `db_now_plus_seconds(seconds: float) -> ColumnElement[datetime]`：
     `microseconds = int(round(seconds * 1_000_000))`
     `type_coerce(func.timestampadd(literal_column("MICROSECOND"), microseconds, literal_column("NOW(6)")), UTCDateTime())`

#### `src/prismeval/db/engine.py`
- `create_engine(database_url: str) -> AsyncEngine`：
  - 使用 `create_async_engine` 并显式配置：
    - `pool_pre_ping=True`
    - `isolation_level="READ COMMITTED"`（**强制不变量**：关闭 InnoDB `REPEATABLE READ` 下的 Gap Lock / Next-Key Lock）
    - `json_serializer=lambda value: json.dumps(value, ensure_ascii=False, allow_nan=False)`
    - 对 `mysql` 方言 URL 传入 `connect_args={"init_command": "SET time_zone = '+00:00'"}`（确保即使外部 MySQL 实例未配 `--default-time-zone`，每条连接也强制 UTC）。
- 新增辅助函数 `mysql_error_code(exc: BaseException) -> int | None`：
  - 从 `getattr(exc, "orig", None)` 读取 `.args[0]`，若为 `int` 则返回（用于区分 MySQL errno：`1062` 唯一约束冲突、`1452` 外键引用不存在、`1451` 外键 RESTRICT 删除冲突；注意 MySQL 下这三者共享 SQLSTATE `23000`，禁止仅判 SQLSTATE）。
- `commit_on_success(session: AsyncSession)`：
  - 捕获 `DataError` 或 MySQL errno 属于 `{1264, 1366, 1406, 3140, 3141}` 的 `OperationalError` / `ProgrammingError`（以及 `ValueError` 来自 `json_serializer(allow_nan=False)`），回滚后统一抛出 `ValidationError("One or more values cannot be stored in MySQL")`。

---

### 3.3 六张核心表模型与 Alembic 迁移

#### `src/prismeval/db/models.py`
完全移除 `from sqlalchemy.dialects.postgresql import ...`，按以下规则更新列类型与约束：

| 原 PG 定义 | 新 MySQL 8.4 定义 | 说明 |
| :--- | :--- | :--- |
| `PG_UUID(as_uuid=True)` | `Uuid(as_uuid=True, native_uuid=False)` | 落库为 `CHAR(32)`，Python 侧保持 `uuid.UUID` |
| `DateTime(timezone=True)` + `server_default=func.now()` | `UTCDateTime()` + `server_default=text("CURRENT_TIMESTAMP(6)")` | 微秒精度 `DATETIME(6)` + 全链路 UTC aware |
| `JSONB` + `server_default=text("'{}'")` | `JSON` + `default=dict, server_default=text("(JSON_OBJECT())")` | MySQL 8.0.13+ JSON 表达式默认值必须带括号 |
| `JSONB` + `server_default=text("'[]'")` | `JSON` + `default=list, server_default=text("(JSON_ARRAY())")` | `Case.tags` 同上 |
| `Float` (`GradeResult.score`) | **`Double`** | **必须 64-bit `DOUBLE`**，禁止使用 32-bit `FLOAT` 导致 `0.8` 精度漂移 |
| `Text` | `LongText`（`MEDIUMTEXT`） | 防止 MySQL 64 KB `TEXT` 截断 |
| `_enum_type(enum, "status")` | 每张表传入全局唯一短名：`eval_run_status`、`runner_type`、`trial_status`、`span_type`、`span_status`、`grade_dimension` | MySQL CHECK 约束名是 schema 级唯一，避免多表同名冲突（Error 3822） |
| `Index("ix_trials_claim", ..., postgresql_where=...)` | `Index("ix_trials_claim", "status", "created_at")` | MySQL 不支持部分索引，改为普通联合索引 |
| `Index("ix_trials_lease_reaper", ..., postgresql_where=...)` | `Index("ix_trials_lease_reaper", "status", "lease_expires_at")` | 同上 |

#### `alembic/versions/0001_initial_schema.py`
- 保留 `revision = "0001"`、`down_revision = None`，完整重写为 MySQL 8.4 兼容 DDL：
  - 所有主键/外键 UUID 列使用 `sa.Uuid(as_uuid=True, native_uuid=False)`；
  - 所有时间戳列使用 `mysql.DATETIME(fsp=6)`（带 `server_default=sa.text("CURRENT_TIMESTAMP(6)")` 的创建/更新时间列）；
  - 所有 JSON 列使用 `sa.JSON()` + `server_default=sa.text("(JSON_OBJECT())")` / `sa.text("(JSON_ARRAY())")`；
  - `grade_results.score` 使用 `sa.Double()`；
  - 长文本列使用 `mysql.MEDIUMTEXT()`；
  - 所有 `sa.Enum(..., native_enum=False, create_constraint=True, length=32)` 的 `name` 参数显式使用全局唯一约束名（如 `op.f("ck_eval_runs_eval_run_status")`、`op.f("ck_trials_trial_status")`、`op.f("ck_trace_spans_span_status")` 等）；
  - `ix_trials_claim` 与 `ix_trials_lease_reaper` 去掉 `postgresql_where`；
  - `downgrade()` 按外键逆序安全删除全部索引与表，确保 `alembic upgrade head && alembic downgrade base && alembic upgrade head` 幂等通过。

---

### 3.4 Repository 与调度/轨迹/评分写入适配

#### `src/prismeval/db/repositories/dataset.py`
- `create_dataset`：用 `mysql_error_code(exc) == 1062` 映射 `ConflictError`。
- `create_cases_batch`：用 `mysql_error_code(exc) == 1062` 映射 `ConflictError`，`1452` 映射 `NotFoundError`。

#### `src/prismeval/db/repositories/eval_run.py`
- 移除 `ARRAY` 和 `PG_UUID` 导入；`_MAX_POSTGRES_INTEGER` 改名为 `_MAX_INT32 = 2**31 - 1`。
- `_select_case_ids(dataset_id, case_ids)`：
  - 当 `requested is not None` 时，不再使用 `ARRAY` + `any_()`，改为按每批 1000（`batched(requested, 1000)`）分批执行 `select(Case.id, Case.created_at).where(Case.dataset_id == dataset_id, Case.id.in_(chunk))`，汇总全部匹配行后按 `(created_at, id)` 排序并取 `id` 列表。
  - 保留原有校验语义：匹配数量不等于 `len(requested)` 或为空时抛出 `ValidationError`（支持 33,000+ UUID 选择不超参数上限）。

#### `src/prismeval/scheduler/store.py`（核心并发与锁契约）
**重要背景**：SQLAlchemy MySQL 方言会忽略 `with_for_update(of=Trial)` 中的 `of=` 参数，若带 `JOIN` 执行 `FOR UPDATE SKIP LOCKED` 会把 `eval_runs` 与 `cases` 父行一起加锁，导致同一 Run 下多 Worker 无法并发抢占。因此**禁止在任何 `with_for_update` 查询中 `JOIN` 其他表**。

1. **`claim_next_trial`**：
   - 步骤 1（无锁快照读）：查询符合条件的活跃 Run ID 列表：
     `select(EvalRun.id).where(EvalRun.status.in_((EvalRunStatus.PENDING, EvalRunStatus.RUNNING)), ...)`（附加 `runner_types` 与 `self._run_id` 过滤）。若为空直接返回 `None`。
   - 步骤 2（单表 `trials` 行锁抢占）：
     `select(Trial).where(Trial.status == TrialStatus.PENDING, Trial.attempt < Trial.max_attempts, Trial.run_id.in_(eligible_run_ids)).order_by(Trial.created_at, Trial.id).limit(1).with_for_update(skip_locked=True)`。
     若为 `None` 返回 `None`。调用 `validate_trial_transition`。
   - 步骤 3（无锁读取父记录）：`run = await session.get(EvalRun, trial.run_id)`、`case = await session.get(Case, trial.case_id)`。若 `run is None or case is None or run.status == EvalRunStatus.CANCELLED`，直接返回 `None`。
   - 步骤 4（条件推进 `EvalRun` 状态，避免锁争用）：
     - 初始化 `run_started_transition = False`。
     - **仅当 `run.status == EvalRunStatus.PENDING` 时**执行：
       `result = await session.execute(update(EvalRun).where(EvalRun.id == run.id, EvalRun.status == EvalRunStatus.PENDING).values(status=EvalRunStatus.RUNNING, started_at=func.coalesce(EvalRun.started_at, db_now()), updated_at=db_now()))`
     - 若 `result.rowcount > 0`：`run_started_transition = True`。
     - 若 `result.rowcount == 0`：重查 `current_status = await session.scalar(select(EvalRun.status).where(EvalRun.id == run.id))`；若 `current_status == EvalRunStatus.CANCELLED`，不修改 `Trial`，直接返回 `None`。
     - **关键**：当 `run.status` 已为 `RUNNING` 时，完全不执行 `UPDATE eval_runs`，保证即使外部事务正持有 `EvalRun` 的 `FOR UPDATE` 锁，并发 `claim_next_trial` 也 100% 非阻塞。
   - 步骤 5（推进 `Trial` 并回读）：
     - 执行 `update(Trial).where(Trial.id == trial.id).values(status=TrialStatus.RUNNING, attempt=Trial.attempt + 1, lease_owner=worker_id, lease_expires_at=db_now_plus_seconds(lease_seconds), last_heartbeat_at=db_now(), started_at=db_now(), updated_at=db_now(), finished_at=None, error_type=None, error_message=None, **asdict(TrialMetrics()))`（无 `.returning()`）。
     - 在同一事务内回读 `expires, new_attempt = (await session.execute(select(Trial.lease_expires_at, Trial.attempt).where(Trial.id == trial.id))).one()`，构造并返回 `ClaimedTrial`（注意 `attempt=new_attempt`）。

2. **`heartbeat`**：
   - `_fence(...)` 保持双时钟检查：`Trial.lease_expires_at > db_now()` 且 `Trial.lease_expires_at > db_clock_now()`。
   - 先 `select(Trial.id).where(*fence).with_for_update()`；未命中抛 `LeaseLostError`。
   - 执行 `update(Trial).where(*fence).values(lease_expires_at=db_now_plus_seconds(lease_seconds), last_heartbeat_at=db_clock_now(), updated_at=db_clock_now())`（无 `.returning()`），检查 `result.rowcount == 1`（否则抛 `LeaseLostError`）。
   - 同事务内回读 `expires, run_id = (await session.execute(select(Trial.lease_expires_at, Trial.run_id).where(Trial.id == trial_id))).one()`，再查 `EvalRun.status` 返回 `HeartbeatResult`。

3. **`transition_trial`**：
   - 保持锁序不变量：先锁 `Trial`（`select(Trial.run_id, Trial.max_attempts).where(*fence).with_for_update()`），再于 `to_status != TrialStatus.GRADING` 时锁 `EvalRun`。
   - `GRADING` 续租字段使用 `db_now_plus_seconds(lease_seconds)` 与 `db_clock_now()`。
   - 执行 `update(Trial).where(*fence).values(**values)`（无 `.returning()`），检查 `result.rowcount == 1`（否则抛 `LeaseLostError`）。
   - 同事务内执行 `trial = await session.scalar(select(Trial).where(Trial.id == trial_id).execution_options(populate_existing=True))`，继续执行 `_counts`、`_reconcile_run_status` 并 `session.expunge(trial)` 返回。

4. **`reclaim_expired_leases`**：
   - 第一段（过期活跃 Trial）：`Trial.lease_expires_at < db_now()`，单表 `with_for_update(skip_locked=True)`。
   - 第二段（已取消 Run 的遗留 `PENDING` Trial）：先无锁查询 `cancelled_run_ids = list(await session.scalars(select(EvalRun.id).where(EvalRun.status == EvalRunStatus.CANCELLED, ...)))`，若非空再单表查询 `select(Trial).where(Trial.status == TrialStatus.PENDING, Trial.run_id.in_(cancelled_run_ids)).order_by(Trial.created_at, Trial.id).limit(limit - len(trials)).with_for_update(skip_locked=True)`。
   - 其余状态流转、按 `sorted(run_ids)` 锁 `EvalRun` 与终态收敛逻辑不变。

5. **`cancel_run`**：
   - 移除可写 CTE 与 `.returning()`。
   - 在已锁 `EvalRun` 并更新为 `CANCELLED` 的同一事务内：
     1. `pending_ids = list(await session.scalars(select(Trial.id).where(Trial.run_id == run_id, Trial.status == TrialStatus.PENDING).with_for_update(skip_locked=True)))`
     2. 遍历 `batched(pending_ids, 1000)` 执行 `update(Trial).where(Trial.id.in_(batch)).values(**_transition_values(TrialStatus.CANCELLED, "RunCancelled", None))`，累加 `result.rowcount` 得到 `cancelled_count`。

6. **`_transition_values` 与 `_set_run_status`**：
   - 将全部 `func.now()` 替换为 `db_now()`。

#### `src/prismeval/tracer/writer.py`
- `_validate_lease` 中将 `func.now()`、`func.clock_timestamp()` 替换为 `db_now()`、`db_clock_now()`。

#### `src/prismeval/grader/writer.py`
- `_validate_lease` 中将 `func.now()`、`func.clock_timestamp()` 替换为 `db_now()`、`db_clock_now()`。
- `write_grades`：移除 `insert(GradeResult).returning(GradeResult)`：
  - 为每条待写入项预先生成 `row_id = uuid4()`，构造 `rows = [{"id": row_id, "trial_id": trial_id, **item.model_dump(mode="json")} ...]`。
  - 执行 `await session.execute(insert(GradeResult), rows)`。
  - 在同一 Trial 行锁事务内执行 `fetched = await session.scalars(select(GradeResult).where(GradeResult.trial_id == trial_id))`，按原 `row_id` 顺序映射并转为 `list[GradeRecord]` 返回。

#### `src/prismeval/grader/pipeline.py`
- `_load_context` 中将 `func.clock_timestamp()` 替换为 `db_clock_now()`（经 `UTCDateTime` 自动返回 UTC aware `datetime`，确保 `trial.lease_expires_at <= row[3]` 比较类型一致）。

---

### 3.5 API 契约与前端同步

#### `GET /health` 响应契约
- `src/prismeval/api/schemas/common.py`：
  ```python
  class HealthResponse(BaseModel):
      status: Literal["ok", "degraded"]
      database: DependencyStatus
      redis: DependencyStatus
  ```
- `src/prismeval/api/deps.py`：`_postgres_status` 重命名为 `_database_status`，`get_health` 返回 `HealthResponse(status=..., database=database, redis=redis)`。
- `web/src/types/api.ts`：`HealthResponse.postgres` 改为 `database: "ok" | "error"`。
- `web/src/components/Layout.tsx`：`details` 文本改为 `` `MySQL: ${health.database} · Redis: ${health.redis}` ``。

#### Pydantic 输入校验（`src/prismeval/api/schemas/dataset.py`）
- 新增校验器（覆盖 `DatasetCreate`、`CaseCreate` 中的全部 `str` 字段以及递归检查 `dict[str, JsonValue]` / `list[str]`）：
  - 任何字符串包含 `\x00`（NUL 字符）直接抛出 `ValueError` → FastAPI 返回 `422`；
  - 任何 `float` 为 `NaN` 或 `Infinity`（如 JSON 输入 `1e999`）直接抛出 `ValueError` → FastAPI 返回 `422`。

---

## 4. 关键边界条件与不变量

1. **InnoDB 隔离级别与 Gap Lock 防护**：Engine 级强制 `isolation_level="READ COMMITTED"`，且服务端配置 `--transaction-isolation=READ-COMMITTED`，避免 `REPEATABLE READ` 下范围扫描加 Gap Lock 造成死锁（Error 1213）或相邻行误阻塞。
2. **绝不锁父表**：`claim_next_trial` 与 `reclaim_expired_leases` 中带 `with_for_update(skip_locked=True)` 的查询只能操作单表 `trials`，禁止 `JOIN eval_runs` / `cases`。
3. **微秒精度与 UTC 一致性**：全部时间列为 `DATETIME(6)`，所有 SQL 时间函数为 `NOW(6)` / `SYSDATE(6)` / `TIMESTAMPADD(MICROSECOND, ...)`，所有读出值均为 `tzinfo == timezone.utc` 的 aware `datetime`，支持 `0.01s~0.05s` 短租约精确判定。
4. **双精度分数无漂移**：`grade_results.score` 为 `DOUBLE`（64-bit），`0.8` 写入读出严格等于 `0.8`。
5. **大小写敏感**：MySQL 库与表默认字符序 `utf8mb4_0900_as_cs`，确保 `external_id`、`dataset.name`、`lease_owner`、`span_id` 大小写严格区分。
6. **集成测试清理安全**：`tests/integration/conftest.py` 使用单事务按外键逆序执行 `DELETE FROM`（`grade_results` → `trace_spans` → `trials` → `eval_runs` → `cases` → `datasets`），不使用 PG 专属 `TRUNCATE ... RESTART IDENTITY CASCADE`；防误删保护名单包含 `{dev_database, "prismeval", "mysql", "information_schema", "performance_schema", "sys"}`。
7. **锁等待精准观测**：`tests/integration/test_scheduler_skip_locked_and_fencing.py` 中的 `test_heartbeat_rechecks_expiry_after_waiting_for_trial_lock` 使用 `SELECT CONNECTION_ID()` + `performance_schema.data_lock_waits` JOIN `performance_schema.threads` 观测心跳连接确实正在等待主事务持有的 Trial 行锁，随后等待 `db_clock_now() > claim.lease_expires_at` 再释放锁验证 `LeaseLostError`。
8. **CI 同步**：`.github/workflows/ci.yml` 中 `backend-integration` 与 `eval-gate-demo` 两个 Job 均切换为 `mysql:8.4` 服务，初始化测试库时使用 `MYSQL_PWD=prismeval_root mysql -h 127.0.0.1 -P 3306 -u root < scripts/init-test-db.sql`。

---

## 5. 验收标准（必须可自动验证）

### 5.1 必跑自动化命令

交付前必须按顺序运行并全部通过：

```bash
# 1. 同步依赖
uv sync

# 2. 启动全新 MySQL 8.4 + Redis（如曾有旧 PG 容器，先 down）
docker compose down -v
docker compose up -d

# 3. 验证 Alembic 正向 + 逆向 + 再次正向迁移全通
uv run alembic upgrade head
uv run alembic downgrade base
uv run alembic upgrade head

# 4. 代码静态检查与格式化
uv run ruff check .
uv run ruff format --check .

# 5. 全量单元测试（含架构边界校验）
uv run pytest tests/unit -v

# 6. 全量 MySQL + Redis 集成测试（非 Docker 沙箱部分）
uv run pytest tests/integration -m "integration and not docker" -v

# 7. 前端类型检查、单测与生产构建
cd web && npm run typecheck && npm run test && npm run build
```

### 5.2 必须新增 / 验证的 MySQL 专项用例
在 `tests/integration/test_schema_constraints.py` 中补充（或扩展）断言验证：
1. `SELECT @@SESSION.transaction_isolation` 为 `READ-COMMITTED`，`SELECT @@SESSION.time_zone` 为 `+00:00`。
2. `information_schema.tables` 包含全部 7 张表（含 `alembic_version`）；`information_schema.statistics` 中 `trials` 表存在 `ix_trials_claim (status, created_at)` 与 `ix_trials_lease_reaper (status, lease_expires_at)`。
3. 同一 `Dataset` 下插入 `external_id="CaseA"` 与 `external_id="casea"` 均成功（验证 `utf8mb4_0900_as_cs` 大小写敏感）。
4. `GradeResult.score = 0.8` 写入后精确读出 `0.8`（验证 64-bit `DOUBLE` 无精度漂移），`TraceSpan.started_at` 与 `Trial.created_at` 均为 UTC aware `datetime` 且保留微秒精度。
5. 全仓源码 `src/prismeval/` 与 `alembic/` 中无任何 `asyncpg`、`sqlalchemy.dialects.postgresql`、`JSONB`、`clock_timestamp`、`statement_timestamp` 残留。

### 5.3 附加端到端 CLI 验证
```bash
# 端到端跑通 import-dataset -> run --inline-worker -> diff -> gate（与 CI eval-gate-demo 一致）
uv run prismeval import-dataset benchmarks/agent-redteam-efficiency/manifest.json --if-exists skip
```
（如本地 Docker 可用，建议再补跑 `uv run pytest tests/integration -m docker -v` 确认 Harbor 链路无回归。）
