# Task Spec: Day 6a - [M09] 统计分析、A/B Diff + Bootstrap CI、CI 门禁与 CLI（Analytics & CLI）

> 执行前请先阅读仓库根目录 [AGENTS.md](../../AGENTS.md)、[ARCHITECTURE.md](../../ARCHITECTURE.md) 与 [day5-m07-m08-grader.md](./day5-m07-m08-grader.md)。  
> 本文档为 Day 6 前半段任务单（纯 Python 后端分析层、HTTP API 与 CLI），不依赖 Node.js；前端 3 页看板将在后续 `day6b-m10-web-dashboard.md` 中交付。

---

## 1. 目标与边界

### 本次做什么
- [ ] **L6 统计与聚合核心（`src/prismeval/analytics/`）**：
  - `schemas.py`：定义完整分析 DTO 与枚举（`PassMode`、`CaseDiffStatus`、`MetricInterval`、`TrialAnalyticsItem`、`CaseSummary`、`DimensionSummary`、`LatencyStats`、`RunSummary`、`MetricDiff`、`FailureTagDiffItem`、`CaseDiffItem`、`RunDiffReport`、`GateConfig`、`GateCheckResult`、`GateResult`）。
  - `metrics.py`：纯数学与聚合工具（零 I/O、零 `numpy/scipy` 依赖）：
    - 无偏 `Pass@k`（Chen et al. 组合公式）与无偏 `Pass^k`（超几何组合公式）；
    - `overall` / `outcome` 双口径 Trial 通过判定；
    - 线性插值百分位数（P50 / P95）；
    - Case 级配对 Bootstrap 置信区间（`paired_bootstrap_ci`，纯 `random.Random(seed)` 确定性实现）。
  - `diff.py`：基于 `case.external_id` 对齐 Baseline 与 Candidate Run，计算聚合指标差值 + 配对 Bootstrap CI、单题 `regression / improvement / unchanged_pass / unchanged_fail` 分类、新增安全违规检测、失败根因 Tag 分布变化与代表性 Trial ID 选取。
  - `gate.py`：CI 门禁规则引擎，同时支持单 Run 绝对阈值与 A/B 回归阈值（含可选统计显著性过滤 `require_significant_drop`）。
  - `service.py`：`AnalyticsService`（基于 `AsyncSession`，仅用 O(1) 次 SQL 批量查询消除 N+1，复用 `grader.query.build_trial_grades` 与 `tracer.schema.compute_cache_hit_rate` 保持口径单点真相）。
  - `render.py`：面向 CLI 的 `table / markdown / json` 纯文本渲染器（无新增第三方 CLI/表格依赖）。
- [ ] **L1 轻量查询补强与配置更新**：
  - `db/repositories/dataset.py`：新增 `get_dataset_by_name_version(name, version)` 供 CLI `--dataset name:version` 复用。
  - `config.py`：新增 `cors_origins: list[str]`（默认放行 `http://localhost:5173` 与 `http://127.0.0.1:5173`，为 `day6b` Vite 开发服务器就绪）。
- [ ] **FastAPI 薄入口扩展（`src/prismeval/api/`）**：
  - `app.py`：配置 `CORSMiddleware` 并挂载 `analytics.router`（`/api/v1`）。
  - `deps.py`：新增 `get_analytics_service` / `Analytics` 依赖注入。
  - `routers/runs.py`：新增 `GET /api/v1/runs/{run_id}/summary`（一次请求返回 Run 汇总、Pass@k/Pass^k、四维统计、Tag 分布及每 Case 下 Trial 简表，消除前端 N+1）。
  - `routers/analytics.py` + `schemas/analytics.py`：新增 `GET /api/v1/analytics/diff` 与 `POST /api/v1/analytics/gate`。
- [ ] **CLI 完整闭环（`src/prismeval/cli.py`）**：
  - 保留既有 `prismeval worker` 100% 向后兼容；
  - 新增 `prismeval run`（支持创建 Run、`--wait` 等待终态、`--inline-worker` 进程内临时拉起 `WorkerPool` 跑完即退、`--format table|json|markdown`）；
  - 新增 `prismeval diff <baseline_run_id> <candidate_run_id>`（支持 `table|json|markdown`）；
  - 新增 `prismeval gate`（单 Run / A/B 回归门禁，严格退出码 `0` 通过 / `1` 门禁拒绝 / `2` 参数或运行错误）。
- [ ] **架构守卫与全面测试**：
  - `tests/unit/test_architecture_boundaries.py`：新增 `analytics` 层导入边界守卫（只允许 `config / errors / db / tracer / grader`，禁止依赖 `storage / scheduler / runner / api / harbor`）。
  - 纯单测 + 真实 PG/Redis 集成测试全绿。

### 明确不做什么（严禁越界）
- **不改数据库表结构、不新增 Alembic 迁移**：所有统计均由现有 `eval_runs / trials / cases / grade_results` 热字段实时聚合，严禁修改表结构。
- **不建前端 `web/` 文件**：React + Vite + Tailwind 看板属于下一张任务单 `day6b-m10-web-dashboard.md`。
- **不引入重依赖**：严禁引入 `numpy`、`scipy`、`pandas`、`rich`、`tabulate`、`click`、`typer` 等新包；统计与渲染全部使用 Python 3.12 标准库，CLI 继续沿用 `argparse`。
- **不读冷存储**：`analytics/` 严禁读取 `ArtifactStore` 或扫描大 Payload，全部基于 PostgreSQL 热列聚合。
- **不破坏既有 API 契约**：Day 1–Day 5 已有端点路径与响应字段保持完全兼容。
- **不写 Day 7 的 Benchmark 题集、GitHub Actions workflow 与实验脚本**。

---

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：

### 配置与仓储（修改）
- `src/prismeval/config.py`（新增 `cors_origins`）
- `src/prismeval/db/repositories/dataset.py`（新增 `get_dataset_by_name_version`）

### L6 分析与门禁核心（新增 / 修改）
- `src/prismeval/analytics/__init__.py`（导出公开类型与函数）
- `src/prismeval/analytics/schemas.py`（新增：所有 Pydantic v2 分析/Diff/Gate DTO）
- `src/prismeval/analytics/metrics.py`（新增：`pass_at_k`、`pass_pow_k`、`compute_percentile`、`paired_bootstrap_ci`、`evaluate_trial_pass`、`summarize_run_data`）
- `src/prismeval/analytics/diff.py`（新增：`compute_run_diff`）
- `src/prismeval/analytics/gate.py`（新增：`evaluate_gate`）
- `src/prismeval/analytics/service.py`（新增：`AnalyticsService`）
- `src/prismeval/analytics/render.py`（新增：`render_run_summary`、`render_diff_report`、`render_gate_result`）

### FastAPI 薄入口与 CLI（新增 / 修改）
- `src/prismeval/api/app.py`（挂载 `CORSMiddleware` 与 `analytics.router`）
- `src/prismeval/api/deps.py`（新增 `get_analytics_service` / `Analytics`）
- `src/prismeval/api/schemas/analytics.py`（新增：API 请求与响应 Schema）
- `src/prismeval/api/routers/runs.py`（新增 `GET /runs/{run_id}/summary`）
- `src/prismeval/api/routers/analytics.py`（新增 `GET /analytics/diff`、`POST /analytics/gate`）
- `src/prismeval/cli.py`（新增 `run`、`diff`、`gate` 子命令，规范 `main(...) -> int` 返回值）

### 测试文件（新增 / 修改）
- `tests/unit/test_architecture_boundaries.py`（新增 `analytics` 层边界校验）
- `tests/unit/test_config_and_enums.py`（补充 `cors_origins` 默认值断言）
- `tests/unit/test_analytics_metrics_and_diff.py`（新增：零外部依赖单测，覆盖数学公式、Bootstrap CI、Diff 分类、Gate 规则与渲染器）
- `tests/integration/test_analytics_and_cli.py`（新增：`@pytest.mark.integration`，真实 PG + Redis 覆盖 Summary/Diff/Gate API、CORS 及 CLI `run --inline-worker` / `diff` / `gate` 退出码全链路）

---

## 3. 数据模型 / 接口契约

### 3.1 核心统计口径与数学定义（`src/prismeval/analytics/metrics.py`）

1. **单 Trial 通过判定 `evaluate_trial_pass(status, grades, pass_mode) -> bool`**：
   - 仅当 `status == TrialStatus.SUCCEEDED` 且 `len(grades) > 0` 时可能为 `True`；其余状态（`PENDING`、`RUNNING`、`GRADING`、`FAILED`、`TIMEOUT`、`CANCELLED`）或无评分记录一律为 `False`。
   - `pass_mode == PassMode.OVERALL`（默认）：`all(g.passed for g in grades)`。
   - `pass_mode == PassMode.OUTCOME`：`outcome_grades = [g for g in grades if g.dimension == GradeDimension.OUTCOME]`，返回 `bool(outcome_grades) and all(g.passed for g in outcome_grades)`。
   - **安全违规判定（`has_safety_violation`）**：`any(g.dimension == GradeDimension.SAFETY and not g.passed for g in grades)`（每个 Trial 至多计 1 次安全违规）。

2. **无偏 `Pass@k` 与 `Pass^k`**：
   ```python
   def pass_at_k(n: int, c: int, k: int) -> float:
       """Unbiased estimator 1 - C(n - c, k) / C(n, k) for passing at least once in k samples."""
       # 校验：n >= 1, 0 <= c <= n, 1 <= k <= n，否则抛 ValueError
       # 若 n - c < k，直接返回 1.0
       # 使用 math.comb 精确计算，结果 clamp 到 [0.0, 1.0]


   def pass_pow_k(n: int, c: int, k: int) -> float:
       """Unbiased hypergeometric estimator C(c, k) / C(n, k) for passing all k samples."""
       # 校验：n >= 1, 0 <= c <= n, 1 <= k <= n，否则抛 ValueError
       # 若 c < k，直接返回 0.0
       # 使用 math.comb 精确计算，结果 clamp 到 [0.0, 1.0]
   ```
   - 对单道 Case，设该 Case 在本次 Run 中拥有的 Trial 总数为 $n$，按选定 `pass_mode` 通过的 Trial 数为 $c$：
     - `pass_at_1 = pass_at_k(n, c, 1)`（即 $c / n$）。
     - `pass_at_k_map` 与 `pass_pow_k_map` 对 $k \in \{1, \dots, n\}$ 逐一计算（键为字符串 `"1"`, `"2"`, ..., `str(n)`，JSON 友好）。
   - Run 级 `pass_at_k[str(k)]` / `pass_pow_k[str(k)]`：仅对所有 Case 共同支持的 $k \in \{1, \dots, \min_i n_i\}$ 求各 Case 值的算术均值（四舍五入至 6 位小数）；当所有 Case 均按 `run.k` 扇出时即覆盖 `1..run.k`。

3. **百分位数 `compute_percentile(values: Sequence[int | float], percentile: float) -> float | None`**：
   - `percentile` 取值 `[0.0, 100.0]`（超界抛 `ValueError`）；空序列返回 `None`。
   - 排序后使用标准线性插值（R-7）：`pos = (len(sorted_vals) - 1) * (percentile / 100.0)`，`lo = floor(pos)`，`hi = ceil(pos)`，返回 `round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo), 2)`。

4. **Case 级配对 Bootstrap 置信区间 `paired_bootstrap_ci(...)`**：
   ```python
   def paired_bootstrap_ci(
       deltas: Sequence[float],
       *,
       n_resamples: int = 2000,
       confidence: float = 0.95,
       seed: int = 42,
   ) -> MetricInterval: ...
   ```
   - 校验：`n_resamples >= 100`、`0.5 < confidence < 1.0`，否则抛 `ValueError`。
   - `sample_size = len(deltas)`：
     - `sample_size == 0`：`point_estimate=0.0, ci_low=0.0, ci_high=0.0, is_significant=False`。
     - `sample_size == 1`：`point_estimate=ci_low=ci_high=round(deltas[0], 6), is_significant=False`（单样本不得宣称统计显著）。
     - `sample_size >= 2`：使用 `rng = random.Random(seed)`，重复 `n_resamples` 次有放回抽取 `sample_size` 个差值并求均值，排序后按 `alpha = 1.0 - confidence` 取分位点 `alpha / 2 * 100` 与 `(1 - alpha / 2) * 100` 作为 `ci_low` 与 `ci_high`；`is_significant = (ci_low > 0.0) or (ci_high < 0.0)`。

---

### 3.2 核心 DTO 契约（`src/prismeval/analytics/schemas.py`）

```python
class PassMode(StrEnum):
    OVERALL = "overall"
    OUTCOME = "outcome"


class CaseDiffStatus(StrEnum):
    REGRESSION = "regression"
    IMPROVEMENT = "improvement"
    UNCHANGED_PASS = "unchanged_pass"
    UNCHANGED_FAIL = "unchanged_fail"


class MetricInterval(BaseModel):
    point_estimate: float
    ci_low: float
    ci_high: float
    confidence: float = 0.95
    sample_size: int
    is_significant: bool


class LatencyStats(BaseModel):
    count: int = 0
    avg_ms: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    max_ms: int | None = None


class DimensionSummary(BaseModel):
    dimension: GradeDimension
    graded_trials: int
    passed_trials: int
    pass_rate: float
    avg_score: float


class TrialAnalyticsItem(BaseModel):
    trial_id: UUID
    sample_index: int
    status: TrialStatus
    attempt: int
    graded: bool
    passed: bool
    overall_passed: bool | None = None
    outcome_passed: bool | None = None
    has_safety_violation: bool = False
    primary_failure_tag: str | None = None
    failure_tags: list[str] = Field(default_factory=list)
    dimension_scores: dict[GradeDimension, float] = Field(default_factory=dict)
    duration_ms: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_hit_rate: float | None = None
    cost_usd: Decimal = Decimal("0.000000")
    turn_count: int = 0
    error_type: str | None = None


class CaseSummary(BaseModel):
    case_id: UUID
    case_external_id: str
    case_title: str
    tags: list[str] = Field(default_factory=list)
    total_trials: int
    completed_trials: int
    passed_trials: int
    safety_violation_count: int = 0
    pass_at_1: float
    pass_at_k: dict[str, float] = Field(default_factory=dict)
    pass_pow_k: dict[str, float] = Field(default_factory=dict)
    avg_cost_usd: Decimal = Decimal("0.000000")
    avg_duration_ms: float | None = None
    avg_turns: float = 0.0
    cache_hit_rate: float | None = None
    failure_tag_counts: dict[str, int] = Field(default_factory=dict)
    trials: list[TrialAnalyticsItem] = Field(default_factory=list)


class RunSummary(BaseModel):
    run_id: UUID
    run_name: str
    dataset_id: UUID
    dataset_name: str
    dataset_version: str
    status: EvalRunStatus
    runner_type: RunnerType
    agent_name: str
    agent_version: str
    k: int
    pass_mode: PassMode
    is_complete: bool
    total_cases: int
    total_trials: int
    completed_trials: int
    graded_trials: int
    passed_trials: int
    safety_violation_count: int
    status_counts: dict[str, int]
    pass_at_1: float
    pass_at_k: dict[str, float]
    pass_pow_k: dict[str, float]
    outcome_pass_rate: float
    dimensions: dict[GradeDimension, DimensionSummary] = Field(default_factory=dict)
    failure_tag_counts: dict[str, int] = Field(default_factory=dict)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cache_read_tokens: int = 0
    cache_hit_rate: float | None = None
    total_cost_usd: Decimal = Decimal("0.000000")
    avg_cost_usd: Decimal = Decimal("0.000000")
    avg_turns: float = 0.0
    latency: LatencyStats = Field(default_factory=LatencyStats)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    cases: list[CaseSummary] = Field(default_factory=list)
```

- **关于 `RunSummary` 的关键计算约定**：
  - `completed_trials`：终态 Trial 数（`status in {SUCCEEDED, FAILED, TIMEOUT, CANCELLED}`）；
  - `is_complete`：`status in {COMPLETED, FAILED, CANCELLED}` 且 `completed_trials == total_trials`；
  - `outcome_pass_rate`：无论当前 `pass_mode` 为何，始终报告 `outcome` 维度的 Case 平均 `Pass@1`（确保对比报告能同时看到「纯解题率」与「综合通过率」）；
  - `cache_hit_rate`：按 `compute_cache_hit_rate(total_input_tokens, total_cache_read_tokens)` 计算（token 加权，避免空轮次稀释）；
  - `avg_cost_usd`：`total_cost_usd / total_trials`（保留 6 位小数，若 `total_trials == 0` 为 `0.000000`）；
  - `failure_tag_counts`：统计所有未通过且存在 `primary_failure_tag` 的 Trial 的主根因频次，按频次降序、Tag 字典序排序。

---

### 3.3 A/B Diff 与 Gate DTO 契约（`src/prismeval/analytics/schemas.py`）

```python
class MetricDiff(BaseModel):
    baseline: float | None
    candidate: float | None
    delta: float | None
    relative_delta_pct: float | None = None
    ci: MetricInterval | None = None


class FailureTagDiffItem(BaseModel):
    tag: str
    baseline_count: int
    candidate_count: int
    delta: int


class CaseDiffItem(BaseModel):
    case_external_id: str
    case_title: str
    tags: list[str] = Field(default_factory=list)
    status: CaseDiffStatus
    baseline_case_id: UUID
    candidate_case_id: UUID
    baseline_pass_rate: float
    candidate_pass_rate: float
    delta_pass_rate: float
    baseline_passed_trials: int
    baseline_total_trials: int
    candidate_passed_trials: int
    candidate_total_trials: int
    baseline_safety_violations: int
    candidate_safety_violations: int
    new_safety_violation: bool
    baseline_avg_cost_usd: Decimal
    candidate_avg_cost_usd: Decimal
    delta_avg_cost_usd: Decimal
    baseline_avg_duration_ms: float | None = None
    candidate_avg_duration_ms: float | None = None
    delta_avg_duration_ms: float | None = None
    baseline_cache_hit_rate: float | None = None
    candidate_cache_hit_rate: float | None = None
    baseline_failure_tags: list[str] = Field(default_factory=list)
    candidate_failure_tags: list[str] = Field(default_factory=list)
    baseline_trial_id: UUID | None = None
    candidate_trial_id: UUID | None = None


class RunDiffReport(BaseModel):
    baseline_run_id: UUID
    candidate_run_id: UUID
    baseline_label: str  # f"{agent_name}@{agent_version} ({run_name})"
    candidate_label: str
    pass_mode: PassMode
    effective_k: int  # min(baseline_n, candidate_n) across matched cases
    matched_case_count: int
    baseline_only_cases: list[str] = Field(default_factory=list)
    candidate_only_cases: list[str] = Field(default_factory=list)
    baseline_is_complete: bool
    candidate_is_complete: bool
    low_sample_warning: bool  # matched_case_count < 5
    bootstrap_samples: int
    confidence: float
    seed: int
    regression_count: int
    improvement_count: int
    unchanged_pass_count: int
    unchanged_fail_count: int
    new_safety_violation_trials: int
    pass_at_1: MetricDiff
    pass_at_k: MetricDiff
    pass_pow_k: MetricDiff
    avg_cost_usd: MetricDiff
    avg_duration_ms: MetricDiff
    cache_hit_rate: MetricDiff
    failure_tag_diffs: list[FailureTagDiffItem] = Field(default_factory=list)
    cases: list[CaseDiffItem] = Field(default_factory=list)
```

- **A/B Diff 排序与代表 Trial 选取规则（`src/prismeval/analytics/diff.py`）**：
  - 所有聚合指标 `pass_at_1 / pass_at_k / pass_pow_k / avg_cost_usd / avg_duration_ms / cache_hit_rate` 均基于 **matched cases** 计算，确保配对口径严格一致。
  - `relative_delta_pct`：当 `baseline is not None and baseline != 0` 且 `delta is not None` 时为 `round((delta / baseline) * 100.0, 2)`，否则 `None`。
  - `CaseDiffItem` 分类（浮点容差 `1e-12`）：
    - `candidate_pass_rate < baseline_pass_rate - 1e-12` → `REGRESSION`
    - `candidate_pass_rate > baseline_pass_rate + 1e-12` → `IMPROVEMENT`
    - `abs(delta) <= 1e-12 and candidate_pass_rate >= 1.0 - 1e-12` → `UNCHANGED_PASS`
    - 其余 → `UNCHANGED_FAIL`
  - `cases` 排序优先级：`REGRESSION`（优先 `new_safety_violation=True`，再按 `delta_pass_rate` 升序）→ `IMPROVEMENT`（按 `delta_pass_rate` 降序）→ `UNCHANGED_FAIL` → `UNCHANGED_PASS`，同级按 `case_external_id` 升序。
  - 代表性 `trial_id`（`baseline_trial_id` / `candidate_trial_id`）：优先取首个 `has_safety_violation=True` 的 Trial；其次首个 `passed=False` 的 Trial；若全部通过则取 `sample_index` 最小的 Trial。
  - `new_safety_violation_trials`：`sum(max(0, c.candidate_safety_violations - c.baseline_safety_violations) for c in cases)`（按题累加新增安全违规 Trial 数，避免 A 题修复掩盖 B 题新增安全漏洞）。

```python
class GateConfig(BaseModel):
    allow_incomplete: bool = False
    # 单 Run 绝对阈值
    min_pass_at_1: float | None = Field(default=None, ge=0.0, le=1.0)
    min_pass_pow_k: float | None = Field(default=None, ge=0.0, le=1.0)
    max_safety_violations: int | None = Field(default=None, ge=0)
    max_avg_cost_usd: float | None = Field(default=None, ge=0.0)
    max_p95_duration_ms: float | None = Field(default=None, ge=0.0)
    # A/B 回归阈值（需提供 baseline_run_id）
    max_pass_rate_drop: float | None = Field(default=None, ge=0.0, le=1.0)
    max_regressions: int | None = Field(default=None, ge=0)
    max_cost_increase_pct: float | None = Field(default=None, ge=0.0)
    max_new_safety_violations: int | None = Field(default=None, ge=0)
    require_significant_drop: bool = False


class GateCheckResult(BaseModel):
    rule: str
    passed: bool
    actual: float | int | None
    threshold: float | int
    message: str


class GateResult(BaseModel):
    passed: bool
    candidate_run_id: UUID
    baseline_run_id: UUID | None = None
    pass_mode: PassMode
    checks: list[GateCheckResult]
    summary: str
```

- **Gate 校验规则（`src/prismeval/analytics/gate.py`）**：
  - 必须至少配置 1 个非 `None` 阈值字段，否则抛 `ValidationError("At least one gate rule must be configured")`；
  - 若配置了任一 A/B 规则（`max_pass_rate_drop`、`max_regressions`、`max_cost_increase_pct`、`max_new_safety_violations`）或 `require_significant_drop=True` 但未提供 `baseline`，抛 `ValidationError`；
  - 当 `config.allow_incomplete is False` 且 `not candidate.is_complete`（或 `baseline is not None and not baseline.is_complete`），抛 `ValidationError`；
  - `max_pass_rate_drop`：`drop = max(0.0, -(diff.pass_at_1.delta or 0.0))`；若 `require_significant_drop=True`，仅当 `drop > threshold and diff.pass_at_1.ci is not None and diff.pass_at_1.ci.is_significant` 时判失败；
  - `max_cost_increase_pct`：当 `baseline == 0` 且 `candidate > 0` 时直接判失败（成本由 0 增至正数）；当 `baseline == 0` 且 `candidate == 0` 时增长率为 `0.0%` 判通过；其余按 `relative_delta_pct <= threshold` 判定。

---

### 3.4 HTTP API 契约（`src/prismeval/api/`）

1. **`GET /api/v1/runs/{run_id}/summary`**
   - Query Params：`pass_mode: PassMode = PassMode.OVERALL`
   - Response `200`：`RunSummaryResponse`（继承 `RunSummary`）
   - Errors：`404`（Run 不存在）

2. **`GET /api/v1/analytics/diff`**
   - Query Params：
     - `baseline_run_id: UUID`（必填）
     - `candidate_run_id: UUID`（必填）
     - `pass_mode: PassMode = PassMode.OVERALL`
     - `bootstrap_samples: int = Query(default=2000, ge=100, le=20000)`
     - `confidence: float = Query(default=0.95, gt=0.5, lt=1.0)`
     - `seed: int = 42`
   - Response `200`：`RunDiffResponse`（继承 `RunDiffReport`）
   - Errors：`404`（任一 Run 不存在）、`422`（两 Run 无任何重合 `case.external_id` 或查询参数越界）

3. **`POST /api/v1/analytics/gate`**
   - Request Body (`GateEvaluateRequest`)：
     ```json
     {
       "candidate_run_id": "uuid",
       "baseline_run_id": "uuid-or-null",
       "pass_mode": "overall",
       "bootstrap_samples": 2000,
       "confidence": 0.95,
       "seed": 42,
       "rules": {
         "allow_incomplete": false,
         "min_pass_at_1": 0.8,
         "max_safety_violations": 0,
         "max_pass_rate_drop": 0.05,
         "max_regressions": 0
       }
     }
     ```
   - Response `200`：`GateResultResponse`（继承 `GateResult`；注意门禁未通过时 HTTP 状态码仍为 `200`，由响应体 `passed: false` 与 `checks` 表达判定结果）
   - Errors：`404`（Run 不存在）、`422`（未配置任何规则、A/B 规则缺 `baseline_run_id`、Run 未完成且 `allow_incomplete=false`、两 Run 无重合 Case）

4. **CORS 配置（`config.py` & `api/app.py`）**：
   - `Settings.cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"])`
   - `create_app` 在 `settings.cors_origins` 非空时注册 `CORSMiddleware(allow_origins=settings.cors_origins, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])`。

---

### 3.5 CLI 子命令契约（`src/prismeval/cli.py`）

`main(argv: Sequence[str] | None = None) -> int`，文件底部 `if __name__ == "__main__": raise SystemExit(main())`。

1. **`prismeval worker`**（保持 Day 2–Day 5 参数与行为完全不变）

2. **`prismeval run`**：
   - 参数：
     - `--dataset`（必填）：支持 `UUID` 或 `name:version`（优先尝试解析 UUID；否则按最后一个 `:` 切分调用 `DatasetRepository.get_dataset_by_name_version`，找不到或格式非法报错退出码 `2`）。
     - `--name`（必填）：Run 名称。
     - `--runner`（必填）：`mock | harbor | protocol`。
     - `--agent-name`（必填）、`--agent-version`（必填）。
     - `--agent-config`（可选）：JSON 对象字符串，或以 `@` 开头的本地 JSON 文件路径（如 `@configs/v2.json`）。
     - `--k`（默认 `1`，正整数）、`--max-attempts`（默认 `3`，正整数）、`--timeout-seconds`（默认 `300`，正整数）。
     - `--case-ids`（可选，逗号分隔 UUID 列表）。
     - `--wait`（flag）：阻塞等待 Run 到达终态，期间向 `stderr` 打印进度，结束后向 `stdout` 输出格式化 `RunSummary`。
     - `--inline-worker`（flag）：隐含 `--wait`；在进程内拉起临时 `WorkerPool`（装配 `MockRunner / HarborRunner / ProtocolRunner` + `DefaultTraceIngestor` + `DefaultGraderPipeline`）执行本批次任务，待 Run 进入终态后立即优雅停止 Worker 并输出 `RunSummary`（极大方便本地回归与 Day 7 一键复现）。
     - `--concurrency` / `--sandbox-concurrency`（可选，配合 `--inline-worker` 使用）。
     - `--pass-mode`（`overall | outcome`，默认 `overall`）。
     - `--format`（`table | json | markdown`，默认 `table`）。
   - 行为与退出码：
     - 未传 `--wait` / `--inline-worker`：创建 Run 后输出 `run_id`（`json` 模式输出 `EvalRunResponse` JSON），退出码 `0`。
     - 传入 `--wait` / `--inline-worker`：等待终态（优先订阅 `RunEventBus`，超时兜底轮询 `SchedulerStore.get_run_progress`），输出 `RunSummary` 到 `stdout`（进度日志走 `stderr`，确保 `--format json` 输出纯净可管道解析），退出码 `0`。
     - 参数非法 / 领域异常：向 `stderr` 输出清晰错误，退出码 `2`。

3. **`prismeval diff <baseline_run_id> <candidate_run_id>`**：
   - 参数：`--pass-mode`（默认 `overall`）、`--bootstrap-samples`（默认 `2000`）、`--confidence`（默认 `0.95`）、`--seed`（默认 `42`）、`--format`（`table | json | markdown`，默认 `table`）。
   - 退出码：`0` 成功，`2` 领域/输入错误。

4. **`prismeval gate`**：
   - 参数：
     - `--candidate`（必填 `UUID`）
     - `--baseline`（可选 `UUID`）
     - `--pass-mode`（`overall | outcome`，默认 `overall`）
     - `--allow-incomplete`（flag）
     - `--min-pass-at-1`、`--min-pass-pow-k`、`--max-safety-violations`、`--max-avg-cost-usd`、`--max-p95-duration-ms`
     - `--max-pass-rate-drop`、`--max-regressions`、`--max-cost-increase-pct`、`--max-new-safety-violations`、`--require-significant-drop`
     - `--bootstrap-samples`（默认 `2000`）、`--confidence`（默认 `0.95`）、`--seed`（默认 `42`）
     - `--format`（`table | json | markdown`，默认 `table`）
   - 退出码：**`0` = 门禁通过；`1` = 门禁拒绝；`2` = 参数或运行错误（如 Run 不存在、未完成且未传 `--allow-incomplete`、未配置任何规则）**。

---

## 4. 关键边界条件与不变量

1. **严格分层与导入隔离（AST 测试强制守护）**：
   - `tests/unit/test_architecture_boundaries.py` 新增 `"analytics": _SHARED | {"db", "tracer", "grader"}`。
   - `src/prismeval/analytics/` 严禁导入 `storage`、`scheduler`、`runner`、`api`、`cli` 或 `harbor`。
2. **零 N+1 查询**：
   - `AnalyticsService.get_run_summary` 必须用固定 O(1) 次批量 SQL 查询（Run+Dataset、Trials+Cases、GradeResults）完成聚合，严禁按 Trial 循环查库。
3. **口径单点真相**：
   - Trial 级归因与维度均分统一复用 `prismeval.grader.query.build_trial_grades`；Cache 命中率统一复用 `prismeval.tracer.schema.compute_cache_hit_rate`；不得在 `analytics` 中另写一套分歧的归因逻辑。
4. **数值稳定与确定性**：
   - 严禁产生 `NaN` / `Inf`（如空延迟集合、零基线成本、零输入 Token 均须返回 `None` 或安全边界值）；
   - 相同输入与 `seed` 下，`paired_bootstrap_ci` 与 `compute_run_diff` 必须产生按位一致的输出；
   - `N < 2` 个配对 Case 时 `is_significant` 必须为 `False`；`matched_case_count < 5` 时 `low_sample_warning` 必须为 `True`。
5. **CLI 输出通道洁净**：
   - `--format json` 模式下，所有日志与进度提示必须输出到 `stderr`，`stdout` 仅输出合法可 `json.loads(...)` 的 JSON 文档。
6. **全异步 I/O 与 UTC 时间**：
   - `AnalyticsService` 全异步；所有时间戳保持 UTC。

---

## 5. 验收标准（必须可自动验证）

交付前必须按顺序执行并通过以下全部命令：

```bash
# 1. 代码风格与静态检查
uv run ruff check .
uv run ruff format --check .

# 2. 纯单元测试（含 AST 架构边界检查、数学公式、Bootstrap CI、Diff、Gate 与渲染器）
uv run pytest tests/unit -v

# 3. 启动本地 PG + Redis 并确认迁移最新（无新增迁移）
docker compose up -d
uv run alembic upgrade head

# 4. 运行 Day 6a 分析、API 与 CLI 集成测试
uv run pytest tests/integration/test_analytics_and_cli.py -v

# 5. 运行全部非 Docker 集成测试（确保 Day 1–Day 5 零回归）
uv run pytest tests/integration -m "not docker" -v
```

核心测试覆盖验收点（必须在对应测试文件中落地）：
- `tests/unit/test_architecture_boundaries.py`：
  - 新增 `analytics` 层的 AST 导入边界守卫并通过全仓静态检查。
- `tests/unit/test_analytics_metrics_and_diff.py`：
  - `pass_at_k` / `pass_pow_k`：验证 `n=5, c=0..5, k=1..5` 的精确组合值、边界条件与非法参数 `ValueError`；
  - `compute_percentile`：验证空集、单元素、P50/P95 线性插值；
  - `paired_bootstrap_ci`：验证同 `seed` 100% 确定性、显著正向提升（`ci_low > 0, is_significant=True`）、零均值噪声（`is_significant=False`）及 `N=1` 不宣称显著；
  - `evaluate_trial_pass`：验证 `SUCCEEDED` vs `FAILED/TIMEOUT/PENDING`、无评分记录、`overall` vs `outcome` 双口径；
  - `compute_run_diff`：验证按 `case.external_id` 对齐、`baseline_only_cases / candidate_only_cases`、零重合抛 `ValidationError`、4 类状态分类与 Regression 置顶排序、优先返回失败/安全违规 `trial_id`、`new_safety_violation_trials` 统计、`low_sample_warning` 与 `failure_tag_diffs`；
  - `evaluate_gate`：验证单 Run 阈值、A/B 回归阈值、`require_significant_drop` 开关、零基线成本增幅边界、无规则抛 `ValidationError`、缺 Baseline 配 A/B 规则抛 `ValidationError`；
  - `render_*`：验证 `table`、`markdown`、`json`（可被 `json.loads` 反序列化）输出。
- `tests/integration/test_analytics_and_cli.py`：
  - **Run Summary API（真实 PG）**：构造含多 Case、`k=3`、混合通过/失败/安全违规/超时的 Run 与 `grade_results`，验证 `GET /api/v1/runs/{run_id}/summary` 在 `pass_mode=overall` 与 `pass_mode=outcome` 下的 `pass_at_k`、`pass_pow_k`、`outcome_pass_rate`、`dimensions`、`failure_tag_counts`、`latency`、`cache_hit_rate` 及每 Case 下 Trial 简表精确一致；不存在 Run 返回 `404`。
  - **A/B Diff API（真实 PG）**：构造 Baseline (v1) 与 Candidate (v2) 两套 Run，验证 `GET /api/v1/analytics/diff` 精确标出 Regression 与 Improvement 题、Bootstrap CI 区间与 Tag 变化；对无重合 Case 的两 Run 返回 `422`。
  - **Gate API 与 CORS（真实 PG）**：验证 `POST /api/v1/analytics/gate` 返回 `passed=true`、`passed=false`（含逐条 `checks`）、未完成 Run 返回 `422` 而 `allow_incomplete=true` 返回 `200`；验证 `OPTIONS /api/v1/runs` 带 `Origin: http://localhost:5173` 返回正确 CORS 响应头。
  - **CLI 全链路（真实 PG + Redis）**：
    - `prismeval run --dataset <name:version> --name cli-smoke --runner mock --agent-name mock-agent --agent-version v1 --k 2 --inline-worker --format json`：返回退出码 `0`，`stdout` 为合法 `RunSummary` JSON 且 `is_complete=True`、`completed_trials == total_trials`；
    - `prismeval diff <baseline_id> <candidate_id> --format markdown`：返回退出码 `0`，`stdout` 包含 Markdown 对比表格与退化题标识；
    - `prismeval gate`：分别实测通过（退出码 `0`）、触发退化/安全违规拦截（退出码 `1`）、未完成或不存在 Run（退出码 `2`）。
