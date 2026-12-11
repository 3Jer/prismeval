# Task Spec: Day 4 - [M06] OTel GenAI 轨迹可观测与冷热存储层（Tracer）

> 执行前请先阅读仓库根目录 [AGENTS.md](../../AGENTS.md)、[ARCHITECTURE.md](../../ARCHITECTURE.md) 与 [day3-m04-m05-runner.md](./day3-m04-m05-runner.md)。

---

## 1. 目标与边界

### 本次做什么
- [ ] **OTel GenAI 规范领域模型与归一化工具（`tracer/schema.py`）**：
  - 定义跨适配器共享的 `SpanRecord`、`TraceSummary`、`TraceSpanNode`、`TraceTree`、`SpanPayloadResult`、`TraceIngestRequest`、`TraceIngestResult` 等 Pydantic v2 模型。
  - 实现 W3C/OTel 规范标识生成（`trace_id = trial_id.hex` 32-hex；`span_id` 16-hex 确定性哈希）、Prompt Cache 命中率计算（`cache_read_tokens / input_tokens` 边界处理）、UTC 时间戳单调推算、字段长度截断与 `Decimal(12, 6)` 精度归一化。
- [ ] **多源轨迹适配器（严禁依赖 `runner/` 与 `harbor`）**：
  - **`tracer/atif_adapter.py`**：直接解析 `ArtifactStore` 中的 `atif.json`（ATIF-v1.8 JSON 字典）为对齐 OTel GenAI 语义的嵌套 Span 树（`TRIAL → TURN → LLM_CALL / TOOL_CALL`），同时将 `extra.events` / `subagent_trajectory_ref` 映射为 `COMPACT_EVENT` / `SUBAGENT` Span，并在同目录存在 `events.jsonl` 时按需补全 `latency_ms`、存在 `verifier.json` 时挂接 `VERIFIER` Span。
  - **`tracer/event_adapter.py`**：解析 `events.jsonl` 为嵌套 Span 树，**同时兼容** `ProtocolRunner` 的信封格式（`{"schema_version": 1, "seq", "event_type", "timestamp", "turn", "payload"}`，含 OpenAI `function.arguments` 字符串）与 `TreeJCode` 的平铺格式（`{"type", "turn", ...}`），覆盖 `turn_start / llm_response / tool_result / compact_event / subagent / final` 及 `verifier.json`。
  - **兜底构建**：当 Trial 既无 `atif.json` 也无 `events.jsonl`（如 Harbor `oracle` / `nop` 或 `MockRunner`）时，基于 `execution.json`（如有）与 Trial 汇总指标生成最小合法树（`TRIAL` 根 Span + 可选 `VERIFIER` 子 Span）。
- [ ] **冷热分离写入器与租约 Fencing（`tracer/writer.py` & `tracer/ingestor.py`）**：
  - **冷数据**：将每个 attempt 中带有大 Payload（Prompt/Instruction、Assistant 消息与 Reasoning、Tool 参数与输出、Verifier stdout/stderr、Git Patch 摘要/正文）的 Span 统一序列化并原子写入单一冷存储文件 `{artifact_prefix}/attempt_{attempt}/trace_payloads.jsonl`（通过 `ArtifactStore.put_bytes` 原子落盘，每行一条 JSON 对象，按 1-based 行号生成 `payload_ref = "{key}#L{line_no}"`，与 `ArtifactStore.read_jsonl_line(ref)` 严格兼容）。
  - **热数据 + Fencing 落库**：在同一 PostgreSQL 事务内，对 `Trial` 行执行租约 Fencing 校验（`FOR UPDATE` 锁定并校验 `lease_owner / attempt / expected_status / lease_expires_at > clock_timestamp()`，失配立即抛 `LeaseLostError` 回滚），随后幂等替换该 `trial_id` 的旧 `trace_spans` 并批量写入新 attempt 的 Spans（同时支持离线/测试无 Fencing 模式的幂等替换）。
  - 定义 `TraceIngestor` Protocol、`NoopTraceIngestor` 与 `DefaultTraceIngestor`（按 `atif.json` → `events.jsonl` → 兜底优先级编排解析与冷热落库；产物 JSON 损坏时抛出 `TraceParseError`）。
- [ ] **Trace 查询与懒加载服务（`tracer/query.py`）**：
  - 实现 `TraceQueryService`，供 API 层与 Day 5 Grader 层复用：查询任意 Trial 完整嵌套 Trace 树（或扁平 Span 列表，支持按 `span_type` 过滤）、计算无重复计费的 `TraceSummary`、以及按 `span_id` 经 `ArtifactStore.read_jsonl_line(span.payload_ref)` 按需懒加载冷 Payload。
- [ ] **`WorkerPool` 与 CLI 集成（`scheduler/worker.py`、`cli.py`）**：
  - `WorkerPool.__init__` 向后兼容新增可选参数 `trace_ingestor: TraceIngestor | None = None`（默认 `NoopTraceIngestor()`，确保 Day 2/3 既有测试零破坏）；`cli.py` 默认装配 `DefaultTraceIngestor`。
  - **正常路径**：Trial 从 `RUNNING` 流转到 `GRADING` 后、执行 `grader_pipeline.grade(...)` **之前**调用 `trace_ingestor.ingest(...)`；若产物损坏抛 `TraceParseError`，令 Trial 进入 `FAILED`。
  - **失败/超时终态路径**：在 `RUNNING` 阶段因 `ExecutionTimeoutError` / `FatalExecutionError` / 重试耗尽即将进入终态（`TIMEOUT` / `FAILED`）前（仍持有租约），best-effort 执行一次部分 Trace 入库（记录 warning 但绝不掩盖原始执行异常）。
- [ ] **FastAPI 查询与懒加载接口（`api/routers/trials.py`、`api/schemas/trace.py`）**：
  - `api/app.py` 生命周期中初始化并挂载 `app.state.artifact_store`（`LocalArtifactStore`）。
  - 新增 3 个薄路由：
    - `GET /api/v1/trials/{trial_id}`
    - `GET /api/v1/trials/{trial_id}/trace`（支持 `view=tree|flat`、`span_type` 过滤，绝不内联冷 Payload 正文）
    - `GET /api/v1/trials/{trial_id}/spans/{span_id}/payload`（按需懒加载冷存储 Payload；无 `payload_ref` 返回 `200` + `payload: null`）
- [ ] **全面单元与真实 PG 集成测试**：
  - 纯单测覆盖全部适配器、扩展事件、Cache 命中率、时间推算、树还原与 `TraceSummary` 防重复计费、架构边界 AST 检查。
  - 真实 PG + `LocalArtifactStore` 集成测试覆盖冷热入库、API 嵌套树查询与懒加载、幂等替换、租约 Fencing 防僵尸覆写，以及 `WorkerPool` 端到端正常/失败/损坏产物链路。

### 明确不做什么（严禁越界）
- **不改数据库表结构、不新增 Alembic 迁移**：`trace_spans` 表、`SpanType` 与 `SpanStatus` 已在 Day 1 (`0001_initial_schema.py`) 完整就绪，严禁修改表结构或枚举定义。
- **不破坏分层与 Harbor 隔离边界**：`src/prismeval/tracer/` 严禁 `import prismeval.runner.*`、`prismeval.scheduler.*`、`prismeval.grader.*`、`prismeval.api.*`、`prismeval.analytics.*` 或 `harbor`。
- **不实现 Day 5 多维 Grader 与归因**：不修改 `grader/base.py` 之外的评分逻辑，不写 `grade_results` 表。
- **不引入重型可观测组件或 SDK**：不引入 `opentelemetry-sdk`、`opentelemetry-exporter-*` 或 OTel Collector，仅在 Schema 与 `attributes` 命名上对齐 OpenTelemetry GenAI 语义规范。
- **不实现 Day 6 的 `analytics/` 与前端 `web/`**，也不新增通用任意文件下载接口。

---

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：

### 领域异常与基础仓储（修改）
- `src/prismeval/errors.py`（新增 `TraceParseError(PrismEvalError)`）
- `src/prismeval/db/repositories/eval_run.py`（新增 `get_trial(trial_id: UUID) -> Trial`）

### L4 轨迹可观测核心（新增 / 修改）
- `src/prismeval/tracer/__init__.py`（导出稳定公开接口）
- `src/prismeval/tracer/schema.py`（新增：OTel GenAI Span 模型、常量、确定性 ID、Cache 命中率与归一化辅助函数）
- `src/prismeval/tracer/atif_adapter.py`（新增：ATIF-v1.8 + 扩展事件 + Verifier → Span 列表）
- `src/prismeval/tracer/event_adapter.py`（新增：ProtocolRunner 信封格式 / TreeJCode 平铺格式 `events.jsonl` + Verifier → Span 列表）
- `src/prismeval/tracer/writer.py`（新增：冷存储原子写 `trace_payloads.jsonl` + PG `trace_spans` 事务性幂等/Fencing 写入）
- `src/prismeval/tracer/ingestor.py`（新增：`TraceIngestor` Protocol、`NoopTraceIngestor`、`DefaultTraceIngestor`）
- `src/prismeval/tracer/query.py`（新增：`TraceQueryService`，嵌套树还原、`TraceSummary` 聚合、冷 Payload 懒加载）

### L2 调度接入与 CLI 装配（修改）
- `src/prismeval/scheduler/worker.py`（向后兼容注入 `trace_ingestor`；`GRADING` 前执行 Trace 入库；`RUNNING` 进终态 `TIMEOUT/FAILED` 前执行 best-effort 部分 Trace 入库）
- `src/prismeval/cli.py`（为 `WorkerPool` 装配 `DefaultTraceIngestor`）

### L6 API 入口（新增 / 修改）
- `src/prismeval/api/app.py`（`lifespan` 挂载 `app.state.artifact_store`，注册 `trials.router`）
- `src/prismeval/api/deps.py`（新增 `get_artifact_store`、`get_trace_query_service` 与类型别名 `ArtifactStoreDep`、`TraceQuery`）
- `src/prismeval/api/schemas/trace.py`（新增：`TraceSpanResponse`、`TraceSpanNodeResponse`、`TraceSummaryResponse`、`TrialTraceResponse`、`SpanPayloadResponse`）
- `src/prismeval/api/routers/trials.py`（新增：`GET /trials/{trial_id}`、`GET /trials/{trial_id}/trace`、`GET /trials/{trial_id}/spans/{span_id}/payload`）

### 测试文件（新增）
- `tests/unit/test_tracer_schema_and_adapters.py`（新增：零外部依赖单测，覆盖 Schema、ATIF 适配器、双格式 Event 适配器、扩展事件、Verifier、兜底树与损坏产物异常）
- `tests/unit/test_tracer_query_tree.py`（新增：零外部依赖单测，覆盖嵌套树组装、确定性排序、孤儿防御、`TraceSummary` 防重复计费与冷热分离断言）
- `tests/integration/test_tracer_and_api.py`（新增：`@pytest.mark.integration`，覆盖真实 PG + `LocalArtifactStore` 冷热写入、幂等替换、Lease Fencing 防僵尸写、API 嵌套树与懒加载、`WorkerPool` 端到端正常/失败/损坏链路）

---

## 3. 数据模型 / 接口契约

### 3.1 数据库表复用与字段约束（只读既有表，不改迁移）

严格遵循 [models.py](../../src/prismeval/db/models.py#L180-L212) 与 `0001_initial_schema.py` 的现有 `trace_spans` 约束：
- `trace_id`: `String(32)` — 固定为 `trial_id.hex`（32 位小写 hex，对齐 W3C TraceContext）
- `span_id`: `String(16)` — 16 位小写 hex，由确定性哈希 `sha256(f"{trial_id.hex}:{attempt}:{seq}:{logical_key}").hexdigest()[:16]` 生成（同 Trial 内唯一）
- `parent_span_id`: `String(16) | None` — 根 `TRIAL` Span 为 `None`，其余指向父节点 `span_id`
- `span_type`: `SpanType`（`trial | turn | llm_call | tool_call | compact_event | subagent | verifier`）
- `name`: `String(256)` — 对齐 OTel GenAI 命名，超长截断至 256 字符：
  - `TRIAL`: `f"trial {agent_name}"`（若 `agent_name` 为空则 `"trial"`）
  - `TURN`: `f"turn.{turn_index}"`
  - `LLM_CALL`: `f"chat {model}"`（若 `model` 为空则 `"chat"`）
  - `TOOL_CALL`: `f"execute_tool {tool_name}"`
  - `COMPACT_EVENT`: `"compact_context"`
  - `SUBAGENT`: `f"invoke_agent {subagent_name}"`（默认 `"invoke_agent"`）
  - `VERIFIER`: `"verify"`
- `status`: `SpanStatus`（`ok | error | unset`）
- `model`: `String(128) | None`（截断至 128 字符）
- `tool_name`: `String(128) | None`（截断至 128 字符）
- `started_at`: `TIMESTAMPTZ NOT NULL`（统一 UTC）
- `ended_at`: `TIMESTAMPTZ | None`（统一 UTC，保证 `ended_at >= started_at`）
- `latency_ms`: `Integer | None`（非负整数）
- `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`: `Integer NOT NULL`（均 `>= 0`）
- `cost_usd`: `Numeric(12, 6) NOT NULL`（`>= Decimal("0")`，量化至 6 位小数）
- `attributes`: `JSONB NOT NULL`（**仅存轻量热标量/短元数据，严禁写入大段 Prompt、Tool Output、Patch 或 Verifier 日志正文**）
- `payload_ref`: `String(512) | None`（形如 `"{artifact_prefix}/attempt_{attempt}/trace_payloads.jsonl#L{line_no}"`）

---

### 3.2 OTel GenAI 语义属性与冷数据边界（`src/prismeval/tracer/schema.py`）

#### 热属性（`attributes` JSONB）标准键
- 所有 Span 均携带：
  - `prismeval.seq`: `int`（从 `0` 开始严格递增的逻辑序号，保证同时间戳兄弟节点排序确定）
  - `prismeval.attempt`: `int`
  - `gen_ai.operation.name`: `"trial" | "turn" | "chat" | "execute_tool" | "compact_context" | "invoke_agent" | "verify"`
- `TRIAL` 根 Span 额外携带：
  - `prismeval.runner_type`: `"harbor" | "protocol" | "mock"`
  - `prismeval.source`: `"atif" | "events" | "fallback"`（标明本次轨迹解析来源）
  - `prismeval.agent_name` / `prismeval.agent_version`
  - `prismeval.exit_code`: `int | None`
  - `prismeval.turn_count`: `int`
  - `prismeval.cache_hit_rate`: `float | None`
  - `prismeval.primary_reward`: `float | None`、`prismeval.reward_valid`: `bool | None`（如有 Verifier）
  - `prismeval.error_type`: `str | None`
  - `prismeval.artifact_refs`: `dict[str, str]`（仅短路径指针）
- `TURN` Span 额外携带：`prismeval.turn: int`、`prismeval.step_id: int | None`、`prismeval.cache_hit_rate: float | None`
- `LLM_CALL` Span 额外携带：`gen_ai.request.model`、`gen_ai.usage.input_tokens`、`gen_ai.usage.output_tokens`、`gen_ai.usage.cache_read.input_tokens`、`gen_ai.usage.cache_creation.input_tokens`、`prismeval.turn`、`prismeval.cache_hit_rate`、`prismeval.tool_call_count`、`prismeval.has_reasoning: bool`
- `TOOL_CALL` Span 额外携带：`gen_ai.tool.name`、`gen_ai.tool.call.id`、`prismeval.turn`、`prismeval.is_error: bool`
- `COMPACT_EVENT` Span 额外携带：`prismeval.turn`、`prismeval.tokens_before: int | None`、`prismeval.tokens_after: int | None`、`prismeval.strategy: str | None`
- `SUBAGENT` Span 额外携带：`prismeval.turn`、`gen_ai.agent.name: str | None`、`prismeval.subagent_ref: str | None`
- `VERIFIER` Span 额外携带：`prismeval.primary_reward: float | None`、`prismeval.reward_valid: bool`、`prismeval.rewards: dict[str, float | int] | None`

#### 冷数据（`trace_payloads.jsonl` 每行结构）
每条带冷数据的 Span 对应 `trace_payloads.jsonl` 中的一行 JSON 对象（字段按 SpanType 填充）：
```json
{
  "schema_version": 1,
  "span_id": "<16-hex>",
  "span_type": "llm_call",
  "data": { ... }
}
```
各 `SpanType` 的 `data` 结构约定：
- `TRIAL`: `{"instruction": str | None, "output_summary": str | None, "error_message": str | None, "artifact_refs": dict[str, str], "patch_diff": str | None, "patch_truncated": bool}`（若 `patch.diff` 超过 `262144` 字节 UTF-8，按字符安全截断并置 `patch_truncated=True`，完整内容仍保留在 `artifact_refs["patch"]`）
- `TURN`: 默认不写冷 Payload（`payload_ref = None`），避免与子 `LLM_CALL` 重复存储
- `LLM_CALL`: `{"messages": list | None, "message": str | None, "reasoning": str | None, "tool_calls": list[dict]}`
- `TOOL_CALL`: `{"tool_call_id": str | None, "tool_name": str, "arguments": Any, "output": Any, "is_error": bool}`
- `COMPACT_EVENT`: `{"summary": str | None, "event": dict}`
- `SUBAGENT`: `{"subagent_ref": str | None, "input": Any, "output": Any, "event": dict}`
- `VERIFIER`: `{"rewards": dict | None, "primary_reward": float | None, "reward_valid": bool, "stdout": str | None, "stderr": str | None}`

#### 核心内部模型与辅助函数
```python
def make_trace_id(trial_id: UUID) -> str:
    return trial_id.hex


def make_span_id(trial_id: UUID, attempt: int, seq: int, logical_key: str) -> str: ...


def compute_cache_hit_rate(input_tokens: int, cache_read_tokens: int) -> float | None:
    """input_tokens == 0 -> None; 否则 clamp(cache_read_tokens / input_tokens, 0.0, 1.0) 保留 4 位小数。"""


class SpanRecord(BaseModel):
    trace_id: str = Field(min_length=32, max_length=32)
    span_id: str = Field(min_length=16, max_length=16)
    parent_span_id: str | None = Field(default=None, min_length=16, max_length=16)
    span_type: SpanType
    name: str = Field(min_length=1, max_length=256)
    status: SpanStatus = SpanStatus.OK
    model: str | None = Field(default=None, max_length=128)
    tool_name: str | None = Field(default=None, max_length=128)
    started_at: datetime
    ended_at: datetime | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
    attributes: dict[str, Any] = Field(default_factory=dict)
    cold_payload: dict[str, Any] | None = None  # 写入 trace_payloads.jsonl，绝不进 PG


class TraceIngestRequest(BaseModel):
    trial_id: UUID
    run_id: UUID
    attempt: int = Field(ge=1)
    artifact_prefix: str
    runner_type: RunnerType
    agent_name: str = ""
    agent_version: str = ""
    prompt: str | None = None
    started_at: datetime | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 0
    error_type: str | None = None
    error_message: str | None = None
    # 可选 Lease Fencing 校验参数（WorkerPool 传入，离线/独立调用可省略）
    lease_owner: str | None = None
    expected_status: TrialStatus | None = None


class TraceIngestResult(BaseModel):
    trial_id: UUID
    trace_id: str
    attempt: int
    source: Literal["atif", "events", "fallback"]
    span_count: int
    payload_count: int
    payload_key: str | None = None
```

---

### 3.3 多源解析优先级与适配器契约

#### 产物路径约定（`tracer` 内部常量，严禁 import `runner.artifacts`）
基于 `{artifact_prefix}/attempt_{attempt}/` 读取：
- `execution.json`（可选，提供 `duration_ms / exit_code / tokens / cost_usd / turn_count / output_summary / artifact_refs / verifier / error_type / error_message`）
- `atif.json`（优先轨迹源）
- `events.jsonl`（次优先轨迹源；与 `atif.json` 同时存在时可按需补充每轮 `latency_ms`）
- `verifier.json`（可选，构造 `VERIFIER` 子 Span）
- `patch.diff`（可选，填充至 `TRIAL` 根 Span 冷 Payload 与 `artifact_refs["patch"]`）
- 输出冷存储文件：`{artifact_prefix}/attempt_{attempt}/trace_payloads.jsonl`

#### 优先级与融合逻辑（`DefaultTraceIngestor`）
1. 尝试读取可选辅助产物：`execution.json`、`verifier.json`、`patch.diff`（仅在存在时读取；`execution.json` 或 `verifier.json` 存在但 JSON 损坏时抛 `TraceParseError`）。
2. 判断主轨迹源：
   - **分支 1（`atif.json` 存在）**：读取并校验 `atif.json`（非合法 JSON 对象或缺少合法 `steps` 列表抛 `TraceParseError`）；若同目录同时存在 `events.jsonl`，尽力读取其中的 `latency_ms` 映射（解析失败仅记 debug 日志不阻塞 ATIF 主路径）；调用 `parse_atif_to_spans(...)` 生成 Span 树。
   - **分支 2（无 `atif.json` 但 `events.jsonl` 存在）**：读取 `events.jsonl`（按行解析 JSON，若存在损坏 JSON 行抛 `TraceParseError`）；调用 `parse_events_to_spans(...)` 生成 Span 树。
   - **分支 3（两者均不存在，如 `oracle` / `nop` / `mock`）**：调用 `build_fallback_spans(...)` 生成最小合法树（`TRIAL` 根 Span + 如有 `verifier.json` 则追加 `VERIFIER` 子 Span）。
3. **Token 与 Cost 层级汇总不变量（防止重复计费）**：
   - `LLM_CALL` Span 持有单次推理的 `input_tokens / output_tokens / cache_read_tokens / cache_write_tokens / cost_usd`。
   - `SUBAGENT` Span 如独立携带 `usage`，记录其自身 tokens/cost。
   - `TURN` Span 汇总其直接子 `LLM_CALL` 的 tokens/cost 并写入 `prismeval.cache_hit_rate`。
   - `TRIAL` 根 Span 汇总全 Trial 总量（优先从所有 `LLM_CALL` + 独立 `SUBAGENT` 累加；若无 `LLM_CALL`，回退至 ATIF `final_metrics` / `execution.json` / `TraceIngestRequest` 汇总值）。
4. **缺失时间戳单调推算**：
   - 基准起点 `base_started_at`：优先取首个合法事件/Step 时间戳；若无则取 `request.started_at`（或由 `TraceWriter` 读取的 `Trial.started_at`），最后回退 `datetime.now(UTC)`。
   - 遇到缺失 `timestamp` 的 Step/Span：沿游标 `cursor` 单调推进（`started_at = cursor`，若存在 `latency_ms` 则 `ended_at = started_at + timedelta(milliseconds=latency_ms)`，否则 `ended_at = started_at`），始终保证 `ended_at >= started_at`；父 Span（`TURN` / `TRIAL`）的时间范围包裹所有子 Span（`min(child.started_at)` ~ `max(child.ended_at)`）。

#### `atif_adapter.py` 映射规则
- 输入：`atif: dict[str, Any]`（ATIF-v1.8 字典）、`context`、`verifier: dict | None`、`patch_diff: str | None`、`event_latencies: dict[int, int] | None`。
- 首条 `source == "user"` Step 的 `message` 作为 `TRIAL` 根 Span 冷 Payload 的 `instruction`（若缺失则回退 `request.prompt`）。
- 每个 `source == "agent"` Step：
  - 若 `llm_call_count == 0` 且无 `tool_calls`、`metrics` 或 `observation.results`（如 `TreeJCode` 的 `final` Step）：将 `message` 更新为 `TRIAL` 根 Span 的 `output_summary`。
  - 其余 `source == "agent"` Step：
    - 生成 1 个 `TURN` Span（挂在 `TRIAL` 下）；
    - 若 `llm_call_count` 非零或缺失，生成 1 个 `LLM_CALL` Span（挂在 `TURN` 下），映射 `model_name`、`metrics`（`prompt_tokens -> input_tokens`、`completion_tokens -> output_tokens`、`cached_tokens -> cache_read_tokens`、`cache_write_tokens / cache_creation_input_tokens -> cache_write_tokens`、`cost_usd -> cost_usd`）、`reasoning_content`、`message`、`tool_calls`。值为 0 的确定性调度保留该轮的工具和子代理 Span；
    - 对该 Step 的每个 `tool_call`（`tool_call_id`, `function_name`, `arguments`）：关联同一 Step `observation.results` 中 `source_call_id == tool_call_id` 的结果，生成 `TOOL_CALL` Span（挂在 `TURN` 下），根据 `observation_result.extra.is_error` 设置 `status = ERROR | OK`；
    - 若 `observation_result` 含有 `subagent_trajectory_ref`，为每个引用生成 `SUBAGENT` Span（挂在 `TURN` 下）。对 Harbor 的对象数组优先取 `trajectory_id`，其次取 `trajectory_path`。同时兼容单个字符串和字符串数组。
- 扩展事件（`atif.get("extra", {}).get("events")`）：
  - `type == "compact_event"` → 生成 `COMPACT_EVENT` Span（若含有效 `turn` 且对应 `TURN` 存在则挂在 `TURN` 下，否则挂在 `TRIAL` 下）；
  - `type == "subagent"` → 生成 `SUBAGENT` Span（同上挂接规则）。
- 若存在 `verifier` 字典：在 `TRIAL` 下追加 `VERIFIER` Span（`status = OK` 当 `reward_valid and (primary_reward or 0) > 0`；`status = ERROR` 当 `not reward_valid`；其余 `OK` 且在 `attributes` 记录精确 `primary_reward` 与 `reward_valid`）。

#### `event_adapter.py` 双格式兼容规范
单行事件自动识别两种格式并归一化为 `(event_type, turn, timestamp, payload)`：
1. **ProtocolRunner 信封格式**：存在 `event_type` 且 `isinstance(payload, dict)` → 直接使用；
2. **TreeJCode 平铺格式**：存在 `type` → `event_type = record["type"]`、`turn = record.get("turn", current_turn)`、`timestamp = record.get("timestamp")`、`payload = record`。

支持事件映射：
- `turn_start`：创建/记录对应 `TURN` 的 `started_at` 与第 1 轮 `messages`（挂到该轮首个 `LLM_CALL` 冷 Payload 的 `messages` 字段）。
- `llm_response`：在对应 `TURN` 下创建 `LLM_CALL` Span；同时兼容 OpenAI `tool_calls`（`{"id", "function": {"name", "arguments": "<json str>"}}`）与 TreeJCode `tool_calls`（`{"id", "name", "arguments": {...}}`），安全解析 JSON 字符串参数（解析失败时保留原始字符串不崩溃）。
- `tool_result`：关联同轮同 `tool_call_id` 的 `tool_call` 参数，在对应 `TURN` 下创建 `TOOL_CALL` Span（携带 `latency_ms`、`is_error`、`arguments`、`output/content`）；若存在未收到 `tool_result` 的孤立 `tool_call`（如执行中断），也补建 `TOOL_CALL` Span 并标记 `status = UNSET`（若 Trial 出错则 `ERROR`）。
- `compact_event` → `COMPACT_EVENT` Span。
- `subagent` → `SUBAGENT` Span。
- `final` → 更新 `TRIAL` 根 Span 的 `output_summary` / `metadata` / 终态 usage 兜底。
- 未知自定义事件类型：忽略或记 debug 日志，不抛异常（保持对未来 TreeJCode 扩展事件的向前兼容）。

---

### 3.4 冷热写入与查询接口契约

#### `TraceWriter`（`src/prismeval/tracer/writer.py`）
```python
class TraceWriter:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        artifact_store: ArtifactStore,
    ) -> None: ...

    async def write_trace(
        self,
        *,
        trial_id: UUID,
        attempt: int,
        artifact_prefix: str,
        spans: Sequence[SpanRecord],
        lease_owner: str | None = None,
        expected_status: TrialStatus | None = None,
    ) -> tuple[int, str | None]:
        """原子写冷数据 trace_payloads.jsonl 并事务性替换 PG trace_spans。

        返回 (payload_count, payload_key)。
        当 lease_owner 或 expected_status 非空时，先在事务内 FOR UPDATE 校验 Trial 租约：
        Trial.id == trial_id
        AND Trial.lease_owner == lease_owner
        AND Trial.attempt == attempt
        AND Trial.status == expected_status
        AND Trial.lease_expires_at > func.now()
        AND Trial.lease_expires_at > func.clock_timestamp()
        不满足立即抛出 LeaseLostError 并回滚，不修改任何既有 trace_spans。
        """
```

#### `TraceIngestor` Protocol（`src/prismeval/tracer/ingestor.py`）
```python
class TraceIngestor(Protocol):
    async def ingest(self, request: TraceIngestRequest) -> TraceIngestResult: ...


class NoopTraceIngestor:
    async def ingest(self, request: TraceIngestRequest) -> TraceIngestResult: ...


class DefaultTraceIngestor:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        artifact_store: ArtifactStore,
    ) -> None: ...

    async def ingest(self, request: TraceIngestRequest) -> TraceIngestResult: ...
```

#### `TraceQueryService`（`src/prismeval/tracer/query.py`）
```python
class TraceQueryService:
    def __init__(
        self,
        session: AsyncSession,
        artifact_store: ArtifactStore,
    ) -> None: ...

    async def get_trial_trace(
        self,
        trial_id: UUID,
        *,
        view: Literal["tree", "flat"] = "tree",
        span_type: SpanType | None = None,
    ) -> TraceTree: ...

    async def get_span_payload(
        self,
        trial_id: UUID,
        span_id: str,
    ) -> SpanPayloadResult: ...
```
- **树组装与摘要不变量**：
  - `trial_id` 不存在 → 抛 `NotFoundError`。
  - `TraceSummary` 始终基于该 Trial **全量 Spans** 计算（不受 `span_type` 过滤参数影响）：
    - `total_spans`, `turn_count`, `llm_call_count`, `tool_call_count`, `compact_event_count`, `subagent_count`, `verifier_count`, `error_span_count`
    - `duration_ms`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cache_hit_rate`, `cost_usd`：从根 `TRIAL` Span 读取（若历史/手工数据无 `TRIAL` 根 Span，则仅累加 `LLM_CALL` + `SUBAGENT` 叶子节点，**严禁跨父子节点重复累加**）。
  - 排序：全量 Spans 按 `(started_at, int(attributes.get("prismeval.seq", 0)), span_id)` 升序排列；`view="tree"` 还原嵌套 `children`，遇到孤儿/成环防御性挂回根列表，不丢节点、不死循环。
  - 当 `span_type` 非空且 `view="tree"` 时，仅保留匹配节点（或改为返回匹配节点的扁平化根列表；规范建议：**`span_type` 过滤配合 `view="flat"` 返回扁平匹配项，配合 `view="tree"` 时同样仅返回匹配节点的平坦列表（`children=[]`）或保留祖先路径** — 为保持清晰一致，约定：`span_type` 过滤时返回匹配的 Span 列表，避免误导性虚构父子层级）。
  - `get_span_payload(trial_id, span_id)`：
    - 校验 Trial 与 `(trial_id, span_id)` 存在，否则抛 `NotFoundError`。
    - 若 `span.payload_ref is None`：返回 `SpanPayloadResult(trial_id=trial_id, span_id=span_id, span_type=span.span_type, payload_ref=None, payload=None)`。
    - 否则调用 `await self._artifact_store.read_jsonl_line(span.payload_ref)` 读取对应行，返回其中的 `data` 字段作为 `payload`（若行本身不含 `data` 包装则原样返回对象）。

---

### 3.5 HTTP API 契约（`src/prismeval/api/routers/trials.py` & `schemas/trace.py`）

1. **`GET /api/v1/trials/{trial_id}`**
   - Response `200`: 既有 `TrialResponse`
   - Error: `404`（Trial 不存在）

2. **`GET /api/v1/trials/{trial_id}/trace`**
   - Query Params:
     - `view: Literal["tree", "flat"] = "tree"`
     - `span_type: SpanType | None = None`
   - Response `200` (`TrialTraceResponse`):
     ```json
     {
       "trial_id": "uuid",
       "trace_id": "32-hex",
       "view": "tree",
       "summary": {
         "total_spans": 6,
         "turn_count": 2,
         "llm_call_count": 2,
         "tool_call_count": 1,
         "compact_event_count": 0,
         "subagent_count": 0,
         "verifier_count": 1,
         "error_span_count": 0,
         "duration_ms": 1420,
         "input_tokens": 300,
         "output_tokens": 90,
         "cache_read_tokens": 120,
         "cache_write_tokens": 0,
         "cache_hit_rate": 0.4,
         "cost_usd": "0.002500"
       },
       "spans": [
         {
           "id": "uuid",
           "trial_id": "uuid",
           "trace_id": "32-hex",
           "span_id": "16-hex",
           "parent_span_id": null,
           "span_type": "trial",
           "name": "trial treejcode",
           "status": "ok",
           "model": null,
           "tool_name": null,
           "started_at": "2026-12-11T12:00:00Z",
           "ended_at": "2026-12-11T12:00:01.420000Z",
           "latency_ms": 1420,
           "input_tokens": 300,
           "output_tokens": 90,
           "cache_read_tokens": 120,
           "cache_write_tokens": 0,
           "cost_usd": "0.002500",
           "attributes": { "...": "..." },
           "has_payload": true,
           "payload_ref": "runs/.../attempt_1/trace_payloads.jsonl#L1",
           "children": [ ... ]
         }
       ]
     }
     ```
   - Error: `404`（Trial 不存在）；Trial 存在但尚未生成 Span 时返回 `200`（`trace_id = trial_id.hex`, `spans = []`, 全 0 `summary`）。

3. **`GET /api/v1/trials/{trial_id}/spans/{span_id}/payload`**
   - Response `200` (`SpanPayloadResponse`):
     ```json
     {
       "trial_id": "uuid",
       "span_id": "16-hex",
       "span_type": "tool_call",
       "payload_ref": "runs/.../attempt_1/trace_payloads.jsonl#L4",
       "payload": {
         "tool_call_id": "call_1",
         "tool_name": "bash",
         "arguments": {"cmd": "pytest"},
         "output": "1 passed in 0.12s",
         "is_error": false
       }
     }
     ```
   - 若该 Span 无冷 Payload（`payload_ref is None`）：返回 `200`，`payload_ref: null`, `payload: null`。
   - Error: `404`（Trial 不存在、Span 不存在、或 `payload_ref` 对应的冷存储文件/行缺失）。

---

### 3.6 `WorkerPool` 集成契约（`src/prismeval/scheduler/worker.py`）

- `__init__` 新增可选参数：`trace_ingestor: TraceIngestor | None = None`（默认 `NoopTraceIngestor()`）。
- **正常路径（`GRADING` 阶段，在 `_grade()` 之前）**：
  1. `RUNNING → GRADING` 成功后，调用 `await state.perform(self._ingest_trace(claimed, status=TrialStatus.GRADING, result=result))`（传入 `lease_owner=self.worker_id`、`expected_status=TrialStatus.GRADING`）。
  2. 若 `LeaseLostError`：交由外层 `except LeaseLostError` 立即终止，绝不污染数据库。
  3. 若 `TraceParseError`（产物 JSON 损坏）：走外层 `except Exception` 令 Trial 进入 `FAILED`（`error_type="TraceParseError"`）。
- **失败/超时终态路径（best-effort）**：
  - 仅在 `state.status == TrialStatus.RUNNING`、未丢租约且未取消、且即将流转到终态 `TrialStatus.TIMEOUT` 或 `TrialStatus.FAILED`（含重试耗尽的 `RetryableExecutionError`）时，在 `await self._transition(...)` **之前**调用 `_ingest_trace_best_effort(state, error=exc)`：
    - 使用短超时（例如 `min(10, claimed.timeout_seconds)` 秒），传入 `lease_owner=self.worker_id`、`expected_status=TrialStatus.RUNNING`；
    - 遇到 `LeaseLostError` 直接向上传播（租约已失，中止终态写入）；
    - 遇到其他异常（如部分产物缺失/截断损坏）仅记录 warning，**绝不掩盖原始执行异常或阻塞终态流转**。
- `cli.py`：在 `_run_worker` 中创建共享的 `session_factory` 与 `artifact_store`，向 `WorkerPool` 传入 `trace_ingestor=DefaultTraceIngestor(session_factory, artifact_store)`。

---

## 4. 关键边界条件与不变量

1. **严格分层与导入隔离（AST 测试强制守护）**：
   - `src/prismeval/tracer/` 仅可依赖 `config / errors / db / storage / tracer`，严禁出现 `prismeval.runner`、`prismeval.scheduler`、`prismeval.grader`、`prismeval.api`、`prismeval.analytics` 或 `harbor`。
   - 全仓仍仅允许 `runner/harbor_runner.py` 与 `runner/treejcode_agent.py` 导入 `harbor`。
2. **冷热存储彻底分离**：
   - `trace_spans.attributes` 中**严禁**写入完整 Prompt/Instruction、Assistant 全文、Tool stdout/stderr、Verifier 日志或 Git Patch；大文本必须落入 `trace_payloads.jsonl` 并通过 `payload_ref` 懒加载。
   - `tracer/` 与 `api/` 严禁直接 `open()` 读写 `artifact_dir`，所有冷数据读写必须经 `ArtifactStore`。
3. **原子冷写与事务性 Fencing 落库**：
   - `trace_payloads.jsonl` 按 `attempt_{attempt}` 隔离并通过 `put_bytes` 一次性原子写入，避免多次 `append_jsonl` 在并发或重试时导致行号错位；
   - 带 Fencing 的 PG 写入在 `FOR UPDATE` 行锁下校验 `lease_owner + attempt + status + lease_expires_at > clock_timestamp()`，确保僵尸 Worker 永远无法覆盖新 attempt 的 Trace；
   - 合法重入（如 `attempt=2` 替换旧 `attempt=1`）在同一 PG 事务内先删后插，绝不残留旧 attempt Span 或触发 `uq_trace_spans_trial_id_span_id` 冲突。
4. **Token 统计零重复计费**：
   - `TraceSummary` 严格以根 `TRIAL` Span（或无根时的叶子调用节点）为口径，绝不把 `TRIAL` + `TURN` + `LLM_CALL` 三层叠加。
5. **全异步 I/O 与时间安全**：
   - `app.py` 构造 `LocalArtifactStore` 使用 `asyncio.to_thread`；DB 与冷存储读写全异步；所有时间戳统一带 UTC 时区（`datetime.now(UTC)`）并满足 `ended_at >= started_at`。

---

## 5. 验收标准（必须可自动验证）

交付前必须按顺序执行并通过以下全部命令：

```bash
# 1. 代码风格与静态检查
uv run ruff check .
uv run ruff format --check .

# 2. 纯单元测试（含 AST 架构边界检查、Schema/Adapter/Tree 单测，零外部依赖）
uv run pytest tests/unit -v

# 3. 启动本地 PG + Redis 并确认数据库迁移最新（无新增未应用迁移）
docker compose up -d
uv run alembic upgrade head

# 4. 运行 Day 4 轨迹与 API 集成测试
uv run pytest tests/integration/test_tracer_and_api.py -v

# 5. 运行全部非 Docker 集成测试（确保 Day 1–Day 3 零回归）
uv run pytest tests/integration -m "not docker" -v
```

核心测试覆盖验收点（必须在对应测试文件中落地）：
- `tests/unit/test_architecture_boundaries.py`：
  - 新增全部 `src/prismeval/tracer/*.py` 后静态扫描零违规。
- `tests/unit/test_tracer_schema_and_adapters.py`：
  - 验证 `trace_id`（32-hex）、确定性 `span_id`（16-hex）、`compute_cache_hit_rate` 边界（0 输入返回 `None`、正常比值、异常超 100% clamp 到 `1.0`）、长 `name/model/tool_name` 截断与 `cost_usd` 6 位小数归一化。
  - 验证 `atif_adapter`：多轮 ATIF-v1.8（`user` + 多步 `agent` + `tool_calls` + `observation.results` 匹配 + `is_error=True` + `reasoning_content` + `metrics` + `extra.events` 中 `compact_event`/`subagent` + `subagent_trajectory_ref` + `verifier.json` + `patch.diff` 截断标志 + 缺失 timestamp 单调推算）。
  - 验证 `event_adapter`：同时覆盖 ProtocolRunner 信封格式（含 OpenAI `function.arguments` 合法与非法 JSON 字符串）与 TreeJCode 平铺格式（含 `compact_event` / `subagent`）。
  - 验证兜底树：无 `atif.json` 且无 `events.jsonl` 时，分别测试「仅有 `execution.json` + `verifier.json`」与「完全无产物」均生成合法根 `TRIAL`（+ `VERIFIER`）树。
  - 验证损坏 JSON（非法 `atif.json` 或损坏行 `events.jsonl`）抛出 `TraceParseError`。
- `tests/unit/test_tracer_query_tree.py`：
  - 验证嵌套树组装、`prismeval.seq` 同时间戳确定性排序、孤儿节点防御不丢数据、`TraceSummary` 无父子重复计费（验证 `summary.input_tokens == sum(llm_call.input_tokens)` 而非 `trial + turn + llm_call`）、热属性无大段正文泄露。
- `tests/integration/test_tracer_and_api.py`：
  - **ATIF 完整冷热链路 + API 验收**：写入含大段 Prompt / Tool Output / Verifier 日志 / `patch.diff` / `compact_event` 的产物，入库后验证：
    - `GET /api/v1/trials/{trial_id}` 返回 `200`；
    - `GET /api/v1/trials/{trial_id}/trace` 返回完整嵌套树、`cache_hit_rate` 与聚合 `summary` 正确，且响应 JSON 中不含冷数据正文；
    - `GET /api/v1/trials/{trial_id}/trace?view=flat&span_type=tool_call` 精确过滤；
    - `GET /api/v1/trials/{trial_id}/spans/{span_id}/payload` 按需懒加载出完整 Prompt / Tool Output / Verifier 日志 / Patch；无冷 Payload 的 `TURN` Span 返回 `200` 且 `payload is None`；不存在的 Trial/Span 返回 `404`。
  - **幂等重入与 Lease Fencing 防僵尸写**：
    - `attempt=1` 入库后以 `attempt=2` 覆写，断言数据库仅保留 `attempt=2` Spans；
    - 僵尸 Worker（`lease_owner` 不匹配、旧 `attempt` 或租约已过期）带 Fencing 写入，断言抛 `LeaseLostError` 且数据库既有 `attempt=2` Spans 未被篡改。
  - **`WorkerPool` 端到端集成**：
    - `ProtocolRunner`（`httpx.MockTransport` 多轮工具调用）经 `WorkerPool` 跑至 `SUCCEEDED`，自动落库完整 Trace 树且 API 可查树并懒加载每个 `LLM_CALL` / `TOOL_CALL` Payload；
    - 执行期抛 `FatalExecutionError`（已落盘部分 `events.jsonl`）→ Trial 进 `FAILED` 且 best-effort 入库的部分 Trace 可通过 API 查到；
    - `GRADING` 期遇损坏 `atif.json` → Trial 进 `FAILED` 且 `error_type == "TraceParseError"`；
    - `MockRunner` 跑至 `SUCCEEDED` → 自动落库最小 `TRIAL` 根 Span，API 正常返回。
