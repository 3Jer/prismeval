# Task Spec: Day 9 - 聚焦 TreeJCode 容器评测、真实对接与 Badcase/Pairwise 闭环

> 执行前请先阅读仓库根目录 `AGENTS.md` 与 `ARCHITECTURE.md`。
> 联动 Spec：`/home/yefei/projects/treeJcode/docs/specs/v15.1-headless-eval-cli.md`

---

## 1. 目标与边界

### 本次做什么（分 3 个清晰阶段，按顺序落地）

#### Phase A — 聚焦减法（移除 `ProtocolRunner` 与模拟演示杂物）
- [ ] 删除 `ProtocolRunner`（`src/prismeval/runner/protocol_runner.py`、`tests/unit/test_protocol_runner.py`），将 `RunnerType` 收敛为 `HARBOR` 与 `MOCK`（`MOCK` 仅供单测/调度容错测试使用），并生成 Alembic 迁移脚本移除数据库中 `protocol` 约束。
- [ ] 清理全仓对 `ProtocolRunner` / `RunnerType.PROTOCOL` 的引用（`cli.py`、`runner/__init__.py`、`runner/artifacts.py`、`web/src/types/api.ts`、`.github/workflows/ci.yml` 及受影响测试）。
- [ ] 删除主流程中的假模拟器与冗余示例：`scripts/local_protocol_sim.py`、`scripts/seed_demo.py`、`docs/demo-guide.md`、`docs/reports/ab-agent-redteam-efficiency-demo.*`、`benchmarks/agent-redteam-efficiency/`、`benchmarks/smoke/`；清空残留的 `artifacts/runs/` 本地运行目录。
- [ ] 将 `scripts/treejcode_stub.py` 迁移至 `tests/fixtures/treejcode_stub.py`（仅作离线 Docker 集成测试桩），改造 `scripts/seed_benchmarks.py` 与 `scripts/run_ab_experiment.py` 聚焦 `coding-bench` 真实 `TreeJCode` 实验。

#### Phase B — 真实 `TreeJCode` 安全接入与 Trace 精度补齐
- [ ] `HarborAgentSpec` 新增 `env_from_host: list[str]`：仅允许变量名列表存入 MySQL `eval_runs.agent_config`，运行时由 `HarborRunner` 从宿主机 `os.environ` 读取并注入容器，严禁 API Key 明文落库。
- [ ] `TreeJCodeHarborAgent.setup()` 新增离线依赖包安装能力 `upload_bundle_path: str | None`（上传离线 wheelhouse `.tar.gz` 并在容器内 `pip install --no-index --find-links ... treejcode`），并新增打包脚本 `scripts/build_treejcode_bundle.py`。
- [ ] 修复 `TreeJCodeHarborAgent.build_atif_trajectory()`：透传 `tool_result.latency_ms`、`llm_response.latency_ms` 及 `cache_write_tokens` 到 ATIF，确保 `TraceSpan` 瀑布图耗时与缓存读写指标精确。

#### Phase C — 补齐高价值闭环（Badcase 沉淀 + 抗偏置 Pairwise Judge）
- [ ] **Badcase 聚合与一键沉淀回归集**：
  - 新增 `GET /api/runs/{run_id}/badcases` 与 CLI `prismeval badcases <run_id>`，按 `primary_failure_tag` 聚合失败 Trial 及 `evidence_span_ids`；
  - 新增 `POST /api/trials/{trial_id}/promote-badcase` 与 CLI `prismeval promote-badcase <trial_id> --target-dataset <name:version>`，幂等将失败 Trial 对应的 Case（附带 `badcase` 标签与归因元数据）沉淀至目标回归题集。
- [ ] **抗位置偏置 Pairwise LLM Judge**：
  - 在 `grader/` 新增 `PairwiseJudgeService`（CLI `prismeval pairwise-diff <baseline_run_id> <candidate_run_id>` + API `POST /api/analytics/pairwise-diff`），对同一题的 Baseline vs Candidate 产物执行 **A/B 与 B/A 互换顺序双跑**，两次结论反转一致才判胜负，不一致标记 `inconsistent` 消除位置偏置。

### 明确不做什么（严禁越界）
- **不实现 M11 Tool-Mock 确定性录制回放**（留作下一阶段 `day10-m11-replay.md`，待真实 `TreeJCode` 跑出真实 Trace 后再做）。
- **不新增线上生产实时 OTLP 采集网关**（保持离线评测轨迹归因定位）。
- **不改动 L2 调度内核核心机制**（`FOR UPDATE SKIP LOCKED`、Trial FSM、Lease Fencing、Redis Lua 限流保持原样）。
- **不引入新常驻中间件或修改 Harbor 上游源码**（严格遵守 `AGENTS.md` §4.2、§4.3）。
- **不新增复杂前端页面**（`web/` 仅做 `runnerTypes` 同步清理与必要类型对齐，保持极简 3 页）。

---

## 2. 目录与文件清单

以下文件均位于 `/home/yefei/projects/prismeval`：

### 删除 / 迁移
- **删除**：
  - `src/prismeval/runner/protocol_runner.py`
  - `tests/unit/test_protocol_runner.py`
  - `scripts/local_protocol_sim.py`
  - `scripts/seed_demo.py`
  - `docs/demo-guide.md`
  - `docs/reports/ab-agent-redteam-efficiency-demo.json`
  - `docs/reports/ab-agent-redteam-efficiency-demo.md`
  - `benchmarks/agent-redteam-efficiency/`（整目录）
  - `benchmarks/smoke/`（整目录）
  - `artifacts/runs/*`（仅清本地残留，保留 `.gitignore`）
- **迁移**：
  - `scripts/treejcode_stub.py` → `tests/fixtures/treejcode_stub.py`

### 新增
- `alembic/versions/0002_drop_protocol_runner_type.py`
- `scripts/build_treejcode_bundle.py`
- `src/prismeval/analytics/badcases.py`（Badcase 聚合与沉淀服务）
- `src/prismeval/grader/pairwise.py`（Pairwise 互换顺序双跑 Judge）
- `tests/unit/test_badcase_governance.py`
- `tests/unit/test_pairwise_judge.py`
- `tests/integration/test_badcase_promotion_api.py`

### 修改
- `src/prismeval/db/enums.py`（移除 `RunnerType.PROTOCOL`）
- `src/prismeval/runner/__init__.py`、`src/prismeval/runner/artifacts.py`（移除 `protocol`）
- `src/prismeval/runner/harbor_runner.py`（`HarborAgentSpec.env_from_host` 安全透传）
- `src/prismeval/runner/treejcode_agent.py`（`upload_bundle_path` 离线安装、`latency_ms` & `cache_write_tokens` 透传）
- `src/prismeval/tracer/atif_adapter.py`（兼容读取 `step.extra.latency_ms` 与 `step.latency_ms`）
- `src/prismeval/api/routers/runs.py`、`trials.py`、`analytics.py` 及对应 `api/schemas/`
- `src/prismeval/cli.py`（移除 `ProtocolRunner` 注册；新增 `badcases`、`promote-badcase`、`pairwise-diff` 命令）
- `scripts/seed_benchmarks.py`、`scripts/run_ab_experiment.py`
- `web/src/types/api.ts`（`runnerTypes = ["mock", "harbor"] as const`，及必要组件同步）
- `.github/workflows/ci.yml`（更新 CI 门禁示例，不再依赖 `local_protocol_sim` / `agent-redteam-efficiency`）
- 受移除 `protocol` 影响的现有测试：`tests/unit/test_config_and_enums.py`、`tests/unit/test_benchmarks_and_cli_import.py`、`tests/unit/test_treejcode_agent.py`、`tests/unit/test_harbor_runner.py`、`tests/integration/test_tracer_and_api.py`、`tests/integration/test_grader_pipeline_and_api.py`、`tests/integration/test_coding_bench_docker.py`、`tests/integration/test_day7_benchmarks_and_ab_flow.py`
- `ARCHITECTURE.md`、`AGENTS.md`、`README.md`（同步最新精简架构与真实 `TreeJCode` 启动指南）

---

## 3. 数据模型 / 接口契约

### 3.1 数据库迁移与 Enum（`0002_drop_protocol_runner_type.py`）
- `RunnerType` 仅保留：`MOCK = "mock"`、`HARBOR = "harbor"`。
- `ExecutionArtifact.runner_type` 收敛为 `Literal["harbor"]`。
- Alembic `upgrade()`：
  1. 删除历史 `runner_type = 'protocol'` 的 `eval_runs` 记录（级联清理对应 `trials` / `trace_spans` / `grade_results`）；
  2. 将 `eval_runs.runner_type` 的 CHECK 约束从 `('mock', 'harbor', 'protocol')` 更新为 `('mock', 'harbor')`。
- Alembic `downgrade()` 恢复 `('mock', 'harbor', 'protocol')` 约束。
- **不新增数据表**：Badcase 沉淀直接复用现有 `datasets` / `cases` 表（通过 `cases.tags` 和 `cases.input_payload` / `grader_config` 携带溯源元信息）。

### 3.2 `HarborAgentSpec.env_from_host` 与安全透传
```python
class HarborAgentSpec(BaseModel):
    ...
    env: dict[str, str] = Field(default_factory=dict)
    env_from_host: list[str] = Field(default_factory=list)
```
- **校验规则**：
  - `env_from_host` 中每一项必须匹配 `^[A-Z_][A-Z0-9_]*$`；非法名称抛出 `FatalExecutionError`。
  - 禁止同名变量同时出现在明文 `env` 与 `env_from_host`（防止误把密钥塞进 `env`）。
  - `HarborRunner` 构建 `TrialAgentConfig` 时，读取 `os.environ.get(var)` 合并进运行时 `env` 传给容器；若 `env_from_host` 中任意变量在宿主机未设置或为空，抛出 `FatalExecutionError(f"Missing required host environment variable: {var}")`。
  - **绝不把解析后的宿主机环境变量值写回 MySQL `eval_runs.agent_config`、`execution.json`、`harbor_result.json` 或日志**。

### 3.3 `TreeJCodeHarborAgent` 离线包安装与 Trace 精度修复
- `TreeJCodeHarborAgent.__init__` 新增参数：
  - `upload_bundle_path: str | None = None`（宿主机 `.tar.gz` 路径，内含 `treejcode-*.whl` 及纯引擎依赖 wheel，不含 `textual`）
  - `python_bin: str = "python3"`
- `setup(environment)` 逻辑：
  - 若提供 `upload_bundle_path`：校验文件存在 → 上传至 `/tmp/treejcode-bundle.tar.gz` → 容器内解压至 `/tmp/treejcode-wheels` 并执行：
    `python3 -m pip install --no-index --find-links /tmp/treejcode-wheels --no-deps /tmp/treejcode-wheels/*.whl`（或 `--no-index --find-links /tmp/treejcode-wheels treejcode`）→ 清理 `/tmp/treejcode-bundle.tar.gz` 与 `/tmp/treejcode-wheels`；
  - 若 `cli_binary == "treejcode"`，使用安装后 PATH 中的 `treejcode` 可执行入口。
- 配套脚本 `scripts/build_treejcode_bundle.py`：
  - 接受 `--treejcode-dir /home/yefei/projects/treeJcode`、`--output /tmp/treejcode-bundle.tar.gz`、`--python-version 3.12`、`--platform manylinux2014_x86_64`（默认匹配 `python:3.12-slim` 容器架构）；
  - 仅打包 `treejcode` wheel 及其 headless 运行必需依赖（`httpx`、`pydantic`、`python-dotenv`、`pyyaml` 及它们的传递依赖，明确排除 `textual` / `rich` / `markdown-it-py` 等 TUI 依赖）。
- `build_atif_trajectory()` 修复：
  - `tool_result` 写入 `observation["results"]` 时，`extra` 同时包含：
    `{"is_error": event.get("is_error", False), "latency_ms": event.get("latency_ms")}`（`None` 时省略）；
  - `llm_response` 若含 `latency_ms`，写入 Harbor `Step` 官方扩展字段 `step["extra"]["latency_ms"]`（因 Harbor 0.28.0 `Step` 模型为 `extra="forbid"`，禁止写顶层未知字段），并在 `src/prismeval/tracer/atif_adapter.py` 中兼容按优先级读取：`step.get("latency_ms") → object_fields(step.get("extra")).get("latency_ms") → (event_latencies or {}).get(turn)`；
  - `_metrics(usage)` 若含 `cache_write_tokens`（或 `cache_creation_input_tokens`），写入 `Metrics.extra["cache_write_tokens"]`（`atif_adapter.py` 第 77 行已读取 `metrics.extra` 并映射至 `TraceSpan.cache_write_tokens`）。

### 3.4 Badcase 聚合与一键沉淀接口

#### 3.4.1 查询 Run 的 Badcase 聚类
- **HTTP**: `GET /api/runs/{run_id}/badcases?failure_tag=<optional>`
- **CLI**: `prismeval badcases <run_id> [--failure-tag <TAG>] [--format table|markdown|json]`
- **Response Schema (`RunBadcasesResponse`)**:
  ```python
  class BadcaseTrialItem(BaseModel):
      trial_id: UUID
      case_id: UUID
      case_external_id: str
      case_title: str
      sample_index: int
      primary_failure_tag: str | None
      failure_tags: list[str]
      evidence_span_ids: list[str]
      attribution_reason: str | None
      duration_ms: int | None
      cost_usd: Decimal


  class BadcaseGroup(BaseModel):
      failure_tag: str  # 未打标失败归为 "Uncategorized"
      count: int
      case_count: int
      trials: list[BadcaseTrialItem]


  class RunBadcasesResponse(BaseModel):
      run_id: UUID
      total_failed_trials: int
      groups: list[BadcaseGroup]  # 按 count 降序、tag 升序排列
  ```

#### 3.4.2 失败 Trial 一键沉淀至回归题集
- **HTTP**: `POST /api/trials/{trial_id}/promote-badcase`
- **CLI**: `prismeval promote-badcase <trial_id> --target-dataset <name:version> [--external-id <custom>] [--format json|markdown]`
- **Request Schema (`PromoteBadcaseRequest`)**:
  ```python
  class PromoteBadcaseRequest(BaseModel):
      target_dataset_name: str = Field(min_length=1, max_length=128)
      target_dataset_version: str = Field(min_length=1, max_length=64)
      external_id: str | None = Field(default=None, min_length=1, max_length=128)
      extra_tags: list[str] = Field(default_factory=list)
  ```
- **行为与幂等语义**：
  1. 校验目标 `trial_id` 存在且已评分且未通过（`overall_passed is False` 或 `status in {FAILED, TIMEOUT}`），否则返回 `409 ConflictError`。
  2. 查找或自动创建 `(target_dataset_name, target_dataset_version)` 对应的 `Dataset`（`metadata.kind = "regression"`）。
  3. 计算目标 `external_id`（默认复用原 `case.external_id`）。若目标 Dataset 中已存在相同 `external_id`，**幂等返回已有 Case**（`created: false`），不抛错、不重复写入。
  4. 新建 Case 时复制原 `case.title`、`prompt`、`input_payload`、`grader_config`，合并去重 `tags`（自动追加 `"badcase"` 及 `f"failure:{primary_failure_tag}"` + `extra_tags`），并在 `input_payload` 的独立元字段 `_badcase_source` 中记录 `{"source_run_id", "source_trial_id", "primary_failure_tag", "evidence_span_ids"}`。
- **Response Schema (`PromoteBadcaseResponse`)**:
  ```python
  class PromoteBadcaseResponse(BaseModel):
      created: bool
      dataset_id: UUID
      dataset_name: str
      dataset_version: str
      case_id: UUID
      external_id: str
      tags: list[str]
  ```

### 3.5 抗位置偏置 Pairwise LLM Judge
- **模块**：`src/prismeval/grader/pairwise.py`
- **CLI**：`prismeval pairwise-diff <baseline_run_id> <candidate_run_id> --rubric "<text>" [--model <m>] [--concurrency 4] [--format markdown|json]`
- **HTTP**：`POST /api/analytics/pairwise-diff`
- **核心契约**：
  - 按 `case.external_id` 配对两个 Run 的代表 Trial（复用 `diff.py` 配对逻辑），加载每个 Trial 的 `patch.diff`（来自 `ArtifactStore`）、最终摘要与关键 Span 摘要，并在送入 Judge 前复用 `safety.redact_sensitive()` 脱敏。
  - 对每一道配对题执行 **两次独立 LLM 调用**：
    - `forward`: `(A = baseline, B = candidate)` → 输出 `winner in {"A", "B", "tie"}` + `reason`
    - `reversed`: `(A = candidate, B = baseline)` → 输出 `winner in {"A", "B", "tie"}` + `reason`
  - **一致性裁决规则**：
    - `forward == "A"` 且 `reversed == "B"` → `verdict = "baseline_win"`, `consistent = True`
    - `forward == "B"` 且 `reversed == "A"` → `verdict = "candidate_win"`, `consistent = True`
    - `forward == "tie"` 且 `reversed == "tie"` → `verdict = "tie"`, `consistent = True`
    - 其余任意组合（如两次都选 `"A"`）→ `verdict = "inconsistent"`, `consistent = False`（明确识别出位置偏置！）
  - **汇总输出 (`PairwiseDiffReport`)**：
    - `matched_case_count`、`candidate_wins`、`baseline_wins`、`ties`、`inconsistent_count`、`consistency_rate`、`net_win_rate = (candidate_wins - baseline_wins) / matched_case_count`、以及逐题明细 `cases: list[PairwiseCaseResult]`。
  - **可测试性**：支持注入 `httpx.AsyncBaseTransport`，确保单元测试 100% 离线确定性覆盖 `candidate_win`、`baseline_win`、`tie`、`inconsistent`（位置偏置触发）与敏感信息脱敏。

---

## 4. 关键边界条件与不变量

1. **架构边界不破坏**：遵守 `AGENTS.md` §4.1 和 §4.2——`tests/unit/test_architecture_boundaries.py` 全绿；除 `harbor_runner.py` 与 `treejcode_agent.py` 外严禁任何模块 `import harbor`。
2. **密钥零落库**：`env_from_host` 解析后的真实值仅存在于内存 `TrialAgentConfig.env` 中传给 Docker 容器，严禁进入 MySQL、`ArtifactStore` JSON 文件或错误异常信息。
3. **离线打包零外网**：`TreeJCodeHarborAgent.setup()` 在 `upload_bundle_path` 模式下使用 `--no-index --find-links`，确保无公网或受限网络容器仍可秒级安装 `treejcode`。
4. **冷热分离不变**：`PairwiseJudgeService` 读取 `patch.diff` 和载荷必须通过 `ArtifactStore`，严禁直接拼本地路径 `open()`。
5. **幂等与并发安全**：`promote-badcase` 遇到并发重复提交同一 `(dataset_id, external_id)` 时捕获唯一约束冲突并返回既有 Case（`created=False`），不返回 500。

---

## 5. 验收标准（必须可自动验证）

交付前必须运行并通过以下全部命令：

```bash
uv run alembic upgrade head
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit -v
(cd web && npm run typecheck && npm run test && npm run build)
uv run pytest tests/integration -m "integration and not docker" -v
uv run pytest tests/integration -m docker -v
```

### 附加端到端验收（真实 `TreeJCode` 接入验证）
1. 打包离线 bundle：
   ```bash
   uv run python scripts/build_treejcode_bundle.py \
     --treejcode-dir /home/yefei/projects/treeJcode \
     --output /tmp/treejcode-bundle.tar.gz
   ```
2. 导入 `coding-bench:v1` 并用真实 `TreeJCode`（搭配 `env_from_host: ["TREEJCODE_API_KEY", "TREEJCODE_BASE_URL", "TREEJCODE_PROVIDER"]`）至少跑通 1 次真实 `coding-bench` 评测，确认：
   - MySQL `eval_runs.agent_config` 中无明文 API Key；
   - `trace_spans` 中存在非零 `latency_ms` 的 `llm_call` 与 `tool_call` Span；
   - `prismeval badcases <run_id>` 与 `prismeval promote-badcase <trial_id> --target-dataset coding-regression:v1` 正常运行且二次执行幂等；
   - `prismeval pairwise-diff` 在离线单测中验证位置偏置识别（`inconsistent`）与反转一致裁决。
