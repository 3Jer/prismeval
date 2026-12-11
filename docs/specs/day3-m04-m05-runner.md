# Task Spec: Day 3 - [M04–M05] HarborRunner、TreeJCodeHarborAgent 与 ProtocolRunner

> 执行前请先阅读仓库根目录 [AGENTS.md](../../AGENTS.md)、[ARCHITECTURE.md](../../ARCHITECTURE.md) 与 [harbor-audit.md](../harbor-audit.md)。

---

## 1. 目标与边界

### 本次做什么
- [ ] **L3 统一冷存储产物契约（`runner/artifacts.py`）**：定义 Day 3 产出并供 Day 4（Tracer）与 Day 5（Grader）直接消费的标准产物路径与 Pydantic Schema（`execution.json`、`atif.json`、`verifier.json`、`patch.diff`、`events.jsonl`、`harbor_result.json`、`harbor_runtime.json`），严格不引入 `harbor`、`db` 或 `scheduler` 依赖。
- [ ] **Harbor 单 Trial 执行适配器（`runner/harbor_runner.py`）**：
  - 实现 `AgentRunner` Protocol（`requires_sandbox = True`），通过 Harbor `0.28.0` 官方单 Trial 接口 `await Trial.create(config, trial_id=...)` + `await trial.run()` 驱动单个 Docker 沙箱 Trial，绝不把并发调度交给 Harbor `Job`。
  - 通过 Harbor 任务接口预检已解析的任务，在 `Trial.create()` 前拒绝多步任务和需要 Harbor 同步启动内核探测容器的网络策略。
  - 使用确定性 `trial_name = f"pe-{trial_id.hex[:16]}-a{attempt}"` 与 `TrialEvent.AGENT_END` Hook 采集容器工作区 `git diff HEAD` 补丁。
  - 将 ATIF 轨迹（`trajectory.json`）、Verifier Reward 与日志、Git Diff、Harbor `TrialResult` 与统一 `execution.json` 经 `ArtifactStore` 归档，清理本地临时工作目录。
  - 将 `TrialResult.exception_info` 精准映射为 `ExecutionTimeoutError` / `RetryableExecutionError` / `FatalExecutionError`。
  - 实现**跨进程无状态 Attempt 级精确清场** `cleanup(trial_id, artifact_prefix, *, attempt=None)`：Worker 与 Reaper 显式传入已知 `attempt`，清理 `pe-{trial_id.hex[:16]}-a{attempt}__env` 与独立 verifier 的 `pe-{trial_id.hex[:16]}-a{attempt}__verifier__*` 对应容器、网络及单 attempt 临时目录（带完整 `__` 分隔符，绝不误杀 `a10` 或并发新 attempt）；仅当 `attempt is None` 时按 `pe-{trial_id.hex[:16]}-` 前缀兜底清扫整 Trial。
- [ ] **TreeJCode 标准 Harbor Agent 适配器（`runner/treejcode_agent.py`）**：
  - 继承 `harbor.agents.base.BaseAgent`，使用 Harbor `0.28.0` 规范声明 `capabilities = AgentCapabilities(atif=True)`（禁止使用已废弃的 `SUPPORTS_ATIF`）。
  - 按标准 headless CLI 协议（`prompt.txt` 输入 + `events.jsonl` 结构化事件流输出，支持通过 `upload_cli_path` / `install_script` / `command_template` 灵活接入未来真实 TreeJCode CLI）驱动容器内执行。
  - 将 TreeJCode JSONL 事件流转换为合法的 `ATIF-v1.8` `trajectory.json`（经 `harbor.models.trajectories.Trajectory` 校验），并回填 `AgentContext`（Token 与成本汇总）。
- [ ] **通用协议多轮工具 Runner（`runner/protocol_runner.py`，模式 A：`openai_chat`）**：
  - 实现 `AgentRunner` Protocol（`requires_sandbox = False`），基于 `httpx.AsyncClient` 驱动任意 OpenAI-compatible `/chat/completions` 多轮 `tool_calls` 循环（带 `max_turns` 防死循环上限与 HTTP 错误重试/致命分类）。
  - 支持 3 类工具后端：静态/规则本地工具桩、HTTP Webhook 工具、轻量 **MCP-over-HTTP**（JSON-RPC 2.0 `tools/list` + `tools/call`，不引入重型 SDK 依赖）。
  - 每轮 LLM 调用与 Tool 执行均通过 `artifact_store.append_jsonl` 写入 `{artifact_prefix}/attempt_{attempt}/events.jsonl`，结束写入 `execution.json`。
- [ ] **配置与 Worker CLI 注册**：
  - `config.py` 新增 `harbor_work_dir`（Harbor 临时执行目录，与 `artifact_dir` 隔离）。
  - `cli.py` 在 `RunnerRegistry` 中注册 `"mock"`、`"harbor"`、`"protocol"` 三个 Runner。
  - `pyproject.toml` 注册 `docker` pytest marker（区分纯单测、PG/Redis 集成测试与真实 Docker 容器集成测试）。
- [ ] **内置 3 道轻量 Harbor 编码验收题（`benchmarks/smoke/`）**：
  - 标准 Harbor `0.28.0`（`schema_version = "1.4"`）任务结构，基于轻量 `python:3.12-slim` + `git` 初始化仓库，带 `solution/solve.sh` 与 `tests/test.sh`（写 `/logs/verifier/reward.txt`）。
- [ ] **完整单元、架构边界检查与真实 Docker 并发集成测试**：
  - 静态 AST 测试强制守护六层单向依赖与 Harbor 导入隔离边界。
  - 纯单测零 Docker / 零外网覆盖 `HarborRunner`、`TreeJCodeHarborAgent`、`ProtocolRunner`（含多轮工具循环与 MCP JSON-RPC 模拟传输层）。
  - 真实 Docker + Harbor + `WorkerPool` 并发集成测试（`sandbox_concurrency=2`）：一键并发跑通 3 道 `benchmarks/smoke/` 题（覆盖 `oracle`、`nop` 与 `TreeJCodeHarborAgent`），回收 ATIF、verifier reward 与 `patch.diff`，验证超时/清场后零残留容器。

### 明确不做什么（严禁越界）
- **不改数据库表结构**：不新增 Alembic 迁移，不修改 `db/models.py`、`db/enums.py` 与既有 API 路由。
- **不修改 `scheduler/` 核心状态机、锁序与 Reaper 调度流程**：仅允许向后兼容地为 `AgentRunner.cleanup` 增加可选关键字参数 `attempt: int | None = None`，并在 `WorkerPool._cleanup` / `_cleanup_reclaimed` 两处透传已知 `attempt`，确保 Day 2 既有调用方与调度测试零破坏。
- **不实现 Tracer / OTel Span 入库**：不写 `src/prismeval/tracer/` 下的 ATIF/Event → `trace_spans` 落库逻辑（留给 Day 4，本阶段只把原始 ATIF 与 `events.jsonl` 规范写入 `ArtifactStore`）。
- **不实现多维 Grader 与归因**：不写 `src/prismeval/grader/` 下的 `outcome/trajectory/safety/llm_judge` 与 `grade_results` 入库（留给 Day 5，本阶段只把 Harbor verifier reward 落盘到 `verifier.json` 与 `execution.json`）。
- **不支持多步 Harbor 任务（`[[steps]]` / `MultiStepTrial`）**：Day 3 仅执行单步 Harbor 任务（`SingleStepTrial`）；遇多步任务（`task.has_steps` 为真或返回 `MultiStepTrial`）必须在启动容器前显式抛出 `FatalExecutionError` 拒绝执行。
- **不实现 `ProtocolRunner` 的外部独立 `http_agent` 模式**：Day 3 聚焦模式 A（`openai_chat` 多轮 Tool Loop + 轻量 MCP HTTP）。
- **不实现真实 TreeJCode 本体、前端 `web/` 与 `analytics/`**，也不引入除已锁定的 `harbor` 之外的新重型第三方依赖。

---

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：

### 工程配置与基础入口（修改）
- `pyproject.toml`（在 `[tool.pytest.ini_options].markers` 新增 `docker: requires Docker daemon and Harbor container execution`）
- `src/prismeval/config.py`（新增 `harbor_work_dir: Path = Path("/tmp/prismeval-harbor")`）
- `src/prismeval/cli.py`（在 `RunnerRegistry` 注册 `"harbor": HarborRunner(settings=settings)` 与 `"protocol": ProtocolRunner(settings=settings)`）

### L2 / L3 协议兼容微调（修改）
- `src/prismeval/runner/base.py`（`AgentRunner.cleanup` 向后兼容新增可选关键字参数 `*, attempt: int | None = None`）
- `src/prismeval/runner/mock_runner.py`（同步 `cleanup(..., *, attempt: int | None = None)` 签名）
- `src/prismeval/scheduler/worker.py`（仅在 `_cleanup` 与 `_cleanup_reclaimed` 两处透传 `attempt=state.claimed.attempt` 与 `attempt=reclaimed.attempt`，不改任何状态机/锁序逻辑）

### L3 执行适配核心（新增 / 修改）
- `src/prismeval/runner/__init__.py`（导出稳定接口，**严禁**在 `__init__.py` 中 `import harbor`）
- `src/prismeval/runner/artifacts.py`（新增：L3 标准产物路径生成器与 Pydantic Schema）
- `src/prismeval/runner/harbor_runner.py`（新增：唯一允许 `import harbor` 的 Runner 实现）
- `src/prismeval/runner/treejcode_agent.py`（新增：唯一允许 `import harbor` 的自定义 `BaseAgent` 实现）
- `src/prismeval/runner/protocol_runner.py`（新增：模式 A `openai_chat` 多轮工具 + 轻量 MCP HTTP Runner）

### 轻量验收题集（新增）
- `benchmarks/smoke/fix-calculator/`（`task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh`）
- `benchmarks/smoke/json-normalizer/`（`task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh`）
- `benchmarks/smoke/log-parser/`（`task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh`）

### 测试文件（新增 / 修改）
- `tests/unit/test_config_and_enums.py`（补充 `harbor_work_dir` 默认值断言）
- `tests/unit/test_architecture_boundaries.py`（新增：AST 静态检查 Harbor 隔离边界与六层单向依赖）
- `tests/unit/test_harbor_runner.py`（新增：零 Docker 单测，注入 fake trial factory / cleaner 验证配置解析、产物落盘、异常映射、Token 汇总与清场）
- `tests/unit/test_treejcode_agent.py`（新增：零 Docker 单测，验证 `BaseAgent` 能力声明、CLI 调用、JSONL → ATIF-v1.8 转换与 `AgentContext` 回填）
- `tests/unit/test_protocol_runner.py`（新增：零外网单测，基于 `httpx.MockTransport` 验证多轮 `tool_calls`、静态工具、HTTP Webhook 工具、MCP JSON-RPC `tools/list` + `tools/call`、`max_turns` 截断、429/5xx 重试错误与 401 致命错误、JSONL 事件流归档）
- `tests/integration/test_harbor_docker_e2e.py`（新增：`@pytest.mark.integration` + `@pytest.mark.docker`，真实 Docker + Harbor + `WorkerPool` 并发跑通 3 道 `benchmarks/smoke/` 题并验证零残留容器）

---

## 3. 数据模型 / 接口契约

### 3.1 配置更新（`src/prismeval/config.py`）
在 `Settings` 中新增：
- `harbor_work_dir: Path = Path("/tmp/prismeval-harbor")`：Harbor 运行单个 Trial 时的本地临时目录根路径（必须独立于 `artifact_dir`，单 Trial 结束后由 `HarborRunner` 清理）。

---

### 3.2 L3 统一冷存储产物契约（`src/prismeval/runner/artifacts.py`）

> 所有大对象（ATIF 轨迹、Verifier 日志、Git Patch、事件流）必须通过 `ArtifactStore` 写入，严禁绕过 `ArtifactStore` 直接读写 `artifact_dir`。

#### 标准化 Key 约定（基于 `artifact_prefix = f"runs/{run_id}/trials/{trial_id}"`）
提供纯函数辅助器 `AttemptArtifactKeys.for_attempt(artifact_prefix: str, attempt: int)`，生成：
- `execution_json`: `f"{artifact_prefix}/attempt_{attempt}/execution.json"`
- `atif_json`: `f"{artifact_prefix}/attempt_{attempt}/atif.json"`
- `verifier_json`: `f"{artifact_prefix}/attempt_{attempt}/verifier.json"`
- `patch_diff`: `f"{artifact_prefix}/attempt_{attempt}/patch.diff"`
- `events_jsonl`: `f"{artifact_prefix}/attempt_{attempt}/events.jsonl"`
- `harbor_result_json`: `f"{artifact_prefix}/attempt_{attempt}/harbor_result.json"`
- `harbor_runtime_json`: `f"{artifact_prefix}/attempt_{attempt}/harbor_runtime.json"`（按 attempt 隔离记录 `trial_name` / `compose_project` / `work_dir`，避免新旧 attempt 并发覆盖）

#### 核心 Schema（Pydantic v2）
```python
class VerifierArtifact(BaseModel):
    rewards: dict[str, float | int] | None = None
    primary_reward: float | None = None  # 优先取 rewards["reward"]，否则取首个数值
    reward_valid: bool = False
    stdout: str | None = None
    stderr: str | None = None


class ExecutionArtifact(BaseModel):
    schema_version: Literal[1] = 1
    runner_type: Literal["harbor", "protocol"]
    run_id: UUID
    trial_id: UUID
    attempt: int
    exit_code: int
    duration_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 0
    output_summary: str | None = None
    artifact_refs: dict[str, str] = Field(default_factory=dict)
    # artifact_refs 键约定: "atif", "verifier", "patch", "events", "harbor_result"
    verifier: VerifierArtifact | None = None
    error_type: str | None = None
    error_message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunnerEventRecord(BaseModel):
    schema_version: Literal[1] = 1
    seq: int = Field(ge=1)
    event_type: str  # "turn_start" | "llm_response" | "tool_result" | "final" | ...
    timestamp: datetime
    turn: int = Field(default=1, ge=0)
    payload: dict[str, Any] = Field(default_factory=dict)
```

---

### 3.3 `HarborRunner` 契约（`src/prismeval/runner/harbor_runner.py`）

#### 配置解析规则
从 `request.agent_config.get("harbor", {})`（Agent 级默认）与 `request.input_payload.get("harbor", {})`（Case 级覆盖，但**仅允许** Case 侧覆盖任务定位与任务环境字段，禁止 Case 侧覆盖 `agent_env` 敏感凭据或 `agent_import_path`）组装：

```python
class HarborTaskSpec(BaseModel):
    task_path: str | None = None  # 纯本地任务时为宿主机目录；配合 git_url 时为远端仓库内相对路径
    task_name: str | None = None  # Harbor package 名称，如 "org/name"
    task_ref: str | None = None  # 可选 tag / revision（仅配合 task_name）
    git_url: str | None = None  # Git 远端仓库 URL（须配合仓库内 task_path）
    git_commit_id: str | None = None  # 可选 commit SHA（仅配合 git_url）


class HarborAgentSpec(BaseModel):
    agent_name: str | None = None  # 如 "oracle" | "nop" | "treejcode" | Harbor 内置名
    agent_import_path: str | None = None  # 自定义 BaseAgent 的 "module:Class"
    model_name: str | None = None
    base_url: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    kwargs: dict[str, Any] = Field(default_factory=dict)
    override_timeout_sec: float | None = None
    override_setup_timeout_sec: float | None = None


class HarborEnvironmentSpec(BaseModel):
    force_build: bool = False
    delete: bool = True
    override_cpus: int | float | None = None
    override_memory_mb: int | None = None
    override_storage_mb: int | None = None
    env: dict[str, str] = Field(default_factory=dict)


class HarborVerifierSpec(BaseModel):
    disable: bool = False
    override_timeout_sec: float | None = None
    env: dict[str, str] = Field(default_factory=dict)
```

- **TreeJCode 自动路由约定**：若 `agent_import_path` 为空且 `(agent_name or request.agent_name).lower() == "treejcode"`，自动映射到 `TrialAgentConfig(import_path="prismeval.runner.treejcode_agent:TreeJCodeHarborAgent", ...)`，并默认注入 `agent_version=request.agent_version`（若 `kwargs` 未显式指定）。
- **TreeJCode 端点配置**：Day 3 的 TreeJCode adapter 未声明 Harbor `MODEL_CONNECTION`。使用该 adapter 时若配置 `base_url`，在创建 Trial 前抛出 `FatalExecutionError`。
- **Task 来源校验规则**（对齐 Harbor `0.28.0` `TaskConfig` 语义，违规立即抛 `FatalExecutionError`）：
  1. **纯本地任务**（`task_path` 非空且 `git_url` 为空、`task_name` 为空）：校验宿主机 `Path(task_path).exists()` 且为目录，不存在抛 `FatalExecutionError`。
  2. **Git 远端任务**（`git_url` 非空且 `task_path` 非空、`task_name` 为空）：`task_path` 表示远端仓库内的任务目录路径（须非空且非绝对路径），**不在本机校验路径是否存在**，原样交由 Harbor `TaskConfig(path=Path(task_path), git_url=git_url, git_commit_id=git_commit_id)` 下载解析。
  3. **Package 任务**（`task_name` 非空、`task_path` 与 `git_url` 均为空）：交由 Harbor `TaskConfig(name=task_name, ref=task_ref)` 解析。
  4. 其他非法组合（`task_path` 与 `task_name` 同为空或同为非空、`git_url` 缺少 `task_path`、`git_commit_id` 缺少 `git_url`、`task_ref` 缺少 `task_name`）均立即抛 `FatalExecutionError`。

#### 类签名与核心行为
```python
class HarborRunner:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        work_dir: Path | None = None,
        trial_factory: Callable[[TrialConfig, UUID], Awaitable[Any]] | None = None,
        docker_cleaner: Callable[[Callable[[str], bool]], Awaitable[None]] | None = None,
        capture_git_diff: bool = True,
    ) -> None: ...

    @property
    def requires_sandbox(self) -> bool:
        return True

    async def run(
        self,
        request: TrialExecutionRequest,
        artifact_store: ArtifactStore,
    ) -> RunnerResult: ...

    async def cleanup(
        self,
        trial_id: UUID,
        artifact_prefix: str,
        *,
        attempt: int | None = None,
    ) -> None: ...
```

#### 单 Trial 编排流程
1. 构造确定性标识：
   - `trial_name = f"pe-{request.trial_id.hex[:16]}-a{request.attempt}"`
   - `compose_project = f"{trial_name}__env"`（与 Harbor `0.28.0` `_sanitize_docker_compose_project_name(f"{trial_name}__env")` 完全一致，因仅含小写字母、数字、`-`、`_`）
   - 临时目录 `trial_work_root = self._work_dir / trial_name`，提前 `mkdir(parents=True, exist_ok=True)`（通过 `asyncio.to_thread`）。
   - 先通过 `artifact_store.put_json(keys.harbor_runtime_json, {...})` 写入运行态元数据。
2. 构建 `TrialConfig`：
   - `trials_dir=trial_work_root`，`trial_name=trial_name`
   - `environment=TrialEnvironmentConfig(type=EnvironmentType.DOCKER, delete=env_spec.delete, ...)`
   - 若 `agent_spec.override_timeout_sec` 未显式指定，则设为 `float(request.timeout_seconds)`，作为 Harbor Agent 阶段的时长上限。Worker 从限流与沙箱排队前开始计总时长，总时限可先于 Harbor 阶段时限触发。
3. 预检并创建 Trial：`trial = await self._trial_factory(config, request.trial_id)`。默认工厂通过 Harbor 的任务解析接口定位本地、Git 或 Package 任务，检查已解析版本，再以该版本调用 `await Trial.create(config, trial_id=trial_id)`。
   - 任务含 `[[steps]]` 时，在 `Trial.create()` 前抛出 `FatalExecutionError("Multi-step Harbor tasks are not supported")`。若注入的工厂仍返回 `task.has_steps` 或 `MultiStepTrial`，关闭已打开的日志句柄并拒绝执行。
   - 若 Linux Agent 环境或启用的 Verifier 生效网络策略会触发 Harbor 同步内核探测，在 `Trial.create()` 前抛出 `FatalExecutionError`。详见 [Harbor 源码核实记录](../harbor-audit.md#3-docker-容器命名与跨进程清场机制)。
4. 注册 `TrialEvent.AGENT_END` Hook（当 `capture_git_diff=True` 时）：
   - 在容器内执行只读命令检查是否 git 仓库并抓取 `git diff HEAD`（timeout `15s`），若仓库存在且 diff 非空则缓存在闭包变量中；若容器内无 git 或非 git 目录，静默跳过绝不导致 Trial 失败。
5. 执行 `trial_result = await trial.run()`。若防御性检测到 `trial_result.step_results` 非空，同样抛出 `FatalExecutionError("Multi-step Harbor tasks are not supported")`。
6. 产物归档（即便存在 `exception_info` 也尽可能先回收已有日志/轨迹/verifier 输出）：
   - 若 `trial_dir / "agent" / "trajectory.json"` 存在：读入 JSON 并写入 `keys.atif_json`，从 `steps` 统计 `turn_count`（`source == "agent"` 步数，至少为 1 或 `final_metrics.total_steps`）。
   - 若 `trial_dir / "agent" / "events.jsonl"` 存在：原样通过 `artifact_store.put_bytes(keys.events_jsonl, ...)` 归档。
   - 若存在 `verifier_result` 或 `verifier/test-stdout.txt` / `test-stderr.txt`：构造 `VerifierArtifact` 写入 `keys.verifier_json`。
   - 若 Hook 采集到非空 `patch_diff`：通过 `artifact_store.put_bytes(keys.patch_diff, patch_diff.encode("utf-8"))` 写入。
   - 将 `trial_result.model_dump(mode="json")` 写入 `keys.harbor_result_json`。
   - 汇总 Token 与成本：调用 `trial_result.compute_token_cost_totals()`，将 `None` 规整为 `0` / `Decimal("0")`。
   - 写入 `keys.execution_json`（`ExecutionArtifact`）。
7. Worker 总时限或其他取消导致 `trial.run()` 被取消时，尽力归档 Harbor 已恢复的部分产物，随后继续传播取消，由 Worker 触发该 attempt 的资源清场。`finally` 中异步删除本地临时目录 `trial_work_root`（`asyncio.to_thread(shutil.rmtree, trial_work_root, ignore_errors=True)`）。
8. 异常映射（在归档与清理完成后执行）：
   - 若 `trial_result.exception_info` 不为空：
     - `exception_type in {"AgentTimeoutError", "VerifierTimeoutError", "AgentSetupTimeoutError", "EnvironmentStartTimeoutError"}` → 抛 `ExecutionTimeoutError`。
     - `exception_type in {"ApiRateLimitError", "ApiInternalServerError", "ApiOverloadedError", "ApiConnectionClosedError", "ApiResponseStalledError", "NetworkConnectionError", "UnknownApiError"}` → 抛 `RetryableExecutionError`。
     - 若 `exception_type == "NonZeroAgentExitCodeError"` 且 `trial_result.reward_valid` 为 `True`：不抛异常，返回 `RunnerResult(exit_code=1, ...)`。
     - 其他异常：若 `not trial_result.reward_valid`，抛 `FatalExecutionError(f"Harbor trial failed ({exc_type}): {exc_msg}")`。
9. 正常返回 `RunnerResult`（填充 `exit_code`、`duration_ms`、`input_tokens`、`output_tokens`、`cache_read_tokens`、`cost_usd`、`turn_count`、`output_summary`、`metadata={"primary_reward": ..., "reward_valid": ..., "artifact_refs": ...}`）。

#### 跨进程无状态 Attempt 级精确清理 `cleanup(trial_id, artifact_prefix, *, attempt=None)`
- 提供纯函数 `matches_harbor_compose_project(project_name: str, trial_id: UUID, attempt: int | None) -> bool` 统一定义 Fencing 匹配规则：
  - 当 `attempt is not None`（Worker 与 Reaper 的标准调用路径）：
    - 设 `trial_name = f"pe-{trial_id.hex[:16]}-a{attempt}"`。
    - Compose project 匹配条件：`project_name == f"{trial_name}__env"` **或** `project_name.startswith(f"{trial_name}__verifier__")`（同时覆盖 Agent 环境与独立 Verifier 模式下的 `pe-...-aN__verifier__trial` / 多步 verifier 环境；完整 `__` 分隔符严格防止 `a1` 误命中 `a10` 或 `a2`）。
    - 精确目标临时目录：`self._work_dir / trial_name`。
    - **严禁匹配其他 attempt**，确保 Reaper 回收或旧 Worker 丢租约后延迟清场 `attempt=N` 时，绝不误杀已被其他 Worker 抢占并启动的 `attempt=N+1` 容器、网络或工作目录。
  - 当 `attempt is None`（显式整 Trial 兜底清扫）：
    - Compose project 匹配条件：`project_name.startswith(f"pe-{trial_id.hex[:16]}-")`，清理该 Trial 全部 attempt 的容器、网络与 `self._work_dir` 下匹配前缀的临时目录。
- 调用 `docker_cleaner(matcher)`（`matcher = lambda project: matches_harbor_compose_project(project, trial_id, attempt)`；默认实现全部使用 `asyncio.create_subprocess_exec`，不阻塞事件循环）：
  1. `docker ps -a --filter label=com.docker.compose.project --format '{{.ID}}\t{{.Label "com.docker.compose.project"}}'`，筛选满足 `matcher(project)` 的容器 ID，非空则执行 `docker rm -f <ids...>`。
  2. `docker network ls --filter label=com.docker.compose.project --format '{{.ID}}\t{{.Label "com.docker.compose.project"}}'`，筛选满足 `matcher(project)` 的网络 ID，逐个尽力执行 `docker network rm <id>`。
- 异步删除对应的本地临时目录（`attempt is not None` 时仅删 `self._work_dir / trial_name`；`attempt is None` 时删所有匹配 `f"pe-{trial_id.hex[:16]}-"` 前缀的目录）。
- 若本机无 Docker 或目标资源已不存在，幂等静默返回，仅记录 debug/warning 日志，不向上抛异常。

---

### 3.4 `TreeJCodeHarborAgent` 契约（`src/prismeval/runner/treejcode_agent.py`）

#### 类签名与 Harbor 规范
```python
class TreeJCodeHarborAgent(BaseAgent):
    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(atif=True)

    @staticmethod
    def name() -> str:
        return "treejcode"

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
        target_cli_path: str = "/usr/local/bin/treejcode",
        workspace_dir: str = "/workspace",
        extra_args: list[str] | None = None,
        command_timeout_sec: int | None = None,
        **kwargs: Any,
    ) -> None: ...

    def version(self) -> str: ...
    async def setup(self, environment: BaseEnvironment) -> None: ...
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None: ...
```

#### 标准 Headless CLI 协议（对接未来真实 TreeJCode）
- **输入与显式传输（适配 Harbor 默认 `DockerOptions(auto_mounting=False)`）**：
  - 宿主机路径：`host_prompt_path = self.logs_dir / "prompt.txt"`、`host_events_path = self.logs_dir / "events.jsonl"`；容器内路径基于 `self.environment_logs_dir`（默认 `/logs/agent`）：`container_prompt_path = str(self.environment_logs_dir / "prompt.txt")`、`container_events_path = str(self.environment_logs_dir / "events.jsonl")`。
  - 先确保宿主机 `self.logs_dir` 存在并将 `instruction` 写入 `host_prompt_path`，避免多行/特殊字符 shell 注入与转义问题。
  - 执行 `await environment.exec(f"mkdir -p {shlex.quote(str(self.environment_logs_dir))}")` 确保容器内日志目录存在；当 `not environment.is_path_mounted(container_prompt_path, host_prompt_path)` 时，显式调用 `await environment.upload_file(host_prompt_path, container_prompt_path)` 上传 prompt。
- **默认执行命令**（未传 `command_template` 时）：
  ```bash
  {cli_binary} run --prompt-file {container_prompt_path} --output-jsonl {container_events_path} --cwd {workspace_dir} [--model {model_name}] [*extra_args]
  ```
  所有参数均必须经 `shlex.quote` 转义；执行环境变量可透传 `self.extra_env` 与 `TREEJCODE_MODEL`（如指定了 `model_name`）。
- **事件流显式回拉**：
  - 命令执行完成后（无论退出码是否为 0），先保存 stdout/stderr 至 `self.logs_dir / "treejcode-stdout.txt"` 与 `"treejcode-stderr.txt"`。
  - 当 `not environment.is_path_mounted(container_events_path, host_events_path)` 时，尽力调用 `await environment.download_file(container_events_path, host_events_path)` 将容器生成的事件流拉回宿主机 `self.logs_dir / "events.jsonl"`（若 CLI 尚未写出该文件导致下载失败，记录 warning 而不掩盖真实退出码异常）。
- **安装/注入（`setup`）**：
  - 若提供 `upload_cli_path`：校验宿主机文件存在，调用 `await environment.upload_file(upload_cli_path, target_cli_path)` 并以 `user="root"` 执行 `chmod +x {shlex.quote(target_cli_path)}`。
  - 若提供 `install_script`：执行安装脚本，返回码非 0 抛 `RuntimeError`。
- **标准 JSONL 事件流格式（`/logs/agent/events.jsonl`）**：
  每行一条 JSON 对象，支持以下标准事件类型：
  - `turn_start`：`{"type": "turn_start", "turn": 1, "timestamp": "..."}`
  - `llm_response`：`{"type": "llm_response", "turn": 1, "model": "...", "message": "...", "reasoning": "...", "tool_calls": [{"id": "call_1", "name": "bash", "arguments": {"cmd": "..."}}], "usage": {"input_tokens": 120, "output_tokens": 40, "cache_read_tokens": 30, "cost_usd": 0.001}, "timestamp": "..."}`
  - `tool_result`：`{"type": "tool_result", "turn": 1, "tool_call_id": "call_1", "tool_name": "bash", "content": "...", "is_error": false, "timestamp": "..."}`
  - `final`：`{"type": "final", "message": "...", "usage": {...}, "timestamp": "..."}`
  - 其他扩展事件（如未来 TreeJCode 的 `compact_event` / `subagent`）：保留在 `extra` 中不报错。
- **JSONL → `ATIF-v1.8` 转换与回填**：
  - 提供纯函数 `build_atif_trajectory(...) -> Trajectory`：
    1. 首个 Step（`step_id=1`, `source="user"`）记录任务 `instruction`。
    2. 按事件顺序生成 `source="agent"` Step（`step_id` 严格连续递增），将同轮 `tool_calls` 与后续匹配的 `tool_result` 组装为 `Observation(results=[ObservationResult(source_call_id=..., content=...)])`，填充 `Metrics(prompt_tokens, completion_tokens, cached_tokens, cost_usd)`。
    3. 计算 `FinalMetrics(total_prompt_tokens, total_completion_tokens, total_cached_tokens, total_cost_usd, total_steps)`。
    4. 经 `Trajectory.model_validate(...)` 强校验后写入 `self.logs_dir / "trajectory.json"`。
  - 同步回填 `context.n_input_tokens`、`context.n_cache_tokens`、`context.n_output_tokens`、`context.cost_usd` 与 `context.metadata`。
  - 若命令 `return_code != 0`，先保存 stdout/stderr 并尽量完成已产出事件流的 ATIF 转换与 `context` 回填，随后抛出 `NonZeroAgentExitCodeError`。

---

### 3.5 `ProtocolRunner` 契约（`src/prismeval/runner/protocol_runner.py`，模式 A：`openai_chat`）

#### 配置模型
合并规则：
- `agent_config.get("protocol", {})` 提供模型、端点、认证、请求头与默认工具/MCP 配置；
- `input_payload.get("protocol", {})` 仅允许补充/覆盖 `system_prompt`、`tools`、`mcp_servers`、`max_turns`、`extra_messages`（禁止 Case 侧覆盖 `base_url`、`api_key`、`api_key_env`、`extra_headers`）。

```python
class ToolSpec(BaseModel):
    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    handler: Literal["static", "http"] = "static"
    static_response: Any = None  # handler == "static" 时直接返回（dict/str）
    http_url: str | None = None  # handler == "http" 时 POST {"tool_name", "arguments"}
    http_headers: dict[str, str] = Field(default_factory=dict)
    http_timeout_seconds: float = Field(default=30.0, gt=0)


class McpHttpServerSpec(BaseModel):
    name: str
    url: str  # MCP JSON-RPC 2.0 HTTP endpoint
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=30.0, gt=0)


class ProtocolConfig(BaseModel):
    mode: Literal["openai_chat"] = "openai_chat"
    base_url: str | None = None  # 回退 Settings.openai_base_url -> "https://api.openai.com/v1"
    api_key: str | None = None  # 回退 os.environ[api_key_env] -> Settings.openai_api_key
    api_key_env: str | None = None
    model: str  # 必填，缺失抛 FatalExecutionError
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    max_turns: int = Field(default=10, ge=1, le=100)
    request_timeout_seconds: float = Field(default=60.0, gt=0)
    tools: list[ToolSpec] = Field(default_factory=list)
    mcp_servers: list[McpHttpServerSpec] = Field(default_factory=list)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    extra_body: dict[str, Any] = Field(default_factory=dict)
```

#### 类签名与核心行为
```python
class ProtocolRunner:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None: ...

    @property
    def requires_sandbox(self) -> bool:
        return False

    async def run(
        self,
        request: TrialExecutionRequest,
        artifact_store: ArtifactStore,
    ) -> RunnerResult: ...

    async def cleanup(
        self,
        trial_id: UUID,
        artifact_prefix: str,
        *,
        attempt: int | None = None,
    ) -> None: ...
```

#### 多轮执行与工具协议约定
1. **MCP 工具发现（如配置了 `mcp_servers`）**：
   - 向每个 MCP server POST JSON-RPC 2.0 请求 `{"jsonrpc": "2.0", "id": "...", "method": "tools/list", "params": {}}`；
   - 解析 `result.tools`（`name`、`description`、`inputSchema`）转换为 OpenAI function tool schema，并记录路由表 `tool_name -> McpHttpServerSpec`；工具名冲突抛 `FatalExecutionError`。
2. **多轮 Chat Completions 循环（最多 `max_turns` 轮）**：
   - 构造消息列表：`[system?]` + `[user(request.prompt)]`。
   - 向 `{base_url.rstrip('/')}/chat/completions` 发送异步 POST。
   - **HTTP 异常分类**：
     - 状态码 `429` / `500` / `502` / `503` / `504`，或 `httpx.TimeoutException` / `httpx.ConnectError` / `httpx.RemoteProtocolError` → 抛 `RetryableExecutionError`。
     - 状态码 `400` / `401` / `403` / `404` / `422` 或响应 JSON 结构不合法 → 抛 `FatalExecutionError`。
   - **Usage 解析**：
     - `prompt_tokens` → `input_tokens`
     - `completion_tokens` → `output_tokens`
     - `prompt_tokens_details.cached_tokens`（兼容 `cache_read_input_tokens`）→ `cache_read_tokens`
     - 可选 `cost_usd` 累加为 `Decimal`。
   - 每轮通过 `artifact_store.append_jsonl(keys.events_jsonl, ...)` 追加 `llm_response` 事件（含 `model`、`latency_ms`、`message`、`tool_calls`、`usage`）。
   - 若响应无 `tool_calls`：结束循环，取 assistant `content` 作为 `output_summary`（截断至合理长度，完整内容已在 `events.jsonl` 中）。
   - 若有 `tool_calls`：逐个执行工具：
     - `static`：返回 `static_response`（非字符串序列化为 JSON）。
     - `http`：POST `{"tool_name": name, "arguments": parsed_args}` 到 `http_url`。
     - `mcp`：POST JSON-RPC 2.0 `{"jsonrpc": "2.0", "id": ..., "method": "tools/call", "params": {"name": name, "arguments": parsed_args}}`，提取 `result.content` 文本。
     - 未知工具名或参数 JSON 解析失败时不崩溃整个 Trial，而是作为 `is_error=True` 的 tool result 喂回模型（真实反映 Agent `ToolArgError` 行为），并记录到 `events.jsonl`。
   - 若达到 `max_turns` 仍未收敛：正常结束并标记 `metadata["max_turns_reached"] = True`。
3. 写入 `{artifact_prefix}/attempt_{attempt}/execution.json` 并返回 `RunnerResult`。

---

### 3.6 内置 3 道轻量 Harbor 编码验收题（`benchmarks/smoke/`）

每道题严格遵循 Harbor `0.28.0` 目录规范：
- `task.toml`：`schema_version = "1.4"`、`[verifier] timeout_sec = 60.0`、`[agent] timeout_sec = 120.0`、`[environment] build_timeout_sec = 300.0`
- `environment/Dockerfile`：基于 `python:3.12-slim`，安装 `git`，在 `/workspace` 初始化题目代码并完成 `git init && git config user.email ... && git config user.name ... && git add -A && git commit -m "initial"`（确保 `git diff HEAD` 可采集真实补丁）
- `instruction.md`：清晰简短的修复要求
- `solution/solve.sh`：确定性修复脚本（供 Harbor `oracle` Agent 验证）
- `tests/test.sh`：验证修复结果，通过则写 `1` 到 `/logs/verifier/reward.txt`，失败则写 `0`

三道题内容：
1. `benchmarks/smoke/fix-calculator/`：修复 `/workspace/calculator.py` 中除零处理与乘法运算符 bug。
2. `benchmarks/smoke/json-normalizer/`：修复 `/workspace/normalizer.py` 中嵌套字典键排序与空值过滤 bug。
3. `benchmarks/smoke/log-parser/`：修复 `/workspace/parser.py` 中多空格与错误级别统计 bug。

---

## 4. 关键边界条件与不变量

1. **严格导入隔离（AST 静态测试强制校验）**：
   - 全仓**只有** `src/prismeval/runner/harbor_runner.py` 与 `src/prismeval/runner/treejcode_agent.py` 允许出现 `import harbor` / `from harbor ...`。
   - `src/prismeval/runner/` 下任何模块**严禁** import `prismeval.db`、`prismeval.scheduler`、`prismeval.tracer`、`prismeval.grader`、`prismeval.api`、`prismeval.analytics`。
   - `src/prismeval/scheduler/` 仍严禁 import 任何具体 Runner（`harbor_runner`、`protocol_runner`、`mock_runner`）。
2. **单 Trial 粒度控制**：`HarborRunner` 只调用单 Trial 接口 `Trial.create` + `trial.run`，严禁调用 `harbor.job.Job`。并发数完全受 `WorkerPool` 的 `sandbox_concurrency` 信号量约束。
3. **冷热存储分离**：`HarborRunner` 与 `ProtocolRunner` 严禁直接读写 `Settings.artifact_dir`；全部持久化产物必须通过 `ArtifactStore` 写入；Harbor 临时工作目录位于 `Settings.harbor_work_dir` 且必须在 `finally` 中清理。
4. **全异步非阻塞**：本地文件清理、目录创建等阻塞操作使用 `asyncio.to_thread`；Docker 清理命令使用 `asyncio.create_subprocess_exec`；HTTP/MCP 调用使用 `httpx.AsyncClient`。
5. **跨进程 Attempt 级清场与防误杀（基础设施 Fencing）**：
   - `WorkerPool._cleanup` 与 `_cleanup_reclaimed` 必须透传已知 `attempt` 到 `runner.cleanup(trial_id, artifact_prefix, attempt=...)`。
   - `HarborRunner.cleanup(..., attempt=N)` 必须仅清理 `pe-{trial_id.hex[:16]}-a{N}__env` 与独立 verifier `pe-{trial_id.hex[:16]}-a{N}__verifier__*` 对应容器/网络以及 `pe-{trial_id.hex[:16]}-a{N}` 临时目录，绝不误杀 `a10` 或并发已启动的新 `attempt`；仅当 `attempt is None` 时才按整 Trial 前缀清扫。
6. **测试隔离**：
   - `tests/unit/` 必须零 Docker、零外网、零 PG/Redis 全绿。
   - 真实 Docker 集成测试标记 `@pytest.mark.integration` 与 `@pytest.mark.docker`，跑完后断言 `docker ps -a` 中无任何测试创建的 `pe-*` 容器残留。

---

## 5. 验收标准（必须可自动验证）

交付前必须按顺序执行并通过以下全部命令：

```bash
# 1. 同步依赖
uv sync

# 2. 代码风格与静态检查
uv run ruff check .
uv run ruff format --check .

# 3. 纯单元测试（含 AST 架构与 Harbor 隔离红线检查，零 Docker / 零外网）
uv run pytest tests/unit -v

# 4. 启动本地 PG + Redis 并确认迁移最新
docker compose up -d
uv run alembic upgrade head

# 5. 运行原有 PG/Redis 集成测试（确保 Day 1 & Day 2 零回归）
uv run pytest tests/integration -m "not docker" -v

# 6. 运行 Day 3 真实 Docker + Harbor 并发端到端集成测试
uv run pytest tests/integration/test_harbor_docker_e2e.py -v

# 7. 全量测试
uv run pytest -v
```

核心测试覆盖验收点（必须在对应测试文件中落地）：
- `tests/unit/test_architecture_boundaries.py`：
  - AST 扫描全仓 `src/prismeval/**/*.py`：验证仅 `harbor_runner.py` 与 `treejcode_agent.py` 包含 `harbor` 导入；验证六层单向依赖规则无违规。
- `tests/unit/test_harbor_runner.py`：
  - 验证配置解析与 TreeJCode 自动路由；验证纯本地任务缺失路径抛 `FatalExecutionError`，而配置 `git_url` 时允许远端相对 `task_path`（不校验本机存在）并正确透传至 Harbor `TaskConfig`；验证多步 Harbor 任务（`task.has_steps=True`）在调用 `trial.run()` 前即被 `FatalExecutionError` 显式拒绝且临时目录被清理。
  - 注入 fake trial 验证正常归档 `execution.json` / `atif.json` / `verifier.json` / `patch.diff` / `harbor_result.json`、Token 汇总以及临时目录自动删除。
  - 验证 `AgentTimeoutError` → `ExecutionTimeoutError`、`ApiRateLimitError` → `RetryableExecutionError`、`AgentAuthenticationError` → `FatalExecutionError`、`NonZeroAgentExitCodeError` + `reward_valid=True` 返回 `exit_code=1` 而不丢样本。
  - 验证 `matches_harbor_compose_project` 与 `cleanup(trial_id, artifact_prefix, attempt=1)`：匹配 `pe-{tid}-a1__env` 与 `pe-{tid}-a1__verifier__trial`，**绝不命中 `pe-{tid}-a10__env`、`pe-{tid}-a10__verifier__trial` 或 `pe-{tid}-a2__env`**，且仅删除 `attempt=1` 临时目录、不误删并发存在的 `attempt=2` 临时目录；验证 `cleanup(trial_id, artifact_prefix)`（`attempt=None`）按前缀 `pe-{tid}-` 兜底清理全部 attempt。
- `tests/unit/test_treejcode_agent.py`：
  - 验证 `capabilities.atif is True` 且实例化不触发 `DeprecationWarning`。
  - 验证 `setup()` 上传/安装脚本、`run()` 写入 `prompt.txt` 并在非挂载环境（`is_path_mounted=False`）下显式调用 `upload_file` 上传 prompt 与 `download_file` 回拉 `events.jsonl`、解析多轮 `events.jsonl`（含 `llm_response`、`tool_calls`、`tool_result`、未知扩展事件）生成通过 `Trajectory.model_validate` 校验的 `ATIF-v1.8` `trajectory.json`，并准确回填 `AgentContext`。
  - 验证非零退出码先落盘部分轨迹再抛 `NonZeroAgentExitCodeError`。
- `tests/unit/test_protocol_runner.py`：
  - 使用 `httpx.MockTransport` 完整测试多轮 `openai_chat` 循环：第 1 轮调用静态工具 + HTTP Webhook 工具，第 2 轮调用经 MCP JSON-RPC `tools/list` 发现并经 `tools/call` 执行的工具，第 3 轮输出最终答案；断言 `turn_count == 3`、Token 累加准确、`events.jsonl` 与 `execution.json` 正确写入 `ArtifactStore`。
  - 验证未知工具名 / 非法 JSON 参数回传 error tool result 而不崩溃、`max_turns` 截断生效、`429`/`503` 抛 `RetryableExecutionError`、`401` 抛 `FatalExecutionError`。
- `tests/integration/test_harbor_docker_e2e.py`：
  - **并发 3 道真实编码题（`WorkerPool` + `sandbox_concurrency=2`）**：
    - 建题库导入 `benchmarks/smoke/` 全部 3 道题；
    - Run 1（`oracle`）：通过 `WorkerPool` 并发跑通全部 3 道题，断言 3 条 Trial 均 `SUCCEEDED`、每条的 `verifier.json` 中 `primary_reward == 1.0` 且 `reward_valid is True`、每条均采集到非空 `patch.diff`；
    - Run 2（`nop`）：跑 1 道题，断言 `SUCCEEDED` 且 `verifier.json` 中 `primary_reward == 0.0`；
    - Run 3（`treejcode`）：使用测试内置的轻量 Python headless CLI 桩（通过 `upload_cli_path` 注入容器，按标准 TreeJCode JSONL 协议修改代码并输出多轮事件流），断言 Trial `SUCCEEDED`、产物中包含合法 `ATIF-v1.8` `atif.json` + `verifier.json`（`primary_reward == 1.0`）+ `patch.diff` + `events.jsonl`；
    - **零残留校验**：所有测试结束后执行 `docker ps -a --filter label=com.docker.compose.project --format '{{.Label "com.docker.compose.project"}}'`，断言不存在任何以 `pe-` 开头的残留容器。
