# AGENTS.md — PrismEval 开发与协作规范

> 本文档是 PrismEval 仓库面向 Codex 及所有 AI Coding Agent 的**唯一顶层开发规范**。每次开始实现任务前必须先阅读本文件与 `ARCHITECTURE.md`。

---

## 1. 项目定位与开工阅读顺序

**PrismEval** 是一个面向多轮、有状态、带工具副作用 Agent 的离线/回归评测与轨迹归因平台（全栈 Python 后端 + 轻量 React 看板），与自研 Coding Agent **TreeJCode** 形成「构建 → 评测 → 归因 → 迭代」闭环。

**每次开工前必做**：
1. 通读 `ARCHITECTURE.md`，确认全局 6 层架构、领域模型与 7 天演进边界、Day 8 数据库迁移约定和 Day 9 TreeJCode 评测闭环。
2. 阅读当前任务对应的 Spec 文件（位于 `docs/specs/`），**严格只实现 Spec 中「做什么」范围的内容**，不提前写后续天的代码，也不顺手重构无关模块。
3. 涉及 Harbor 接入时，先阅读 `docs/harbor-audit.md`（若尚未生成，须先核实上游源码再编码）。

---

## 2. 仓库目录地图与放置约定

```text
/home/yefei/projects/prismeval/
├── AGENTS.md                   # 本文件：Agent 开发规范
├── ARCHITECTURE.md             # 顶层架构与 7 天演进蓝图
├── pyproject.toml              # uv 依赖与 ruff / pytest 配置
├── .python-version             # 锁定 Python 3.12
├── docker-compose.yml          # 仅拉起 MySQL 8.4 (InnoDB) + Redis
├── alembic/                    # 数据库迁移脚本（所有表变更必须走迁移）
├── docs/
│   ├── harbor-audit.md         # Harbor 上游源码核实记录
│   └── specs/                  # 每日/每模块任务单（TEMPLATE.md + dayX-*.md）
├── src/prismeval/
│   ├── config.py               # pydantic-settings 统一配置
│   ├── errors.py               # 领域异常体系（FSM/Lease/RateLimit/Timeout 等）
│   ├── cli.py                  # CLI 入口（worker / run / diff / gate / badcases / promote-badcase / pairwise-diff）
│   ├── db/                     # [L1] SQLAlchemy 2.0 async 模型、enums、engine、repositories/
│   ├── storage/                # [L1] ArtifactStore Protocol + local.py（预留 s3.py）
│   ├── scheduler/              # [L2] Trial FSM、SKIP LOCKED、Lease/Reaper、Redis Lua 限流、Worker Pool、Pub/Sub
│   ├── runner/                 # [L3] AgentRunner Protocol、registry、mock_runner、harbor_runner、treejcode_agent
│   ├── tracer/                 # [L4] OTel GenAI Span schema、atif_adapter、event_adapter、冷热 writer/query
│   ├── grader/                 # [L5] BaseGrader Protocol、pipeline、outcome/trajectory/safety/llm_judge/attribution/pairwise
│   ├── analytics/              # [L6] Pass@k / Pass^k、A/B Diff + Bootstrap CI、CI 门禁、badcases
│   └── api/                    # FastAPI 薄入口（app.py、deps.py、schemas/、routers/、SSE）
├── web/                        # [L6] React + Vite + Tailwind（仅 3 个核心页面，Day 6 起建）
├── benchmarks/                 # coding-bench 容器题集
├── scripts/                    # 导入 coding-bench、构建离线包、运行真实 A/B 实验
├── artifacts/                  # LocalFS 默认冷存储目录（gitignored）
└── tests/
    ├── conftest.py             # 共享测试夹具
    ├── fixtures/               # treejcode_stub.py 仅作测试桩
    ├── unit/                   # 纯单测（零外部依赖）
    └── integration/            # 真实 MySQL/Redis 集成测试（@pytest.mark.integration）
```

**分层文件放置原则**：
- `db/enums.py` 与 `errors.py` 是全局共享类型与异常的单点真相源，避免层间循环 import。
- `api/` 保持极薄（仅做参数校验、Depends 注入、路由分发与响应映射），禁止把业务编排或 SQL 写进 router，确保 API 与 CLI 复用同一套下层逻辑。
- Redis Lua 限流脚本独立存放在 `src/prismeval/scheduler/lua/*.lua`，不写成长字符串散落在 Python 代码中。

---

## 3. 环境、工具链与标准命令

- **路径约束**：仓库位于 WSL Linux ext4（`/home/yefei/projects/prismeval`），禁止跨 `/mnt/c` 读写或运行代码。
- **Python 与包管理**：严格使用 **`uv`** 管理依赖与虚拟环境，Python 版本由 `.python-version` 锁定为 **`3.12`**。**禁止**使用裸 `pip install` 或系统 Python。
- **本地基础设施**：通过 `docker compose up -d` 启动 MySQL 8.4 (InnoDB) 与 Redis，不引入额外常驻中间件。

常用标准命令：

```bash
# 依赖同步与环境初始化
uv sync

# 启动/停止本地 MySQL + Redis
docker compose up -d
docker compose down

# 数据库迁移
uv run alembic revision --autogenerate -m "<message>"
uv run alembic upgrade head

# 代码检查与格式化（提交前必跑）
uv run ruff check .
uv run ruff format --check .

# 运行测试
uv run pytest tests/unit                      # 纯单测（无需 MySQL/Redis）
uv run pytest tests/integration               # 集成测试（需 MySQL + Redis）
uv run pytest                                 # 全量测试
```

---

## 4. 硬性架构红线（不可违背）

### 4.1 六层严格单向依赖

| 层级 | 包路径 | 允许依赖的内部包 | 严禁依赖 |
| :--- | :--- | :--- | :--- |
| **L1 基础与领域** | `db`, `storage` | `config`, `errors` | L2–L6、`api`、`cli` |
| **L2 调度与状态机** | `scheduler` | `config`, `errors`, `db`, `storage`, `runner.base`(仅协议), `tracer`(接口), `grader.base`(仅协议) | 具体 Runner 实现（`harbor_runner` 等）、`api`、`analytics` |
| **L3 执行适配** | `runner` | `config`, `errors`, `storage` | `scheduler`, `db`, `api`, `analytics` |
| **L4 轨迹可观测** | `tracer` | `config`, `errors`, `db`, `storage` | `scheduler`, `runner`, `grader`, `api` |
| **L5 评分与归因** | `grader` | `config`, `errors`, `db`, `storage`, `tracer` | `scheduler`, `runner`, `api`, `analytics` |
| **L6 分析与入口** | `analytics`, `api`, `cli` | 按需调用下层公开接口 | 绕过下层抽象直接操作底层实现细节 |

### 4.2 Harbor 集成隔离边界

1. **导入隔离**：全仓**只有** `src/prismeval/runner/harbor_runner.py` 和 `src/prismeval/runner/treejcode_agent.py` 允许 `import harbor`。其他任何模块不得出现 `harbor` 导入或 Harbor 专属类型。
2. **不 fork、不改源码**：Harbor 通过 `uv` 锁定版本引入；如发现上游缺陷或缺失扩展点，记录到 `docs/harbor-audit.md`，本地不维护 patch。
3. **单 Trial 粒度调用**：并发调度权完全归 PrismEval `scheduler` 所有；`harbor_runner.py` 每次仅驱动**单个 Trial**，禁止把批量并发调度交给 Harbor Job。
4. **复用优先**：轨迹优先读 ATIF，结果优先读 verifier reward，不重复解析容器裸日志。

### Day 9 TreeJCode 评测边界

- 真实评测使用 `harbor` 和 `coding-bench:v1`，`mock` 仅用于单测和调度容错验证。禁止在真实实验脚本中引用测试桩。
- 按 [README](README.md) 打包 TreeJCode headless wheelhouse。容器内仅通过 `--no-index --find-links` 安装，宿主机依赖仍由 uv 管理。
- 配置快照只记录 `env_from_host` 中的凭据变量名。Worker 运行时解析，异常、日志和产物不得泄漏解析值。仅允许可信人员向持有凭据的 Worker 提交配置和任务。
- LLM 耗时写入 ATIF `Step.extra.latency_ms`，工具耗时写入结果的 `extra`。保留顶层耗时和事件流兼容读取。
- Badcase 沉淀复用 Dataset 和 Case，按目标题集与 external_id 保证并发幂等。Pairwise 在 L6 配对、L5 双向独立裁决，冷数据经 ArtifactStore 读取并脱敏。不得引入 M11 录制回放。

### 4.3 禁止重中间件蔓延

禁止擅自引入 `Celery`、`Temporal`、`Taskiq`、`MinIO`、`OpenTelemetry Collector`、`Kafka` 等重组件。调度、状态机、租约、限流、冷热存储与 Trace 采集必须坚持自研轻量方案。

---

## 5. 核心工程不变量（Invariants）

1. **Trial FSM 单口流转**：所有 `Trial` 状态变更必须经由 `scheduler/fsm.py` 校验合法流转，抢占时仅对 `trials` 单表执行 `FOR UPDATE SKIP LOCKED`，禁止通过 JOIN 一并锁定父表。禁止在业务代码中直接 `trial.status = ...` 绕过状态机。
2. **租约与 Fencing 防僵尸写**：Worker 对已抢占的 Trial 进行心跳续租、状态推进或结果回写时，SQL `WHERE` 条件**必须携带** `lease_owner = :worker_id`（及预期状态/租约未过期校验）；若影响行数为 0，立即抛出 `LeaseLostError` 并中止写入，严禁覆盖已被 Reaper 回收重派的任务。
3. **幂等断点续跑**：`SUCCEEDED` 的 Trial 在重试或恢复执行时**绝对不可重跑**，避免重复消耗 LLM Token；Reaper 回收超时 Trial 时需幂等清理残留容器/资源。
4. **冷热存储严格分离**：完整 Prompt、Tool stdout/stderr、Git Patch、ATIF 原文等大对象**必须**经由 `ArtifactStore` 写入（落 LocalFS JSONL 或未来 S3），MySQL 8.4 (InnoDB) `trace_spans` / `trials` 仅存可聚合的热字段与指针（`payload_ref` / `artifact_prefix`）。`storage/local.py` 之外严禁硬编码本地存储路径或直接 `open()` 读写产物目录。
5. **全异步 I/O**：DB（`SQLAlchemy 2.0 async` + `aiomysql`）、Redis（`redis.asyncio`）、HTTP（`httpx.AsyncClient`）全链路异步。若调用同步阻塞库（如部分 Harbor/Docker API），必须通过 `asyncio.to_thread` 隔离，禁止阻塞事件循环。
6. **统一 UTC 时间**：所有时间戳统一使用 `datetime.now(timezone.utc)`，MySQL 8.4 (InnoDB) 字段统一使用 `DATETIME(6)`（`UTCDateTime`）。数据库连接使用 `READ COMMITTED`、`+00:00` 与 `utf8mb4_0900_as_cs`。
7. **迁移唯一真理**：所有数据库表结构变更必须伴随 Alembic 迁移脚本，生产/应用代码路径严禁调用 `Base.metadata.create_all()`。

---

## 6. 编码与测试规范

### 6.1 编码风格

- 所有 Python 模块顶部统一使用 `from __future__ import annotations`，补全类型标注。
- DTO 与配置校验统一使用 **Pydantic v2**；跨层抽象接口优先使用 `typing.Protocol`（便于结构化子类型与测试替身）。
- 核心调度与执行日志必须携带结构化上下文字段：`run_id`、`trial_id`、`worker_id`、`attempt`。
- 禁止吞异常（裸 `except:`）；外部调用（LLM / Docker / Harbor）必须设置显式超时并区分「可重试异常」与「不可重试异常」。

### 6.2 测试分级与真实性要求

- **单元测试（`tests/unit/`）**：零外部依赖（不依赖 MySQL、Redis、Docker、外网、LLM API Key），覆盖 FSM 合法/非法流转、Pass@k / Pass^k 数学计算、ATIF → OTel 转换、Grader 规则、ArtifactStore 路径防穿越等。
- **集成测试（`tests/integration/`）**：使用 `@pytest.mark.integration` 标记，连接 `docker-compose.yml` 提供的真实 MySQL 8.4 (InnoDB) 与 Redis，并在每个用例间做好库/键清理隔离。
- **禁止虚假 Mock**：集成测试中**严禁 Mock 掉核心后端机制**——`FOR UPDATE SKIP LOCKED` 并发互斥、租约超时回收与 Fencing 冲突、Redis Lua 原子限流必须在真实 MySQL / Redis 上实测通过。

---

## 7. Spec 驱动交付与异常升级协议

1. **严守范围**：每次只完成当前 Spec（`docs/specs/dayX-*.md`）要求的功能与验收用例；未在 Spec 中要求的功能不要猜测提前实现。
2. **遇冲突即停**：如果发现 Spec 契约与 `ARCHITECTURE.md` 冲突，或外部依赖（如 Harbor 实际 Python API、ATIF 字段）与假设不一致，**立即停止并明确汇报差异与备选方案**，不要私自魔改接口或绕过约束。
3. **交付前自检清单**：
   - [ ] 无越层 import，Harbor 隔离边界未被破坏
   - [ ] 若改动数据模型，已生成并通过 `uv run alembic upgrade head`
   - [ ] `uv run ruff check .` 与 `uv run ruff format --check .` 全绿
   - [ ] 本次 Spec 要求的所有 `pytest` 用例与验证命令全部通过
   - [ ] 回复中清晰列出新增/修改文件、执行的验收命令及实际输出摘要
