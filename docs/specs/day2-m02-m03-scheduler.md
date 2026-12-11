# Task Spec: Day 2 - [M02–M03] 异步调度、Trial FSM、租约回收、Redis Lua 限流与 SSE 进度流

> 执行前请先阅读仓库根目录 [AGENTS.md](../../AGENTS.md) 与 [ARCHITECTURE.md](../../ARCHITECTURE.md)。

---

## 1. 目标与边界

### 本次做什么
- [ ] **Trial FSM 与 EvalRun 收敛状态机（`scheduler/fsm.py`）**：定义 `Trial` 全量合法状态流转规则（终态不可逆、重试上限校验）以及 `EvalRun` 状态自动聚合函数（全部 Trial 终态时未取消即收敛为 `COMPLETED`）。
- [ ] **PG 原子队列与 Fencing 租约存储层（`scheduler/store.py`）**：基于 PostgreSQL `FOR UPDATE OF trials SKIP LOCKED` 实现多 Worker 无锁竞争抢占；所有心跳续租与状态推进均强制校验 `lease_owner` + `attempt` + `status` + `lease_expires_at > now()`（PG 服务端时间），防僵尸写并抛出 `LeaseLostError`；实现 Run 取消与并发安全的 Run 终态收敛。
- [ ] **租约超时回收器（`scheduler/reaper.py`）**：后台巡检过期 `RUNNING`/`GRADING` Trial（利用 `ix_trials_lease_reaper` 部分索引与 `SKIP LOCKED`），未达 `max_attempts` 时重置回 `PENDING`，耗尽则标 `FAILED`（若父 Run 已 `CANCELLED` 则标 `CANCELLED`），并触发幂等清理回调与事件发布。
- [ ] **Redis Lua 原子双维度令牌桶限流（`scheduler/lua/token_bucket.lua` + `scheduler/rate_limiter.py`）**：独立 Lua 脚本实现 RPM + TPM 原子检查与扣减（任一维度不足均不扣减、基于 Redis 服务端 `TIME` 计算 `retry_after_ms`），提供 `try_acquire` 与异步等待 `acquire`。
- [ ] **Redis Pub/Sub 事件总线（`scheduler/events.py`）**：封装 Run/Trial 状态变更广播频道与 Worker 控制面取消频道，驱动实时进度推送与快速取消中止。
- [ ] **`asyncio` Worker Pool（`scheduler/worker.py`）**：实现 `worker_concurrency` 并发执行循环、`sandbox_concurrency` 沙箱信号量、心跳续租协程、单 Trial 超时控制（超时直接进 `TIMEOUT` 不重试）、`RUNNING -> GRADING -> SUCCEEDED` 完整编排及 `SIGINT/SIGTERM` 优雅退出。
- [ ] **跨层最小协议与 MockRunner（严守分层隔离）**：
  - `runner/base.py`：`AgentRunner` / `RunnerLookup` Protocol 与纯数据 DTO（严禁 import `db`）。
  - `runner/mock_runner.py` + `runner/registry.py`：支持可配置延迟、可重试异常、致命异常、挂起超时、模拟 Token 消耗与写入 `ArtifactStore`。
  - `grader/base.py`：`GraderPipeline` Protocol 与 Day 2 透传 `NoopGraderPipeline`。
- [ ] **极薄 CLI 与 API 扩展**：
  - `cli.py`（注册 `prismeval` 入口）：提供 `prismeval worker` 命令启动独立 Worker 进程。
  - `api/` 新增：`POST /api/v1/runs/{run_id}/cancel` 与 `GET /api/v1/runs/{run_id}/events`（SSE 首包快照 + Redis Pub/Sub 增量推流 + 保活心跳 + 终态自动关闭）。
- [ ] **完整单元与真实集成测试**：覆盖 FSM、MockRunner、并发 `SKIP LOCKED` 互斥、Reaper 回收 + Fencing 防僵尸写、Redis Lua RPM/TPM 原子限流、Cancel API、SSE 推流，以及 **30 Trial 并发跑批 + 真实子进程 `kill -9` 重启零重复断点续跑** 端到端集成测试。

### 明确不做什么（严禁越界）
- **不改数据库表结构**：Day 1 的 6 张表与索引已满足 Day 2 需求，本次**不新增 Alembic 迁移**。
- **不实现 Harbor / Docker / 真实 LLM Runner**：不引入 `harbor` 依赖，不写 `harbor_runner.py`、`treejcode_agent.py`、`protocol_runner.py`（留给 Day 3）。
- **不实现 Tracer / OTel Span 写入**：不写 `tracer/` 实现与 `trace_spans` 入库（留给 Day 4）。
- **不实现真实多维 Grader**：不写 `outcome/trajectory/safety/llm_judge` 与 `grade_results` 入库（留给 Day 5）。
- **不实现 `analytics/`、前端 `web/` 与非 Worker 的 CLI 命令**（`run`/`diff`/`gate` 留给 Day 6）。
- **不引入重中间件**（禁止 `Celery`/`Temporal`/`Taskiq` 等），也不新增额外第三方 Python 依赖（`cli.py` 直接使用标准库 `argparse`）。

---

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：

### 工程配置与共享基础（修改）
- `pyproject.toml`（新增 `[project.scripts]`：`prismeval = "prismeval.cli:main"`）
- `src/prismeval/config.py`（将租约/心跳/巡检间隔兼容为 `float`，新增 `worker_poll_interval_seconds`、`sse_keepalive_seconds`、`redis_key_prefix`）
- `src/prismeval/errors.py`（新增 `RetryableExecutionError`、`FatalExecutionError`、`RunnerNotFoundError`）

### L2 调度与状态机核心（新增）
- `src/prismeval/scheduler/__init__.py`
- `src/prismeval/scheduler/fsm.py`
- `src/prismeval/scheduler/store.py`
- `src/prismeval/scheduler/reaper.py`
- `src/prismeval/scheduler/rate_limiter.py`
- `src/prismeval/scheduler/lua/token_bucket.lua`
- `src/prismeval/scheduler/events.py`
- `src/prismeval/scheduler/worker.py`

### L3 / L5 最小协议桩与 MockRunner（新增）
- `src/prismeval/runner/__init__.py`
- `src/prismeval/runner/base.py`
- `src/prismeval/runner/registry.py`
- `src/prismeval/runner/mock_runner.py`
- `src/prismeval/grader/__init__.py`
- `src/prismeval/grader/base.py`

### L6 极薄入口（新增 / 修改）
- `src/prismeval/cli.py`（新增）
- `src/prismeval/api/app.py`（lifespan 挂接 `settings` 与 `RunEventBus`，注册 `InvalidStateTransitionError` 等映射）
- `src/prismeval/api/deps.py`（新增 `SchedulerStore`、`RunEventBus`、`Settings` 依赖注入）
- `src/prismeval/api/schemas/eval_run.py`（新增 `EvalRunCancelResponse`、`RunProgressResponse`）
- `src/prismeval/api/routers/runs.py`（新增 `POST /api/v1/runs/{run_id}/cancel` 与 `GET /api/v1/runs/{run_id}/events`）

### 测试文件（新增 / 修改）
- `tests/unit/test_config_and_enums.py`（同步更新 `Settings` 新增默认字段断言）
- `tests/unit/test_fsm.py`（新增）
- `tests/unit/test_mock_runner.py`（新增）
- `tests/integration/conftest.py`（增加测试专用 `redis_key_prefix` 隔离与清理夹具）
- `tests/integration/test_scheduler_skip_locked_and_fencing.py`（新增）
- `tests/integration/test_rate_limiter_lua.py`（新增）
- `tests/integration/test_worker_kill9_and_sse.py`（新增）

---

## 3. 数据模型 / 接口契约

### 3.1 配置与异常更新

#### `src/prismeval/config.py`
在保持 Day 1 默认值数值兼容的前提下更新/新增以下字段：
- `lease_seconds: float = 60.0`
- `heartbeat_interval_seconds: float = 15.0`
- `reaper_interval_seconds: float = 10.0`
- `worker_poll_interval_seconds: float = 0.5`
- `sse_keepalive_seconds: float = 15.0`
- `redis_key_prefix: str = "prismeval"`

#### `src/prismeval/errors.py`
新增（均继承自 `PrismEvalError`）：
- `RetryableExecutionError(PrismEvalError)`：可重试的执行期瞬时错误（如网络抖动、上游 5xx/429）。
- `FatalExecutionError(PrismEvalError)`：不可重试的执行期致命错误（配置错误、不可恢复失败）。
- `RunnerNotFoundError(FatalExecutionError)`：未注册的 `runner_type`。

---

### 3.2 Trial FSM 与 EvalRun 收敛规则（`src/prismeval/scheduler/fsm.py`）

#### Trial 状态转移矩阵
- `TERMINAL_TRIAL_STATUSES = frozenset({TrialStatus.SUCCEEDED, TrialStatus.FAILED, TrialStatus.TIMEOUT, TrialStatus.CANCELLED})`
- `ACTIVE_TRIAL_STATUSES = frozenset({TrialStatus.RUNNING, TrialStatus.GRADING})`
- `TERMINAL_RUN_STATUSES = frozenset({EvalRunStatus.COMPLETED, EvalRunStatus.FAILED, EvalRunStatus.CANCELLED})`

| 当前状态 | 允许目标状态 | 说明 |
| :--- | :--- | :--- |
| `PENDING` | `RUNNING`, `CANCELLED` | Worker 抢占进入 `RUNNING`；Run 取消时直接转 `CANCELLED` |
| `RUNNING` | `GRADING`, `PENDING`, `FAILED`, `TIMEOUT`, `CANCELLED` | 执行完成进 `GRADING`；租约超时/可重试错误且 `attempt < max_attempts` 回 `PENDING`；超 `timeout_seconds` 直接进 `TIMEOUT`（不重试）；致命错误或重试耗尽进 `FAILED`；取消进 `CANCELLED` |
| `GRADING` | `SUCCEEDED`, `PENDING`, `FAILED`, `CANCELLED` | 评分完成进 `SUCCEEDED`；租约超时/可重试错误且 `attempt < max_attempts` 回 `PENDING`；致命错误或重试耗尽进 `FAILED`；取消进 `CANCELLED` |
| `SUCCEEDED` / `FAILED` / `TIMEOUT` / `CANCELLED` | **空集（禁止任何向外流转）** | 终态不可逆，严格保证 `SUCCEEDED` 绝不重跑 |

#### 必须提供的函数签名
```python
def can_transition_trial(from_status: TrialStatus, to_status: TrialStatus) -> bool: ...


def validate_trial_transition(
    from_status: TrialStatus,
    to_status: TrialStatus,
    *,
    attempt: int | None = None,
    max_attempts: int | None = None,
) -> None:
    """不合法时抛出 InvalidStateTransitionError。
    额外校验：
    - PENDING -> RUNNING 时，若 attempt is not None 且 max_attempts is not None 且 attempt >= max_attempts，抛 InvalidStateTransitionError。
    - RUNNING/GRADING -> PENDING 时，若 attempt is not None 且 max_attempts is not None 且 attempt >= max_attempts，抛 InvalidStateTransitionError。
    """


def is_trial_terminal(status: TrialStatus) -> bool: ...
def is_run_terminal(status: EvalRunStatus) -> bool: ...


def resolve_retry_or_fail(
    current_status: TrialStatus,
    *,
    attempt: int,
    max_attempts: int,
) -> TrialStatus:
    """仅接受 ACTIVE_TRIAL_STATUSES；attempt < max_attempts 返回 PENDING，否则返回 FAILED。"""


def compute_run_status(
    current_status: EvalRunStatus,
    counts: Mapping[TrialStatus, int],
) -> EvalRunStatus:
    """EvalRun 聚合规则（方案 A）：
    1. 若 current_status 已是终态（COMPLETED / FAILED / CANCELLED），原样返回；
    2. 若 PENDING + RUNNING + GRADING == 0（全部 Trial 已达终态），返回 COMPLETED；
    3. 若存在任意非 PENDING 的 Trial（已开始执行或已有部分完成/失败），返回 RUNNING；
    4. 否则返回 PENDING。
    """
```

---

### 3.3 PG 原子队列与 Fencing 存储层（`src/prismeval/scheduler/store.py`）

#### 核心数据对象（dataclass / BaseModel）
- `ClaimedTrial`：`trial_id`, `run_id`, `case_id`, `case_external_id`, `case_title`, `case_prompt`, `case_input_payload`, `case_grader_config`, `sample_index`, `attempt`, `max_attempts`, `lease_owner`, `lease_expires_at`, `artifact_prefix`, `runner_type`, `agent_name`, `agent_version`, `agent_config`, `timeout_seconds`, `run_started_transition: bool`（标识本次抢占是否使 `EvalRun` 从 `PENDING` 变为 `RUNNING`）。
- `HeartbeatResult`：`lease_expires_at: datetime`, `run_cancelled: bool`。
- `TrialMetrics`：`exit_code: int | None = None`, `duration_ms: int | None = None`, `input_tokens: int = 0`, `output_tokens: int = 0`, `cache_read_tokens: int = 0`, `cost_usd: Decimal = Decimal("0")`, `turn_count: int = 0`。
- `RunProgress`：`run_id: UUID`, `status: EvalRunStatus`, `total_trials: int`, `counts: dict[TrialStatus, int]`（补全全部 7 个枚举键，缺省为 0）, `started_at: datetime | None`, `completed_at: datetime | None`, `updated_at: datetime`。
- `TransitionResult`：`trial: Trial`, `progress: RunProgress`, `run_status_changed: bool`。
- `ReclaimedTrial`：`trial_id: UUID`, `run_id: UUID`, `case_id: UUID`, `sample_index: int`, `previous_status: TrialStatus`, `new_status: TrialStatus`, `attempt: int`, `max_attempts: int`, `previous_lease_owner: str | None`, `artifact_prefix: str`, `error_type: str | None`, `progress: RunProgress`, `run_status_changed: bool`。

#### `SchedulerStore` 接口契约
```python
class SchedulerStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None: ...

    async def claim_next_trial(
        self,
        worker_id: str,
        lease_seconds: float,
        *,
        runner_types: Sequence[RunnerType] | None = None,
    ) -> ClaimedTrial | None: ...

    async def heartbeat(
        self,
        trial_id: UUID,
        *,
        worker_id: str,
        attempt: int,
        expected_status: TrialStatus,
        lease_seconds: float,
    ) -> HeartbeatResult: ...

    async def transition_trial(
        self,
        trial_id: UUID,
        *,
        worker_id: str,
        attempt: int,
        from_status: TrialStatus,
        to_status: TrialStatus,
        lease_seconds: float | None = None,
        metrics: TrialMetrics | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> TransitionResult: ...

    async def reclaim_expired_leases(self, limit: int = 50) -> list[ReclaimedTrial]: ...

    async def cancel_run(self, run_id: UUID) -> tuple[EvalRun, int, RunProgress]: ...

    async def get_run_progress(self, run_id: UUID) -> RunProgress: ...
```

#### 必须满足的 SQL 与事务语义
1. **`claim_next_trial`**：
   - 使用 `SELECT ... FROM trials JOIN eval_runs ... WHERE trials.status = 'pending' AND trials.attempt < trials.max_attempts AND eval_runs.status IN ('pending', 'running') ORDER BY trials.created_at ASC, trials.id ASC LIMIT 1 FOR UPDATE OF trials SKIP LOCKED`（**严禁省略 `OF trials`**，否则同 Run 多 Worker 会争抢 `eval_runs` 行锁）。
   - 经 `validate_trial_transition(PENDING, RUNNING, attempt=..., max_attempts=...)` 校验后，在同事务更新 `Trial`：`status = 'running'`、`attempt = attempt + 1`、`lease_owner = worker_id`、`lease_expires_at = func.now() + timedelta(seconds=lease_seconds)`、`last_heartbeat_at = func.now()`、`started_at = func.now()`、`finished_at = None`、`error_type = None`、`error_message = None`、`updated_at = func.now()`。
   - 条件推进父 `EvalRun`：`UPDATE eval_runs SET status = 'running', started_at = COALESCE(started_at, now()), updated_at = now() WHERE id = :run_id AND status = 'pending'`；通过受影响行数判断 `run_started_transition`。
   - 同事务读取 `Case` 信息组装并返回 `ClaimedTrial`。
2. **`heartbeat`（Fencing）**：
   - 仅允许 `expected_status in ACTIVE_TRIAL_STATUSES`。
   - 执行原子更新：`UPDATE trials SET lease_expires_at = func.now() + timedelta(seconds=lease_seconds), last_heartbeat_at = func.now(), updated_at = func.now() WHERE id = :trial_id AND status = :expected_status AND lease_owner = :worker_id AND attempt = :attempt AND lease_expires_at > func.now() RETURNING lease_expires_at, run_id`。
   - 若返回空（影响行数为 0），立即抛 `LeaseLostError`。
   - 同事务查询父 `EvalRun.status`，返回 `HeartbeatResult(lease_expires_at=..., run_cancelled=(run_status == EvalRunStatus.CANCELLED))`。
3. **`transition_trial`（Fencing + FSM + Run 收敛）**：
   - 先调用 `validate_trial_transition(from_status, to_status, attempt=attempt, max_attempts=...)`（若 `to_status == PENDING`，可查出或通过参数约束确保不会超 `max_attempts`；更安全做法是在 SQL `WHERE` 中同时保护 `to_status != 'pending' OR attempt < max_attempts`）。
   - 必须使用带完整 Fencing 条件的原子 `UPDATE trials ... WHERE id = :trial_id AND status = :from_status AND lease_owner = :worker_id AND attempt = :attempt AND lease_expires_at > func.now()`：
     - `to_status == GRADING`：保留 `lease_owner`，若传入 `lease_seconds` 则顺延 `lease_expires_at` 与 `last_heartbeat_at`，写入 `metrics`。
     - `to_status == PENDING`：清空 `lease_owner = None`、`lease_expires_at = None`、`last_heartbeat_at = None`，记录 `error_type` / `error_message`（不清空 `attempt`）。
     - `to_status in TERMINAL_TRIAL_STATUSES`：清空 `lease_owner = None`、`lease_expires_at = None`，写入 `finished_at = func.now()` 及可选 `metrics` / `error_type` / `error_message`。
   - 影响行数为 0 立即抛 `LeaseLostError`。
   - 当 `to_status in TERMINAL_TRIAL_STATUSES` 时，同事务执行 `_reconcile_run_status`：先 `SELECT ... FROM eval_runs WHERE id = :run_id FOR UPDATE` 锁定 Run，聚合该 Run 全部 Trial 状态计数，调用 `compute_run_status`；若状态变更则更新 `eval_runs.status`（转终态时设置 `completed_at = func.now()`）。
4. **`reclaim_expired_leases`**：
   - `SELECT ... FROM trials WHERE status IN ('running', 'grading') AND lease_expires_at < func.now() ORDER BY lease_expires_at ASC LIMIT :limit FOR UPDATE SKIP LOCKED`。
   - 查询关联 `EvalRun.status`：若 Run 已 `CANCELLED` 则目标状态为 `CANCELLED`（`error_type="RunCancelled"`）；否则调用 `resolve_retry_or_fail(trial.status, attempt=trial.attempt, max_attempts=trial.max_attempts)`（`PENDING` 时 `error_type="LeaseExpired"`，`FAILED` 时 `error_type="LeaseExpiredExhausted"`）。
   - 逐条经 `validate_trial_transition` 校验后更新，清空租约字段；终态记录 `finished_at = func.now()`。
   - 对涉及的 `run_id` 执行 `_reconcile_run_status`，组装并返回 `list[ReclaimedTrial]`。
5. **`cancel_run`（无死锁保证）**：
   - 锁定 `EvalRun`（`SELECT ... FROM eval_runs WHERE id = :run_id FOR UPDATE`）；不存在抛 `NotFoundError`，已在终态抛 `ConflictError`。
   - 将 `EvalRun` 置为 `CANCELLED` 并写入 `completed_at = func.now()`。
   - 使用 `SELECT id FROM trials WHERE run_id = :run_id AND status = 'pending' FOR UPDATE SKIP LOCKED` 批量将未抢占的 `PENDING` Trial 经 FSM 校验后更新为 `CANCELLED`（`finished_at = func.now()`, `error_type = "RunCancelled"`）。*（使用 `SKIP LOCKED` 避免与 `claim_next_trial` 形成 `Trial <-> EvalRun` 锁环；正在被抢占的 Trial 将通过控制面取消事件或下一次心跳感知并中止。）*

---

### 3.4 Redis Lua 原子双维度限流（`scheduler/lua/token_bucket.lua` + `scheduler/rate_limiter.py`）

#### Lua 脚本契约（`src/prismeval/scheduler/lua/token_bucket.lua`）
- 独立 `.lua` 文件，禁止内联长字符串在 Python 代码中。
- `KEYS`: `[rpm_key, tpm_key]`
- `ARGV`: `[rpm_capacity, rpm_refill_per_sec, tpm_capacity, tpm_refill_per_sec, req_cost, token_cost, ttl_seconds]`
- 使用 Redis 服务端 `redis.call('TIME')` 计算当前毫秒时间戳 `now_ms`。
- 分别按 `min(capacity, stored_tokens + elapsed_sec * refill_per_sec)` 计算当前可用 `rpm_avail` 与 `tpm_avail`（键不存在时初始化为满桶 `capacity`）。
- **原子 all-or-nothing 扣减**：
  - 仅当 `rpm_avail >= req_cost` **且** `tpm_avail >= token_cost` 时，同时扣减两个桶并写回 `HSET key tokens ... ts now_ms` + `EXPIRE key ttl_seconds`，返回 `{1, 0, math.floor(rpm_avail), math.floor(tpm_avail)}`。
  - 任一维度不足时，**两个桶均不扣减**，计算两维度各自所需等待毫秒数的较大值 `retry_after_ms = max(1, rpm_wait_ms, tpm_wait_ms)`，返回 `{0, retry_after_ms, math.floor(rpm_avail), math.floor(tpm_avail)}`。

#### Python 封装（`src/prismeval/scheduler/rate_limiter.py`）
```python
@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_ms: int
    rpm_remaining: int
    tpm_remaining: int


class RedisRateLimiter:
    def __init__(
        self,
        redis: Redis,
        *,
        rpm_limit: int,
        tpm_limit: int,
        key_prefix: str = "prismeval",
        bucket_ttl_seconds: int = 120,
    ) -> None: ...

    async def try_acquire(
        self,
        bucket_key: str = "global",
        *,
        tokens: int = 1,
        requests: int = 1,
        rpm_limit: int | None = None,
        tpm_limit: int | None = None,
    ) -> RateLimitDecision: ...

    async def acquire(
        self,
        bucket_key: str = "global",
        *,
        tokens: int = 1,
        requests: int = 1,
        max_wait_seconds: float | None = None,
        rpm_limit: int | None = None,
        tpm_limit: int | None = None,
    ) -> RateLimitDecision: ...
```
- 边界校验：若 `requests <= 0` 或 `tokens < 0` 抛 `ValidationError`；若 `requests > effective_rpm` 或 `tokens > effective_tpm`（单次请求永远无法满足）直接抛 `RateLimitExceededError`（不死等）。
- `acquire` 在 `allowed=False` 时异步 `asyncio.sleep(min(retry_after_ms / 1000.0, remaining))`，超时则抛 `RateLimitExceededError`。

---

### 3.5 Redis Pub/Sub 事件总线（`src/prismeval/scheduler/events.py`）

- 频道命名：
  - Run 事件流：`f"{key_prefix}:runs:{run_id}:events"`
  - Worker 全局取消控制频道：`f"{key_prefix}:control:cancel"`
- 事件 Schema（Pydantic v2）：
  ```python
  class TrialEventPayload(BaseModel):
      trial_id: UUID
      case_id: UUID
      sample_index: int
      status: TrialStatus
      attempt: int
      lease_owner: str | None = None
      error_type: str | None = None
      duration_ms: int | None = None


  class RunEvent(BaseModel):
      event_type: Literal["snapshot", "trial_updated", "run_updated", "done"]
      run_id: UUID
      timestamp: datetime
      run_status: EvalRunStatus
      total_trials: int
      counts: dict[str, int]
      trial: TrialEventPayload | None = None
  ```
- `RunEventBus(redis: Redis, key_prefix: str = "prismeval")`：
  - `async def publish_run_event(self, event: RunEvent) -> None`
  - `async def publish_cancel_signal(self, run_id: UUID) -> None`
  - `@asynccontextmanager async def subscribe_run_events(self, run_id: UUID) -> AsyncIterator[PubSub]`
  - `@asynccontextmanager async def subscribe_cancel_signals(self) -> AsyncIterator[PubSub]`
  - `format_sse(event: RunEvent) -> str`（返回 `f"event: {event.event_type}\ndata: {event.model_dump_json()}\n\n"`）

---

### 3.6 Runner / Grader 最小协议与 MockRunner

#### `src/prismeval/runner/base.py`（严禁 import `prismeval.db` 或 `prismeval.scheduler`）
```python
class TrialExecutionRequest(BaseModel):
    run_id: UUID
    trial_id: UUID
    case_id: UUID
    case_external_id: str
    sample_index: int
    attempt: int
    prompt: str
    input_payload: dict[str, Any] = Field(default_factory=dict)
    agent_name: str
    agent_version: str
    agent_config: dict[str, Any] = Field(default_factory=dict)
    artifact_prefix: str
    timeout_seconds: int


class RunnerResult(BaseModel):
    exit_code: int = 0
    duration_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 1
    output_summary: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentRunner(Protocol):
    @property
    def requires_sandbox(self) -> bool: ...
    async def run(
        self,
        request: TrialExecutionRequest,
        artifact_store: ArtifactStore,
    ) -> RunnerResult: ...
    async def cleanup(self, trial_id: UUID, artifact_prefix: str) -> None: ...


class RunnerLookup(Protocol):
    def get(self, runner_type: str) -> AgentRunner: ...
```

#### `src/prismeval/runner/registry.py`
- `RunnerRegistry` 实现 `RunnerLookup`：`register(runner_type: str, runner: AgentRunner)`、`get(runner_type: str) -> AgentRunner`（未注册抛 `RunnerNotFoundError`）、`registered_types() -> list[str]`。

#### `src/prismeval/runner/mock_runner.py`
- `MockRunner` 实现 `AgentRunner`，`requires_sandbox` 默认 `False`（构造参数可覆写以测试沙箱信号量）。
- 配置合并优先级：`request.input_payload.get("mock", {})` 覆盖 `request.agent_config.get("mock", {})`，支持参数：
  - `delay_ms: int = 50`：异步 `asyncio.sleep(delay_ms / 1000)`。
  - `fail_attempts: int = 0`：若 `request.attempt <= fail_attempts`，抛 `RetryableExecutionError`。
  - `fatal_error: bool = False`：抛 `FatalExecutionError`。
  - `hang: bool = False`：持续阻塞挂起直至被超时或取消。
  - `exit_code: int = 0`、`input_tokens: int = 100`、`output_tokens: int = 50`、`cache_read_tokens: int = 0`、`cost_usd: str = "0.001000"`、`turn_count: int = 1`。
  - `write_artifact: bool = True`：通过 `artifact_store.put_json(f"{request.artifact_prefix}/mock_attempt_{request.attempt}.json", {...})` 落盘冷存储。
- `cleanup(...)` 为幂等空操作（可记录清理计数供测试验证）。

#### `src/prismeval/grader/base.py`
```python
class GradeSummary(BaseModel):
    passed: bool = True
    details: dict[str, Any] = Field(default_factory=dict)


class GraderPipeline(Protocol):
    async def grade(
        self,
        trial_id: UUID,
        artifact_prefix: str,
        grader_config: dict[str, Any],
    ) -> GradeSummary: ...


class NoopGraderPipeline:
    async def grade(
        self,
        trial_id: UUID,
        artifact_prefix: str,
        grader_config: dict[str, Any],
    ) -> GradeSummary:
        return GradeSummary(passed=True)
```

---

### 3.7 `LeaseReaper` 与 `WorkerPool`（`reaper.py` & `worker.py`）

#### `LeaseReaper`（`src/prismeval/scheduler/reaper.py`）
- 构造参数：`store: SchedulerStore`、`event_bus: RunEventBus`、`interval_seconds: float`、`batch_size: int = 50`、`on_reclaim: Callable[[ReclaimedTrial], Awaitable[None]] | None = None`。
- `run_once() -> list[ReclaimedTrial]`：调用 `store.reclaim_expired_leases(limit=self._batch_size)`，对每条被回收的 Trial 幂等调用 `on_reclaim`（异常仅记录日志不中断批处理），并通过 `event_bus` 发布 `trial_updated`（若 `run_status_changed` 则额外发布 `run_updated`）。
- `run_forever(stop_event: asyncio.Event)`：按 `interval_seconds` 周期运行 `run_once()`，响应 `stop_event` 快速退出。

#### `WorkerPool`（`src/prismeval/scheduler/worker.py`）
- **严格依赖约束**：仅 import `config`, `errors`, `db`, `storage`, `runner.base`, `grader.base` 与同层 `scheduler/*`，**严禁** import `runner.mock_runner` / `runner.registry` / `api`。
- 构造参数：`settings: Settings`、`store: SchedulerStore`、`runner_lookup: RunnerLookup`、`artifact_store: ArtifactStore`、`event_bus: RunEventBus`、`rate_limiter: RedisRateLimiter | None = None`、`grader_pipeline: GraderPipeline | None = None`、`worker_id: str | None = None`、`enable_reaper: bool = True`。
- `worker_id` 默认生成 `f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"`。
- 核心执行流程（单 Trial）：
  1. 抢占 `ClaimedTrial`；发布 `trial_updated`（`RUNNING`），若 `run_started_transition` 为真则发布 `run_updated`（`RUNNING`）。
  2. 注册当前执行协程到 `self._inflight_by_run[claimed.run_id]`；启动心跳协程按 `heartbeat_interval_seconds` 调用 `store.heartbeat(...)`。
     - 心跳返回 `LeaseLostError`：标记 `lease_lost=True` 并 cancel 执行协程。
     - 心跳返回 `run_cancelled=True` 或控制频道收到该 `run_id` 取消信号：标记 `run_cancelled=True` 并 cancel 执行协程。
  3. **阶段切换无竞态保护**：执行阶段与评分阶段之间通过每 Trial 一把 `asyncio.Lock` 串行化「心跳续租」与「状态流转」，避免心跳使用旧状态 `RUNNING` 与 `transition_trial(RUNNING -> GRADING)` 并发碰撞误报 `LeaseLostError`。
  4. 执行阶段（受 `asyncio.timeout(claimed.timeout_seconds)` 约束）：
     - 若配置了 `rate_limiter`，向 `bucket_key = str(claimed.agent_config.get("rate_limit_key", "global"))` 申请令牌（`tokens = int(claimed.agent_config.get("estimated_tokens", 100))`，`max_wait_seconds = claimed.timeout_seconds`）。
     - 通过 `runner_lookup.get(claimed.runner_type.value)` 获取 Runner；若 `runner.requires_sandbox` 或 `claimed.agent_config.get("use_sandbox")` 为真，先获取 `sandbox_semaphore`。
     - 调用 `await runner.run(request, artifact_store)`。
  5. 拿到 `RunnerResult` 后，在状态锁保护下调用 `store.transition_trial(..., from_status=RUNNING, to_status=GRADING, lease_seconds=settings.lease_seconds, metrics=...)`，更新心跳期望状态为 `GRADING`，发布 `trial_updated`。
  6. 评分阶段：调用 `grader_pipeline.grade(...)`（默认 `NoopGraderPipeline`）。
  7. 评分完成后调用 `store.transition_trial(..., from_status=GRADING, to_status=SUCCEEDED)`，发布 `trial_updated`（若 `run_status_changed` 再发 `run_updated`）。
  8. 异常收口矩阵：
     - `LeaseLostError`：尽力调用 `runner.cleanup(...)`，**禁止任何 DB 写入**，直接结束该 Trial 处理。
     - `run_cancelled` 导致的 `CancelledError`：尽力调用 `runner.cleanup(...)`，Fencing 流转至 `CANCELLED`，发布事件。
     - `TimeoutError` / `ExecutionTimeoutError`：
       - 若处于 **`RUNNING` 阶段**：尽力调用 `runner.cleanup(...)`，Fencing 直接流转 `RUNNING -> TIMEOUT`（不重试，`error_type="ExecutionTimeout"`），发布事件。
       - 若处于 **`GRADING` 阶段**：Fencing 直接流转 `GRADING -> FAILED`（不重试，`error_type="GradingTimeout"`，避免混淆 Agent 超时指标或重跑昂贵的执行阶段），发布事件。
     - `RetryableExecutionError` / `RateLimitExceededError`：尽力调用 `runner.cleanup(...)`，按 `resolve_retry_or_fail` 流转至 `PENDING` 或 `FAILED`，发布事件。
     - `FatalExecutionError` / 其他未预期异常：尽力调用 `runner.cleanup(...)`，Fencing 流转至 `FAILED`，发布事件。
- 结构化日志：抢占、心跳丢失、流转、重试、超时、取消、回收等关键日志必须携带 `extra={"run_id": ..., "trial_id": ..., "worker_id": ..., "attempt": ...}`。

---

### 3.8 API 与 CLI 契约

#### 新增 HTTP 端点（`src/prismeval/api/routers/runs.py`）
| Method & Path | 状态码 | 说明 |
| :--- | :--- | :--- |
| `POST /api/v1/runs/{run_id}/cancel` | `200` / `404` / `409` | 调用 `store.cancel_run(run_id)`，返回 `{"run": EvalRunResponse, "cancelled_pending_trials": int}`；同步向 `event_bus` 发布 `run_updated`（`cancelled`）与 `control:cancel` 信号。Run 不存在返回 `404`，已在终态返回 `409`。 |
| `GET /api/v1/runs/{run_id}/events` | `200` / `404` | `Content-Type: text/event-stream`（带 `Cache-Control: no-cache`、`X-Accel-Buffering: no`）。**先校验 Run 存在并订阅 Redis Pub/Sub 频道，再查 PG 发送首包 `event: snapshot`**（严防订阅窗口丢终态事件）。若快照已是终态则立即发 `event: done` 关闭；否则实时转发事件并按 `sse_keepalive_seconds` 发送 `: keepalive\n\n`，收到终态事件后补发 `event: done` 并正常关闭流。 |

#### CLI 入口（`src/prismeval/cli.py`）
- `uv run prismeval worker [--concurrency N] [--sandbox-concurrency N] [--worker-id ID] [--no-reaper]`
- 读取 `Settings()`，初始化 DB Engine、Redis、LocalArtifactStore、SchedulerStore、RedisRateLimiter、RunEventBus、`RunnerRegistry`（注册 `"mock": MockRunner()`）、`NoopGraderPipeline` 与 `WorkerPool`；监听 `SIGINT` / `SIGTERM` 触发优雅退出并释放 DB / Redis 连接池。

---

## 4. 关键边界条件与不变量

1. **六层严格单向依赖**：
   - `scheduler/` 严禁 import `runner.mock_runner`、`runner.registry`、`api`、`analytics`。
   - `runner/` 严禁 import `db`、`scheduler`、`api`、`analytics`。
   - 全仓严禁出现任何 `harbor` 导入。
2. **FSM 单口流转**：除 `scheduler/fsm.py` 校验放行外，禁止在业务代码中绕过状态机直接修改 `trial.status`；`SUCCEEDED` 等终态严禁被再次抢占或修改。
3. **Fencing 防僵尸写**：所有 Worker 侧续租与状态更新 SQL 必须同时匹配 `(id, status, lease_owner, attempt)` 且 `lease_expires_at > now()`（使用 PG 服务端 `now()`，不使用客户端本地时间）；影响行数为 0 必须抛 `LeaseLostError` 并立即中止写入。
4. **锁序无死锁**：`claim_next_trial` 仅锁定 `trials` 行（`FOR UPDATE OF trials SKIP LOCKED`）；`cancel_run` 先锁 `eval_runs` 再用 `SKIP LOCKED` 取消 `pending` trials，彻底避免与 `transition_trial`（先 `trials` 后 `eval_runs`）产生锁环。
5. **SSE 零漏终态**：`GET /api/v1/runs/{run_id}/events` 必须先建立 Redis Pub/Sub 订阅，再读取 PG 快照发送 `snapshot`，杜绝在“查快照 → 建订阅”间隙漏掉最后一条终态事件导致流挂死。
6. **测试环境严格隔离**：集成测试使用 `PRISMEVAL_TEST_DATABASE_URL` 与独立测试 `redis_key_prefix`（用例结束按前缀 `SCAN` + `DELETE` 清理，严禁 `FLUSHALL` 误删非测试数据）；集成测试**禁止 Mock 掉 PG `SKIP LOCKED`、租约 Fencing、Reaper 或 Redis Lua 限流**。

---

## 5. 验收标准（必须可自动验证）

交付前必须按顺序执行并通过以下全部命令：

```bash
# 1. 同步依赖与 CLI 入口
uv sync

# 2. 确保 PostgreSQL + Redis 运行并完成迁移
docker compose up -d
uv run alembic upgrade head

# 3. 代码风格与静态检查
uv run ruff check .
uv run ruff format --check .

# 4. 纯单元测试（零外部依赖）
uv run pytest tests/unit -v

# 5. 集成测试（真实 PG + Redis + 真实 Worker 子进程 kill -9）
uv run pytest tests/integration -v

# 6. 全量测试
uv run pytest -v
```

核心测试覆盖验收点（必须在对应测试文件中落地）：
- `tests/unit/test_fsm.py`：
  - 验证全部合法流转放行、全部非法流转（特别是从 `SUCCEEDED`/`FAILED`/`TIMEOUT`/`CANCELLED` 向外流转）抛 `InvalidStateTransitionError`。
  - 验证 `attempt >= max_attempts` 时禁止重新抢占与回队 `PENDING`。
  - 验证 `compute_run_status` 方案 A 语义（全终态收敛为 `COMPLETED`，`CANCELLED` 保持不可逆）。
- `tests/unit/test_mock_runner.py`：
  - 验证 `MockRunner` 延迟执行、按 `fail_attempts` 抛 `RetryableExecutionError` 后成功、`fatal_error` 抛 `FatalExecutionError`、写入冷存储产物、以及 `RunnerRegistry` 未知类型抛 `RunnerNotFoundError`。
- `tests/integration/test_scheduler_skip_locked_and_fencing.py`：
  - **并发互斥**：20 条 `PENDING` Trial 下并发发起 8 个 `claim_next_trial`，断言无重复抢占且全部被唯一认领。
  - **Reaper + Fencing**：Worker A 抢占 Trial（`attempt=1`）并让租约过期 → Reaper 回收回 `PENDING` → Worker B 抢占（`attempt=2`）→ 过期的 Worker A 调用 `heartbeat` 与 `transition_trial` 均抛 `LeaseLostError` 且 DB 状态不被篡改 → Worker B 顺利跑完 `GRADING -> SUCCEEDED`，`EvalRun` 收敛为 `COMPLETED`。
  - **重试耗尽与超时不重试**：验证 `RetryableExecutionError` 重试至第 3 次成功；`FatalExecutionError` 第 1 次直接 `FAILED`；`RUNNING` 阶段 `hang=True` 超时第 1 次直接 `TIMEOUT` 不重试；`GRADING` 阶段抛出 `TimeoutError` 直接流转 `FAILED`（`error_type == "GradingTimeout"`）不重试；租约过期耗尽 `max_attempts` 后 Reaper 标记 `FAILED`。
- `tests/integration/test_rate_limiter_lua.py`：
  - 验证真实 Redis 上 RPM 限流生效、`retry_after_ms > 0`。
  - 验证 TPM 不足时**原子拒绝且不扣减 RPM 令牌**。
  - 验证时间窗口补桶后 `acquire()` 成功，以及超等待上限或单次超桶容量抛 `RateLimitExceededError`。
- `tests/integration/test_worker_kill9_and_sse.py`：
  - **30 Trial 并发 + `kill -9` 断点续跑 + SSE 实时流**：
    - 创建 `M=10, k=3` 共 30 条 `MockRunner` Trial，开启 `GET /api/v1/runs/{run_id}/events` SSE 消费协程。
    - 用 `subprocess.Popen` 启动真实 `uv run prismeval worker` 子进程（指向测试库与测试 Redis 前缀，短租约如 `lease_seconds=2.0`、`heartbeat=0.4`、`reaper=0.4`）。
    - 待部分 Trial（≥ 4 条）进入 `SUCCEEDED` 且仍有 Trial 处于 `RUNNING` 时，记录已完成 Trial 的 `(id, attempt, finished_at)`，对 Worker 进程发送 **`SIGKILL` (`kill -9`)**。
    - 启动新 Worker 子进程，等待全部 30 条 Trial 跑完且 SSE 收到 `done` 事件后优雅停止新 Worker。
    - 断言：30 条 Trial 全部 `SUCCEEDED`、`EvalRun.status == "completed"`、**被杀前已 `SUCCEEDED` 的 Trial 维持 `attempt == 1` 且 `finished_at` 完全未变（零重复执行）**、至少 1 条中断中的 Trial 被 Reaper 回收后以 `attempt >= 2` 跑通、SSE 收到 `snapshot` + `trial_updated` + `run_updated` + `done`。
  - **Run 取消端到端**：创建多条长延迟 Trial 并启动 Worker，中途调用 `POST /api/v1/runs/{run_id}/cancel` 返回 `200`，验证 `PENDING` Trial 立即取消、运行中 Trial 被中止为 `CANCELLED`、SSE 收到取消终态与 `done`、重复取消返回 `409`。
