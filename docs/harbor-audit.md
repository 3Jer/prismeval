# Harbor 上游源码核实记录（`harbor 0.28.0`）

> **核实日期**：2026-12-11  
> **核实版本**：`harbor==0.28.0`（锁定于 `pyproject.toml`: `harbor>=0.28.0`）  
> **源码路径**：`/home/yefei/projects/prismeval/.venv/lib/python3.12/site-packages/harbor/`  
> **原则**：只复用官方公开扩展点，不 fork、不维护本地 patch；全仓仅 `src/prismeval/runner/harbor_runner.py` 与 `src/prismeval/runner/treejcode_agent.py` 允许 `import harbor`。

---

## 1. 单 Trial 编程执行接口

- **入口工厂（必须使用异步工厂）**：
  - `harbor.trial.trial.Trial.__init__` 直接实例化已废弃（`_task is None` 会直接抛 `ValueError`）。
  - 唯一推荐方式：
    ```python
    from harbor.models.trial.config import (
        AgentConfig as TrialAgentConfig,
        EnvironmentConfig as TrialEnvironmentConfig,
        TaskConfig as TrialTaskConfig,
        TrialConfig,
        VerifierConfig as TrialVerifierConfig,
    )
    from harbor.models.environment_type import EnvironmentType
    from harbor.trial.trial import Trial

    trial = await Trial.create(config, trial_id=request.trial_id)
    result = await trial.run()
    ```
  - `Trial.create(config, trial_id=...)` 根据 `task.has_steps` 返回 `SingleStepTrial` 或 `MultiStepTrial`（均为 `Trial` 子类）。
  - **单步 vs 多步差异（Day 3 范围边界）**：`MultiStepTrial` 会把每步异常记录在 `result.step_results[*].exception_info`（而非顶层 `result.exception_info`），并将产物目录迁入 `steps/<step_name>/`。Day 3 **仅支持单步 Harbor 任务**（`SingleStepTrial`）；在 `Trial.create(...)` 后、调用 `trial.run()` 前检查 `task.has_steps` / `MultiStepTrial`，若为多步任务立即关闭日志句柄并抛 `FatalExecutionError` 显式拒绝（不启动任何容器）。
- **关键配置字段（`TrialConfig`）**：
  - `task`: `TaskConfig(path=Path(...))`（本地目录）或 `TaskConfig(name="org/name", ref=...)`（package）或 `TaskConfig(git_url=..., path=..., git_commit_id=...)`。
  - `trial_name`: 可显式指定确定性名称（若为空则自动生成 `{task_name[:32]}__{ShortUUID}`）。
  - `trials_dir`: 单次 Trial 的本地临时输出根目录（最终产出目录为 `trials_dir / trial_name`）。
  - `agent`: `TrialAgentConfig(name=..., import_path=..., model_name=..., base_url=..., env=..., kwargs=..., override_timeout_sec=..., override_setup_timeout_sec=...)`。
    - 内置 Agent 包括 `"oracle"`、`"nop"`、`"claude-code"`、`"codex"` 等。
    - 自定义 Agent 通过 `import_path="module.path:ClassName"` 加载（`AgentFactory.create_agent_from_config`）。
  - `environment`: `TrialEnvironmentConfig(type=EnvironmentType.DOCKER, delete=True, force_build=False, override_cpus=..., override_memory_mb=..., override_storage_mb=..., env=..., mounts=...)`。
  - `verifier`: `TrialVerifierConfig(disable=False, override_timeout_sec=..., env=...)`。
- **异常与清理语义（极其关键）**：
  - `Trial.run()` 内部捕获普通 `Exception`（写入 `result.exception_info`），随后执行 `_close_bridge()`、`_recover_outputs()`、`_finalize()`（若 `delete=True` 则停止并删除 Docker 容器）并**正常返回 `TrialResult`**，**不会向外重抛普通异常**。
  - `asyncio.CancelledError` 与 `KeyboardInterrupt` 在 `Trial.run()` 的执行阶段会在恢复产物和收尾后向外传播。取消如果恰好发生在 `_stop_agent_environment()` 的 `asyncio.shield()` 内，Harbor 会捕获该取消，`trial.run()` 仍可能正常返回。PrismEval 适配层检查当前任务的取消计数，确保这种情况下仍按 Worker 的总时限处理。
  - 因此 `HarborRunner` 必须显式检查 `result.exception_info`（`exception_type`、`exception_message`、`policy.has_valid_reward`）进行 PrismEval 领域异常映射：
    - 超时类（`harbor.trial.errors`）：`AgentTimeoutError`、`VerifierTimeoutError`、`AgentSetupTimeoutError`、`EnvironmentStartTimeoutError` → `ExecutionTimeoutError`。
    - 可重试 API/网络类（`harbor.agents.installed.base`）：`ApiRateLimitError`、`ApiInternalServerError`、`ApiOverloadedError`、`ApiConnectionClosedError`、`ApiResponseStalledError`、`NetworkConnectionError`、`UnknownApiError` → `RetryableExecutionError`。
    - 不可重试类：`AgentAuthenticationError`、`ModelNotFoundError`、`AgentVersionTooOldError`、`UnsupportedModelParametersError` 等 → `FatalExecutionError`。
    - 若发生 `NonZeroAgentExitCodeError` 但 `result.reward_valid` 为 `True`（verifier 正常给出有效 reward），保留为正常结束结果并记录 `exit_code = 1`，避免丢失真实 `reward = 0` 样本。

---

## 2. 生命周期 Hook 与 Git Diff 回收

- `Trial` 提供官方公开扩展点 `trial.add_hook(event: TrialEvent, hook: TrialHookCallback)`（`harbor.trial.hooks`）。
- 事件枚举 `TrialEvent`：`START`、`ENVIRONMENT_START`、`AGENT_START`、`AGENT_END`、`VERIFICATION_START`、`END`、`CANCEL`。
- **Git Diff 回收方案**：
  - Harbor 默认单步 Trial 不主动导出工作区 `git diff` 补丁。
  - 利用 `TrialEvent.AGENT_END`（在 `agent.run()` 刚完成、容器尚未关闭且 Verifier 尚未修改环境前触发），通过 `trial.agent_environment.exec(...)` 执行 `git diff HEAD` 采集工作区补丁并写入 PrismEval `ArtifactStore`，适用于所有内置与自定义 Agent，无需改动 Harbor 源码。

---

## 3. Docker 容器命名与跨进程清场机制

- **创建阶段的内核探测**：`Trial.create()` 在返回前初始化 Docker 环境。Linux 任务的生效网络策略含非 `public` 模式时，Docker 环境构造器首次可能通过同步 `subprocess.run(timeout=30)` 执行 `docker container run --rm` 内核探测。探测早于 `trial.run()` 与调用者对 `MultiStepTrial` 的检查，也早于正常 Trial Compose 容器的启动。
- **出站控制**：PrismEval 在 attempt 副本中把环境、Agent、Verifier 网络策略设为 `no-network`，并在工作线程执行 `Trial.create()`。Harbor 的 `resolve_trial_network_plan` 将 `agent.extra_allowed_hosts` 合入 Agent 执行阶段。TreeJCode 继承 `BaseAgent`，须显式从运行时端点提取主机。Docker 通过 nftables 与 GOST 透明代理限制 TCP，保留本地流量、解析器 DNS 和 ICMP。被拒绝的 HTTP 请求仍可能完成与透明代理的 TCP 握手，测试应检查应用层响应。参见[评测网络隔离](specs/harbor-offline.md)。
- `Trial` 最多会为单次 Trial 创建两类 Docker 环境 `session_id`：
  1. Agent 环境（`_init_agent_environment()`）：`session_id = f"{self.config.trial_name}__env"`；
  2. 独立 Verifier 环境（`_separate_verifier_session_id(key)`，单步任务 `key="trial"`，多步任务为步骤名，超 63 字符时在尾部截断并追加哈希）：`session_id = f"{self.config.trial_name}__verifier__{key}"`。
- `DockerEnvironment._run_docker_compose_command()` 使用：
  ```python
  docker compose --project-name _sanitize_docker_compose_project_name(self.session_id) ...
  ```
  其中 `_sanitize_docker_compose_project_name` 转小写并将非 `[a-z0-9_-]` 字符替换为 `-`。
- Docker Compose 自动为该 Trial 创建的全部容器与网络打上标签：
  `com.docker.compose.project=<sanitized_project_name>`。
- **跨进程清场与 Attempt 级 Fencing 设计**：
  - `HarborRunner` 固定命名 `trial_name = f"pe-{request.trial_id.hex[:16]}-a{request.attempt}"`（长度固定 ≤ 26，即使拼接 `__verifier__` 也远小于 63 字符，不会被截断破坏分隔符）。
  - 由于 Reaper 会先将过期 Trial 置回 `PENDING` 再触发清场回调（且丢租约的旧 Worker 也可能延迟触发清场），期间其他 Worker 可能已抢占并启动新的 `attempt + 1`。
  - 因此 `AgentRunner.cleanup` 通过可选关键字参数 `attempt: int | None = None` 透传 attempt：
    - 当 `attempt` 已知时，匹配该 attempt 的全部环境项目：`project == f"pe-{tid}-a{attempt}__env"` **或** `project.startswith(f"pe-{tid}-a{attempt}__verifier__")`（完整 `__` 分隔符保证 `a1` 绝不误命中 `a10` 或 `a2`，同时完整覆盖独立 verifier 容器/网络），并仅删除 `pe-{tid}-a{attempt}` 临时目录；
    - 仅在 `attempt is None`（显式整 Trial 兜底清扫）时回退为前缀 `pe-{tid}-` 匹配。

---

## 4. 自定义 `BaseAgent` 契约（`TreeJCodeHarborAgent`）

- 基类：`harbor.agents.base.BaseAgent`。
- 必须实现：
  - `@staticmethod def name() -> str`
  - `def version(self) -> str | None`
  - `async def setup(self, environment: BaseEnvironment) -> None`
  - `async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None`
- 可选钩子：`def populate_context_post_run(self, context: AgentContext) -> None`。
- **能力声明（`0.28.0` 变更注意）**：
  - 旧的类属性 `SUPPORTS_ATIF = True` 已废弃并触发 `DeprecationWarning`。
  - 必须使用 `capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(atif=True)`（`harbor.agents.capabilities.AgentCapabilities`）。
- **环境交互 API（`harbor.environments.base.BaseEnvironment`）**：
  - `await environment.exec(command, cwd=..., env=..., timeout_sec=..., user=...) -> ExecResult(stdout, stderr, return_code)`
  - `await environment.upload_file(source_path, target_path)`
  - `await environment.download_file(source_path, target_path)`
  - `environment.is_path_mounted(environment_path, host_path) -> bool`
- **日志传输与 ATIF 路径（重要：`auto_mounting=False`）**：
  - Harbor `0.28.0` 中 `DockerOptions().auto_mounting` 默认为 `False`，宿主机 `self.logs_dir` **不会**默认 bind-mount 到容器内 `/logs/agent`。
  - 因此自定义 Agent 严禁假设宿主机 `self.logs_dir` 与容器内 `self.environment_logs_dir`（默认 `/logs/agent`）自动共享文件；应遵循 Harbor 官方 `OracleAgent` 模式，在 `not environment.is_path_mounted(...)` 时显式通过 `upload_file` 上传输入文件、通过 `download_file` 回拉容器内产物文件。
  - ATIF 文件规范落盘路径为宿主机 `self.logs_dir / "trajectory.json"`；`Trial._sync_agent_output()` 会尝试从中回填 `AgentContext.model_usage`。
- **Token 口径**：
  - `AgentContext`（`harbor.models.agent.context.AgentContext`）字段：`n_input_tokens`（**含 cache**）、`n_cache_tokens`、`n_output_tokens`、`cost_usd`、`model_usage`、`metadata`。
  - `TrialResult.compute_token_cost_totals()` 返回 `(n_input_tokens, n_cache_tokens, n_output_tokens, cost_usd)`。

---

## 5. ATIF 与 Verifier 格式

- **ATIF 模型（`harbor.models.trajectories`）**：
  - 当前最高版本 `ATIF-v1.8`，核心 Pydantic 模型：`Trajectory`、`Agent`、`Step`、`ToolCall`、`Observation`、`ObservationResult`、`Metrics`、`FinalMetrics`。
  - 关键校验约束：
    - `Trajectory` 与 `Step` 均配置 `extra="forbid"`。Day 9 复核确认 Step 没有顶层 latency_ms 字段。生产者使用 Step.extra、ObservationResult.extra 和 Metrics.extra 保存扩展指标。
    - `steps` 至少 1 条，`step_id` 必须从 `1` 开始严格连续递增。
    - `source` 仅允许 `"system" | "user" | "agent"`；`model_name` / `reasoning_content` / `tool_calls` / `metrics` 仅允许出现在 `source == "agent"` 的 Step 上。
    - `ObservationResult.source_call_id` 非空时必须命中同一 Step 内 `tool_calls` 中的 `tool_call_id`。
- **Verifier 与 Reward（`harbor.verifier.verifier.Verifier`）**：
  - 容器内执行 `/tests/test.sh`，日志落盘至 `trial.paths.verifier_dir / "test-stdout.txt"` 与 `"test-stderr.txt"`。
  - Reward 优先从 `/logs/verifier/reward.txt`（解析为 `{"reward": float}`）或 `/logs/verifier/reward.json`（平铺数值字典）读取，进入 `TrialResult.verifier_result.rewards`。
- **Task 目录与 `task.toml` 格式**：
  - `0.28.0` 官方模板采用 `schema_version = "1.4"`：
    ```text
    <task_dir>/
    ├── task.toml
    ├── instruction.md
    ├── environment/Dockerfile
    ├── solution/solve.sh
    └── tests/test.sh
    ```

---

## 6. 校准 `ARCHITECTURE.md` §3.1 职责边界

经源码核实 `harbor/job.py` 后，需对 Harbor 与 PrismEval 的能力边界保持准确认知：

- **Harbor `0.28.0` `Job` 已原生具备的能力**：
  - 单机目录级断点续跑（读取已有 `result.json` 跳过已完成 Trial，`is_resuming`）；
  - 本地文件系统 + 本地 DB 持久化；
  - 单进程内 `TrialQueue` 并发控制（`n_concurrent_trials` + `AgentConfig.n_concurrent`）与异常重试策略（`RetryConfig`）。
- **PrismEval 平台层的真实增量价值**：
  1. **多进程水平扩展的可靠调度与容错**：MySQL 8.4 单独锁定 trials 的 `FOR UPDATE SKIP LOCKED` 跨进程抢占 + 租约心跳 + Fencing（`lease_owner + attempt`）防僵尸写 + `kill -9` 后 Reaper 回收与无状态容器清场；
  2. **跨实验全局配额治理**：Redis Lua 原子双维度令牌桶（RPM/TPM），多个并发 `EvalRun` 共享同一 API Key 配额；
  3. **常驻控制面**：REST API + SSE 实时进度流 + 远程取消控制面；
  4. **可观测与冷热分离**：ATIF / 事件流统一转 OTel GenAI Span 树进 MySQL 索引，大 Payload 落 `ArtifactStore` 按需懒加载；
  5. **多维评分与归因**：在 Harbor `outcome` reward 之外补齐 `trajectory / safety / efficiency`、失败根因打标与 LLM-as-a-Judge；
  6. **科学实验对比与工程闭环**：跨版本 A/B Diff、`Pass@k / Pass^k`、Bootstrap CI、Regression 预警、CI 门禁与 3 页看板；
  7. **Day 9 评测闭环**：TreeJCode 失败归因、回归集沉淀与双向 Pairwise Judge。
