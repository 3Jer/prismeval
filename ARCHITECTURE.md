# PrismEval — 总架构与开发计划

> **文档定位**：本项目唯一的顶层架构与演进蓝图，面向后续「架构头脑风暴对话」与「WSL 下 Codex 编码」共享阅读。  
> **代码根目录**：`/home/yefei/projects/prismeval`（务必保持在 WSL Linux ext4 盘，不跨 `/mnt/c`）  
> **联动项目**：自研 Coding Agent **TreeJCode**（参考架构文档位于 Obsidian `coding agent/文档/ch2.md ~ ch15.md`）

---

## 1. 项目定位与核心目标

- **目标岗位**：Agent 平台 / AI 应用 / Agent 工程岗（日常实习与校招/社招通用）。
- **周期约束**：**7 天冲刺**交付可运行、可演示、带真实对比数据的 MVP；拒绝重中间件与过度设计，把工程含金量集中在自己可控的核心机制上。
- **核心叙事闭环**：
  - **TreeJCode** 负责「怎么把一个生产级 Coding Agent 做出来」（Loop、Prompt Cache、五层权限+OS 沙箱、MCP+ToolSearch、两层上下文压缩、记忆与 autoDream、Skill、Hook、SubAgent、Worktree、Team）。
  - **PrismEval** 负责「怎么科学验证、回放归因并持续优化 Agent」——面向**多轮、有状态、带工具副作用**的 Agent 离线/回归评测与轨迹归因平台，终结「凭体感调 Prompt/换模型」的黑盒迭代。

---

## 2. 已拍板的工程决策与技术栈（全栈 Python）

| 维度 | 选型方案 | 决策理由（7 天冲刺 + 高面试 ROI） |
| :--- | :--- | :--- |
| **语言与工程底座** | `Python 3.12+` + `uv` + `FastAPI` + `Pydantic v2` + `httpx (async)` | 现代 Python 异步工程标准 |
| **异步调度与状态机** | **自研 `asyncio` Worker Pool + MySQL 8.4 (InnoDB) 状态机 + Redis** | 砍掉过重的 `Temporal` 与老旧 `Celery`（慎用 `Taskiq`）。亲手实现 `MySQL FOR UPDATE SKIP LOCKED` 队列抢占、有限状态机（FSM）、心跳租约（Lease）防僵尸任务、断点续跑、Redis Lua 令牌桶限流（RPM/TPM）+ Pub/Sub 推 SSE，面试最能深挖底层后端功底 |
| **关系型数据库** | `MySQL 8.4 (InnoDB)` + `SQLAlchemy 2.0 (async)` + `aiomysql` + `Alembic` | 存储题库、Run/Trial 状态机、Span 索引、评分与聚合统计 |
| **冷数据大对象存储** | **抽象 `ArtifactStore` 接口**（7 天默认 **LocalFS JSONL**，预留 S3 兼容实现如 RustFS / SeaweedFS / 云 OSS） | 规避已停更的 MinIO CE，减少常驻组件运维负担，同时保持代码层 S3 兼容与冷热分离 |
| **沙箱与执行底座** | 集成 **`Harbor` (`harbor-framework/harbor`)** 作为**执行后端**（以依赖库形式引入，**不 fork、不改源码**）+ `Docker` | `Harbor` 专精「安全地跑一次」：容器沙箱、Terminal-Bench / SWE-bench 生态、verifier 打分、ATIF 轨迹；PrismEval 只通过其官方扩展点（自定义 `BaseAgent`、单 Trial 执行接口）接入，把精力集中在其上层的平台能力（详见 §3.1 职责边界）。如需修改 Harbor，走上游 PR |
| **可观测标准** | 对齐 **OpenTelemetry GenAI** 语义规范（轻量自采，不上重型 Collector） | 工业标准 Trace 树结构，兼顾规范性与轻量落地 |
| **轻量前端看板** | `React + Vite + Tailwind` | 仅做 3 个高价值页面（任务控制台、Trace 时间轴、A/B Diff 报告），演示质感远胜 Streamlit |
| **本地编排与质量** | `Docker Compose`（仅拉 `MySQL + Redis`）+ `pytest` + `GitHub Actions` | 秒级启动，附带 CI 回归门禁示例 |

---

**Day 8 数据库迁移**采用 `READ COMMITTED` 隔离级别、`utf8mb4_0900_as_cs` 排序规则和 UTC `DATETIME(6)`。Worker 先读取可执行的 Run ID，再用 `FOR UPDATE SKIP LOCKED` 单独锁定 Trial，避免锁住同一 Run 和 Case。续租时用 `NOW(6)` 和 `SYSDATE(6)` 复核租约，防止等锁期间已经到期的 Worker 写回结果。

## 3. 分层总架构（对标 TreeJCode 逐层演进）

PrismEval 按 **6 层、10 个递进模块（M01–M10）** 组织，每层仅依赖下层抽象接口，便于分模块学习、分阶段给 Codex 出 Spec 验收：

```text
Layer 6｜实验对比与交互层（Analytics & UI）                   [M09, M10]
        Pass@k / Pass^k · A/B 版本 Diff(Regression 预警) · CI 门禁 · 3 页轻量 Web UI / CLI
──────────────────────────────────────────────────────────────────────────────────────────
Layer 5｜多维评分与归因层（Grader & Attribution）             [M07, M08]
        确定性验证(复用 Harbor verifier reward / 单测 / 退出码 / 安全红线) · 轨迹规则(轮次/空转/Cache)
        · LLM-as-a-Judge · 失败根因打标
──────────────────────────────────────────────────────────────────────────────────────────
Layer 4｜轨迹可观测与冷热存储层（Tracer & ArtifactStore）     [M06]
        OTel GenAI Span 树: Run → Trial → Turn → LLMCall / ToolCall / CompactEvent / SubAgent
        （由 Harbor ATIF 轨迹 / TreeJCode 事件流转换而来，不重复解析原始日志）
        热数据(指标/Token/耗时/Cache 命中率) → MySQL 8.4 (InnoDB)
        冷数据(大段 Prompt / Tool Output / Git Patch) → ArtifactStore(JSONL)
──────────────────────────────────────────────────────────────────────────────────────────
Layer 3｜沙箱与被测体适配层（Runner & Sandbox）               [M04, M05]
        统一 AgentRunner 协议接口：
        ├── HarborRunner（以 Harbor 为执行后端：Docker 隔离沙箱 + SWE-bench / Terminal-Bench；
        │                  TreeJCode 以 Harbor 自定义 BaseAgent 形式接入）
        └── MockRunner（只用于单测与调度容错验证）
──────────────────────────────────────────────────────────────────────────────────────────
Layer 2｜异步调度与状态机引擎（Scheduler & Control Plane）    [M02, M03] ★ 后端核心
        EvalRun 扇出 M×K Trial · MySQL FOR UPDATE SKIP LOCKED 抢占 · Trial FSM
        心跳租约(Lease)超时回收 · 幂等断点续跑 · 沙箱并发池 · Redis Lua 限流 · SSE 实时进度
──────────────────────────────────────────────────────────────────────────────────────────
Layer 1｜基础设施与领域模型层（Foundation & Domain）          [M01]
        FastAPI + Pydantic v2 + SQLAlchemy 2.0(async) + Alembic + MySQL + Redis + ArtifactStore
```

### 3.1 与 Harbor 的职责边界

> **一句话定位**：Harbor 解决「如何安全地跑一次」；PrismEval 解决「一个团队如何持续、可信、低成本地跑成千上万次，并看懂结果」。

| 维度 | Harbor（执行层，直接复用） | PrismEval（平台层，自研核心） |
| :--- | :--- | :--- |
| **运行形态** | 单机 Job 并发、目录续跑及本地持久化（`--n-concurrent`） | 常驻服务 + 可水平扩展的多 Worker，API / CLI / CI 多入口提交 |
| **调度与容错** | 单单机进程内调度 Trial | MySQL 持久化 Trial FSM、`SKIP LOCKED` 跨进程抢占、心跳租约 + Fencing 防僵尸写入、崩溃后幂等续跑（已完成 Trial 绝不重跑） |
| **资源治理** | 并发数单参数控制 | 全局 Redis Lua 令牌桶（RPM/TPM），多个实验共享同一 API Key 配额；沙箱并发池 |
| **评分** | verifier 产出 reward（结果维度） | 复用其 reward 作为 `outcome`，补齐 `trajectory / safety / efficiency` 三维 + 失败根因归因 + LLM-as-a-Judge |
| **轨迹** | ATIF 原始轨迹记录 | ATIF → OTel GenAI Span 树入库，冷热分离、可查询、可回放 |
| **结果分析** | 单次 Job 的结果汇总 | 跨版本 A/B Diff、Pass@k / Pass^k、显著性检验（Bootstrap CI）、Regression 预警、CI 门禁 |
| **被测对象** | 容器内 CLI Agent | TreeJCode headless CLI 与 coding-bench 容器任务 |

**接入约束**：
1. Harbor 作为 `uv` 依赖引入，锁定版本；PrismEval 代码中仅 `runner/harbor_runner.py` 与 `runner/treejcode_agent.py` 直接 import Harbor，其余模块只依赖 `AgentRunner` 抽象。
2. 调度权在 PrismEval：每次只让 Harbor 执行**单个 Trial**，不使用其 Job 级并发调度，避免两套调度器叠加。
3. 复用优先：轨迹读 ATIF、结果读 verifier reward，不重复造轮子。
4. 需要改 Harbor 的地方（bug / 缺失 hook）一律提上游 PR，本地不维护 patch。

上游能力与调用时序见 [Harbor 0.28.0 审计记录](docs/harbor-audit.md)。

### 3.2 Day 9 真实评测与回归闭环

1. **L1** 迁移 `0002` 清除停用执行方式的 Run 和级联数据，收紧 CHECK 为 `mock`、`harbor`。降级只能恢复约束。无新表，Day 8 隔离级别和 L2 租约机制不变。
2. **L3** Worker 从宿主环境解析 `env_from_host`，只在执行时向容器传值。TreeJCode 从离线 wheelhouse 安装，生成 headless JSONL。密钥不进入 Run 快照、日志或归档。部署步骤见 [README](README.md)。
3. **L4** LLM 耗时依次取 `step.latency_ms`、`step.extra.latency_ms`、同轮事件耗时，零值有效。工具耗时按调用 ID 从观察结果的 `extra` 读取。缓存写入通过 `metrics.extra.cache_write_tokens` 传给 Span。
4. **L6** 复用评分归因，按主失败标签聚合证据。沉淀时把来源写入 `cases.input_payload._badcase_source`，用两个唯一键和事务保存点处理并发创建。重复请求保留首次写入的 Case。
5. **L6 → L5** Diff 和 Pairwise 共享 external_id 配对与代表 Trial 选择。Judge 经 GradeContext 和 ArtifactStore 读取证据，脱敏后交换 A/B 顺序独立评判。汇总保留不一致样本，净胜率的分母为全部配对题。

---

## 4. 核心领域模型与状态机概览

### 4.1 六张核心数据表（Day 9 沿用）
- `datasets`：题库元数据与版本（如 `coding-bench:v1`、`coding-regression:v1`）。
- `cases`：单道评测题（任务描述、沙箱配置/镜像或初始仓库、隐藏验证脚本/断言规则、标签）。
- `eval_runs`：一次评测实验（关联 dataset、目标 Agent 配置快照如 `TreeJCode v1/v2` + 模型参数 + `k` 采样次数、汇总状态）。
- `trials`：最小调度与执行单元（对应 `1 Case × 第 i 次采样`，承载 FSM 状态、Worker 租约 `lease_owner / lease_expires_at`、重试次数、汇总耗时/Token/成本、产物指针 `artifact_prefix`）。
- `trace_spans`：对齐 OTel GenAI 语义的嵌套 Span（`trace_id / span_id / parent_span_id / span_type / name / latency_ms / input_tokens / output_tokens / cache_read_tokens / status / payload_ref`）。
- `grade_results`：多维评分结果（`grader_name / dimension(outcome|trajectory|safety|efficiency) / passed / score / failure_tag / reason`）。

### 4.2 `Trial` 有限状态机（FSM）
```text
PENDING ──(Worker SKIP LOCKED 抢占)──▶ RUNNING ──(执行完成)──▶ GRADING ──▶ SUCCEEDED
   ▲                                      │  │                     │
   └────(租约超时回收 / 可重试异常)────────┘  ├──(超执行上限)──▶ TIMEOUT
                                              ├──(不可重试错误)─▶ FAILED
                                              └──(用户取消)─────▶ CANCELLED
```
- **断点续跑**：Worker 异常崩溃后，后台巡检将 `lease_expires_at < NOW(6)` 且未达重试上限的 `RUNNING/GRADING` Trial 安全重置回 `PENDING`（幂等清理残留容器，已完成的 Trial 绝不重跑，避免重复烧 Token）。

---

## 5. 推荐仓库目录结构

```text
/home/yefei/projects/prismeval/
├── ARCHITECTURE.md               # 本文件：总架构与演进计划
├── pyproject.toml                # uv 依赖与工具配置
├── docker-compose.yml            # MySQL 8.4 (InnoDB) + Redis
├── alembic/                      # 数据库迁移脚本
├── src/prismeval/
│   ├── config.py                 # 环境变量与配置管理
│   ├── api/                      # FastAPI 路由、Schema、SSE 推送
│   ├── db/                       # SQLAlchemy 模型、Session、Repository
│   ├── storage/                  # ArtifactStore 抽象 + LocalFS (预留 S3)
│   ├── scheduler/                # Worker Pool、FSM、SKIP LOCKED、Lease、Redis 限流
│   ├── runner/                   # AgentRunner 接口、harbor_runner（Harbor 执行后端）、treejcode_agent（Harbor BaseAgent）
│   ├── tracer/                   # OTel GenAI Span 解析与冷热写入
│   ├── grader/                   # 插件化评分管道（确定性 / 轨迹 / 安全红队 / LLM Judge + 归因）
│   ├── analytics/                # Pass@k / Pass^k、A/B Diff、Regression 检测
│   └── cli.py                    # CLI 入口与 CI 门禁命令
├── web/                          # 轻量前端（React + Vite + Tailwind，3 个核心页）
├── benchmarks/                   # coding-bench 单步 Harbor 任务
└── tests/                        # pytest 单元与集成测试
```

---

## 6. 7 天冲刺开发计划与每日验收

| 天数 | 对应模块 | 核心开发内容 | 每日可验证验收标准 |
| :--- | :--- | :--- | :--- |
| **Day 1** | L1: M01 | `Docker Compose`（MySQL+Redis）、`uv` + `FastAPI` 骨架、6 张核心表与 Alembic 迁移、`ArtifactStore`（LocalFS）、Dataset/Case/EvalRun CRUD | `pytest` 跑通建题库并创建 `EvalRun`，自动扇出 `M×K` 条 `PENDING` Trial |
| **Day 2** | L2: M02–M03 | `asyncio` Worker Pool + MySQL `SKIP LOCKED` + Trial FSM + 租约心跳与僵尸回收 + 断点续跑 + Redis Lua 令牌桶限流 + SSE 进度流 | Mock Runner 并发跑 30 个 Trial，中途 `kill -9` Worker 重启后零重复续跑，SSE 实时刷新 |
| **Day 3** | L3: M04–M05 | 统一 `AgentRunner` 接口；`HarborRunner` 调用 Harbor 单 Trial 执行接口（并发由 PrismEval 调度层控制，补超时/清场）；TreeJCode 实现为 Harbor 自定义 `BaseAgent` | 一键在隔离容器并发跑通 2~3 道真实编码题，回收 ATIF 轨迹、verifier reward 与 Diff 且无残留容器 |
| **Day 4** | L4: M06 | 将 Harbor ATIF 轨迹 / TreeJCode 事件流转换为对齐 OTel GenAI 语义的嵌套 Span 树；Token/耗时/Prompt Cache 命中率进 MySQL；大 Payload 落 `ArtifactStore` | API 可查任意 Trial 完整嵌套 Trace 树，大段 Prompt/Tool 输出按需懒加载 |
| **Day 5** | L5: M07–M08 | 插件化 Grader：复用 Harbor verifier reward 作为 outcome + 安全红线断言 + 轨迹效率/死循环规则 + LLM-as-a-Judge（Rubric）+ 失败根因自动标签 | Trial 跑完自动进入 `GRADING`，落库四维分数与根因标签（如 `ToolArgError` / `SafetyViolation`） |
| **Day 6** | L6: M09–M10 | `Pass@k / Pass^k` 统计、A/B Run Diff（标红 Regression 退化题与成本变化）、CLI 门禁命令；React+Vite 3 页极简看板 | 前端端到端跑通「发起评测 → 看实时进度 → 回放 Trace 时间轴 → 看 A/B Diff」 |
| **Day 7** | L6: M10 | 准备 2 套题集（SWE/Terminal-Bench 子集 + TreeJCode 安全红队/长上下文专项集），真实跑 **TreeJCode v1 vs v2** 出量化报告；补全单测、CI 门禁、README 与 2 分钟演示录屏 | 拿到真实可复现的 v1 vs v2 提升数据，具备随时现场演示与面试深挖条件 |

*(7 天后可选演进项：M11 **Trace Checkpoint 回放与局部重跑 Mock/Replay**，用于从第 N 轮分叉重跑省 Token 调试。)*

---

## 7. 冲刺后的验收边界

- Day 8 统一 MySQL 8.4、UTC 和租约的数据库时钟校验。
- [Day 9](docs/specs/day9-treejcode-focus-and-eval-loop.md) 聚焦 TreeJCode。主流程使用真实模型与六道容器题，测试桩只服务离线测试。真实报告需记录题集版本、Run ID 和 Agent 配置。
- 保持三个看板页面。失败聚合、沉淀和双向 Judge 由 API 与 CLI 提供。M11 仍留待后续阶段。

---

## 8. 头脑风暴 → Codex 交付约定

每次在头脑风暴对话拍板一个阶段（如 Day 1），需输出结构化 **Codex 任务单（Spec）**，明确包含：
1. 本次目标与明确边界（做什么 / 不做什么）；
2. 精确的目录、文件清单、数据表字段与 Pydantic/API 契约；
3. 可自动运行的验收命令（`pytest` 用例或 `curl` 验证步骤）。
