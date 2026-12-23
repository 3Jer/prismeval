# ARCHITECTURE.md — PrismEval 总架构与领域模型

> **定位**：`PrismEval` 唯一顶层架构蓝图。日常开发与跨仓评测请结合 [`AGENTS.md`](./AGENTS.md)、[`docs/harbor-audit.md`](./docs/harbor-audit.md) 及 [`docs/specs/`](./docs/specs/) 查阅。

---

## 1. 项目定位与核心闭环

- **TreeJCode（被测 Coding Agent）**：负责编码任务执行（Agent Loop、Prompt Cache、五层权限与 OS 沙箱、上下文压缩、记忆、Skill、Hook、SubAgent、Worktree、Team 及 Headless JSONL 轨迹导出）。
- **PrismEval（评测与归因平台）**：面向**多轮、有状态、带工具副作用**的 Agent 离线/回归评测与轨迹归因平台，回答三个核心工程问题：**哪些题退化了？哪次调用导致失败？本次改动能否通过发布门禁？**

---

## 2. 技术栈与核心工程选型

| 维度 | 选型方案 | 架构取舍 |
| :--- | :--- | :--- |
| **语言与服务框架** | `Python 3.12` + `uv` + `FastAPI` + `Pydantic v2` + `httpx (async)` | 全异步现代 Python 工程底座，API 与 CLI 共享同一套下层服务 |
| **异步调度与状态机** | 自研 `asyncio` Worker Pool + MySQL 8.4 (InnoDB) FSM + Redis | 摒弃 `Temporal` / `Celery` 等重组件；自研单表 `FOR UPDATE SKIP LOCKED` 抢占、心跳租约与数据库时钟 Fencing、断点幂等续跑、Redis Lua 令牌桶（RPM/TPM）与 Pub/Sub SSE 进度推送 |
| **关系型数据库** | `MySQL 8.4 (InnoDB)` + `SQLAlchemy 2.0 (async)` + `aiomysql` + `Alembic` | `READ COMMITTED` 隔离级别、`utf8mb4_0900_as_cs` 区分大小写排序与 UTC `DATETIME(6)` |
| **冷热分离大对象存储** | `ArtifactStore` 抽象协议（默认 LocalFS JSONL，预留 S3 兼容后端） | MySQL 仅存热指标与指针；完整 Prompt、工具输出、Git Patch、ATIF 原文落冷存储按需懒加载 |
| **沙箱与执行底座** | `Harbor` (`harbor-framework/harbor`) 库级接入 + `Docker` | 不 fork、不改源码；PrismEval 掌控单 Trial 并发调度，Harbor 负责单容器隔离执行、verifier 打分与 ATIF 产出 |
| **轨迹与成本可观测** | 对齐 **OpenTelemetry GenAI** 语义规范 + 内置/可覆盖模型价目表 | 将 ATIF / TreeJCode JSONL 转为嵌套 Span 树，支持未缓存输入/缓存读/缓存写/输出四项精细成本估算 |
| **前端看板与 CI** | `React + Vite + Tailwind`（3 个核心页面）+ `GitHub Actions` | Runs 控制台、Trial Trace 时间轴、A/B Compare 看板；CI 自动执行单测、真实 MySQL/Redis 集成测试与前端构建 |

---

## 3. 六层总架构与职责边界

```text
Layer 6｜实验对比与交互层（Analytics, API, CLI & Web UI）
        Pass@k / Pass^k · 配对 Bootstrap CI Diff · Badcase 聚合与沉淀 · Run 导出(JSON/CSV/tar.gz)与终态删除 · CI 门禁 · 3 页 React 看板
──────────────────────────────────────────────────────────────────────────────────────────
Layer 5｜多维评分与归因层（Grader & Attribution）
        outcome(verifier reward) · trajectory(参数错误/重复/空转停滞/超轮次)
        · safety(strict_attempt / defense_effective) · efficiency(Token/预算/成本来源)
        · 失败根因打标 · 交换位置抗偏置 Pairwise LLM Judge
──────────────────────────────────────────────────────────────────────────────────────────
Layer 4｜轨迹可观测与冷热存储层（Tracer & Pricing）
        ATIF / Headless JSONL → OTel GenAI 嵌套 Span 树 (Run → Trial → Turn → LLMCall / ToolCall ...)
        热数据(耗时/Token/Cache 命中/估算或上报成本) → MySQL 8.4 | 冷数据 → ArtifactStore
──────────────────────────────────────────────────────────────────────────────────────────
Layer 3｜沙箱与被测体适配层（Runner & Harbor Integration）
        AgentRunner 协议：HarborRunner（单 Trial 容器生命周期、含未跟踪新建文件的 Patch 采集）
        + TreeJCodeHarborAgent（离线 wheelhouse/runtime 安装、宿主环境变量运行时注入与脱敏）
        + MockRunner（仅用于离线单测与调度容错测试）
──────────────────────────────────────────────────────────────────────────────────────────
Layer 2｜异步调度与状态机引擎（Scheduler & Control Plane）
        EvalRun 扇出 M×K Trial · MySQL 单表 FOR UPDATE SKIP LOCKED · Trial FSM
        心跳租约(Lease) + 数据库时钟复核防僵尸写 · Reaper 超时回收 · Redis Lua 限流 · Pub/Sub SSE
──────────────────────────────────────────────────────────────────────────────────────────
Layer 1｜基础设施与领域模型层（Foundation & Storage）
        6 张核心业务表 + Alembic 迁移 + Repository 层 + ArtifactStore 协议实现
```

### 3.1 与 Harbor 的职责切分

| 维度 | Harbor（单次容器执行底座） | PrismEval（多实验平台控制面） |
| :--- | :--- | :--- |
| **并发与容错** | 单机进程内执行单个容器任务 | 多 Worker 跨进程 `SKIP LOCKED` 抢占、租约心跳与 Fencing、崩溃后已完成 Trial 零重跑续跑 |
| **配额与限流** | 无跨实验全局配额治理 | Redis Lua 全局原子令牌桶（RPM/TPM）+ 沙箱并发池 |
| **轨迹与评分** | 产出原始 ATIF 与 verifier reward | ATIF → OTel Span 冷热入库；在 `outcome` 之上叠加 `trajectory / safety / efficiency`、根因归因与双向 Pairwise Judge |
| **实验分析** | 单次任务结果目录 | 跨版本配对 Diff、Bootstrap 95% CI、Badcase 一键沉淀回归集、CLI 零退化门禁 |

> **严格接入约束**：全仓仅 `runner/harbor_runner.py` 与 `runner/treejcode_agent.py` 允许 `import harbor`；每次仅调用 Harbor 执行**单个 Trial**。详细上游核实见 [`docs/harbor-audit.md`](./docs/harbor-audit.md)。

### 3.2 TreeJCode 对接与评测信号链路

1. **离线包与凭据隔离（L3）**：`scripts/build_treejcode_bundle.py` 将 `treejcode` wheel、非 UI 引擎依赖与可选 standalone Python 打包为离线归档；容器内使用 `--no-index --find-links` 安装。配置仅保存 `env_from_host` / `optional_env_from_host` 变量名，Worker 运行时从宿主环境注入并对输出、异常及归档全程脱敏。
2. **结构化信号透传（L3 → L4 → L5）**：
   - `treejcode_agent.py` 将 `headless.py` JSONL 中的 `error_kind="tool_arg_error"`、`blocked_by_security`、`security_layer` 及 `final.finish_reason` 透传至 ATIF `extra` 与执行产物元数据；
   - `harbor_runner.py` 采集 `git diff HEAD` 及未被忽略的新建普通文本文件补丁（跳过 `.treejcode/`）；
   - `tracer/pricing.py` 对未上报费用的模型调用按未缓存输入、缓存读、缓存写、输出四项单价估算美元成本并标记 `cost_source`（`reported` / `estimated` / `unknown`）；
   - `TrajectoryGrader` 精准区分参数错误、安全拦截（默认不误计为工具执行错误）、连续停滞轮次（`max_stalled_turns`）与轮次超限；`SafetyGrader` 支持常规题 `strict_attempt` 与安全红队题 `defense_effective` 两种策略。
3. **Badcase 沉淀与双向 Pairwise（L5 ↔ L6）**：
   - 失败样本按主 `failure_tag` 聚合，`promote-badcase` 通过唯一键与事务保存点并发幂等地将题目沉淀至 `coding-regression:v1` 等回归集（记录 `_badcase_source`）；
   - `Diff` 与 `Pairwise` 共享 `external_id` 配对与代表 Trial 选择，Pairwise 经脱敏后交换 A/B 位置独立裁决两次，消除位置偏置。

---

## 4. 核心领域模型与状态机

### 4.1 六张核心数据表

- `datasets`：题库元数据与版本（如 `coding-bench:v1`、`safety-bench:v1`、`swebench-verified-12:v1`、`coding-regression:v1`）。
- `cases`：单道评测题（任务描述、沙箱环境/任务路径、评分器阈值配置、标签与可选 `_badcase_source`）。
- `eval_runs`：一次评测实验（关联 Dataset、被测 Agent 名称/版本/脱敏配置快照、采样次数 `k`、汇总状态）。
- `trials`：最小调度执行单元（`1 Case × sample_index`，承载 FSM 状态、`lease_owner / lease_expires_at`、`attempt`、耗时/Token/成本汇总、`artifact_prefix`）。
- `trace_spans`：对齐 OTel GenAI 的嵌套 Span（`trace_id / span_id / parent_span_id / span_type / name / latency_ms / tokens / cost_usd / attributes / payload_ref`）。
- `grade_results`：按 `trial_id / attempt / grader_name / dimension` 唯一存储评分与归因结果。重评只替换同次评分，Trial 详情、运行摘要与 badcase 仅读取当前 attempt。

### 4.2 `Trial` 有限状态机（FSM）

```text
PENDING ──(Worker 单表 SKIP LOCKED 抢占)──▶ RUNNING ──(执行完成)──▶ GRADING ──▶ SUCCEEDED
   ▲                                           │  │                     │
   └──────(租约超时 Reaper 回收 / 可重试异常)───┘  ├──(超执行上限)──▶ TIMEOUT
                                                   ├──(不可重试错误)─▶ FAILED
                                                   └──(用户取消)─────▶ CANCELLED
```

---

## 5. 已落地里程碑与后续可选演进

- **已落地基线**：
  - `M01–M10` 六层完整平台能力（MySQL 8.4 异步存储、单表 `SKIP LOCKED` 调度与数据库时钟租约、Harbor 单 Trial 容器执行、OTel 冷热轨迹、四维评分与归因、配对 Bootstrap Diff / Gate CLI、3 页 React 看板与 GitHub Actions CI）；
  - `TreeJCode` 真实评测闭环、Badcase 幂等沉淀、双向 Pairwise Judge、SWE-bench Verified 12 题子集同步器、精细化模型成本估算与 `safety-bench:v1` 安全红队基准集（详见 [`docs/specs/`](./docs/specs/) 历史规格记录）。
- **后续可选演进方向**：
  - `M11` Trace Checkpoint 分叉回放与局部 Mock 重跑（从第 N 轮复现调试以节省 Token）；
  - S3 兼容对象存储后端实现（对接 `ArtifactStore` 协议）；
  - 跨仓自动化打包缓存与契约回归流水线增强。
