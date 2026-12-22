# AGENTS.md — PrismEval 开发与协作规范

> 本文档是 `PrismEval` 仓库的顶层工程规范。开始设计或修改代码前，请先阅读本文件与 `ARCHITECTURE.md`（涉及 Harbor 适配时同步查阅 `docs/harbor-audit.md`）。

---

## 1. 项目定位与工作流

**PrismEval** 是面向多轮、有状态、带工具副作用 Agent 的离线评测、OTel 轨迹归因与回归门禁平台（全栈异步 Python 后端 + 轻量 React 看板），与自研 Coding Agent **TreeJCode** 构成「构建 → 评测 → 归因 → 回归门禁」闭环。

**分级研发约定**：
1. **S 级（Bug 修复 / 局部调整）**：免写 Spec，补充离线单测或集成测试 → 最小化修复 → 运行 `make check`。
2. **M/L 级（模块新特性 / 评分器扩展 / 跨仓信号对齐）**：
   - 在 `docs/specs/` 下维护单份结构化 Spec（可参考 `docs/specs/TEMPLATE.md`），明确「做什么 / 不做什么」、接口与表结构契约及自动化验收命令，严禁顺手重构无关层级。
   - 若外部依赖（如 Harbor Python API、ATIF 字段、TreeJCode JSONL 轨迹字段）与预期契约不一致，暂停并汇报差异与备选方案，不私自破坏隔离边界。

---

## 2. 仓库目录地图与放置原则

```text
/home/yefei/projects/prismeval/
├── AGENTS.md                   # 本文件：工程规范与架构红线
├── ARCHITECTURE.md             # 六层总架构、领域模型与组件边界
├── Makefile                    # 服务启停、TreeJCode 打包评测、A/B 门禁与测试入口
├── pyproject.toml              # uv 依赖与 ruff / pytest 配置（锁定 Python 3.12）
├── docker-compose.yml          # 本地 MySQL 8.4 (InnoDB) + Redis
├── alembic/                    # 数据库迁移脚本（表结构变更唯一入口）
├── docs/
│   ├── harbor-audit.md         # Harbor 上游源码核实记录
│   ├── reports/                # 生成的 A/B 实验报告（gitignored）
│   └── specs/                  # 模块与特性设计规格（TEMPLATE.md 及历史/新增 Spec）
├── src/prismeval/
│   ├── config.py               # pydantic-settings 统一配置
│   ├── errors.py               # 领域异常体系（FSM/Lease/RateLimit/Timeout 等）
│   ├── cli.py                  # CLI 入口（worker / run / diff / gate / badcases / promote-badcase / pairwise-diff）
│   ├── db/                     # [L1] SQLAlchemy 2.0 async 模型、enums、engine、repositories/
│   ├── storage/                # [L1] ArtifactStore Protocol + local.py（预留 S3 扩展）
│   ├── scheduler/              # [L2] Trial FSM、SKIP LOCKED、Lease/Reaper、Redis Lua 限流、Worker Pool、Pub/Sub
│   ├── runner/                 # [L3] AgentRunner Protocol、registry、mock_runner、harbor_runner、treejcode_agent
│   ├── tracer/                 # [L4] OTel GenAI Span schema、pricing、atif_adapter、event_adapter、冷热 writer/query
│   ├── grader/                 # [L5] BaseGrader Protocol、pipeline、outcome/trajectory/safety/efficiency/llm_judge/attribution/pairwise
│   ├── analytics/              # [L6] Pass@k / Pass^k、A/B Diff + Bootstrap CI、CI 门禁、badcases
│   └── api/                    # FastAPI 薄入口（app.py、deps.py、schemas/、routers/、SSE）
├── web/                        # [L6] React + Vite + Tailwind（Runs / Trial Trace / Compare 三个核心页）
├── benchmarks/                 # coding-bench、safety-bench 与 swebench-verified-12 题集清单
├── scripts/                    # 题库导入、TreeJCode 离线打包、SWE-bench 子集同步与 A/B 实验脚本
├── artifacts/                  # LocalFS 默认冷存储与离线包目录（gitignored）
└── tests/
    ├── conftest.py             # 共享测试夹具
    ├── fixtures/               # treejcode_stub.py（仅作测试桩，严禁用于真实评测）
    ├── unit/                   # 纯离线单测（零外部依赖）
    └── integration/            # 真实 MySQL/Redis/Docker 集成测试（@pytest.mark.integration）
```

**分层放置原则**：
- `db/enums.py` 与 `errors.py` 是全局共享枚举与异常的单点真相源，避免跨层循环导入。
- `api/` 保持极薄（仅做参数校验、Depends 注入、路由分发与响应映射），严禁把业务编排或 SQL 写进 router，确保 API 与 CLI 复用同一套下层服务。
- Redis Lua 限流脚本独立存放在 `src/prismeval/scheduler/lua/*.lua`，不写成长字符串散落在 Python 代码中。

---

## 3. 环境、工具链与标准命令

- **路径与包管理**：保持在 WSL Linux ext4（`/home/yefei/projects/prismeval`），禁跨 `/mnt/c`；严格使用 **`uv`** 管理环境，Python 锁定 **`3.12`**，前端使用 Node 22 + `npm`。
- **常用命令**：

```bash
make up                                                     # 同步依赖 + 启动 MySQL/Redis + Alembic 迁移 + 导入默认题库
make down                                                   # 停止 MySQL + Redis 容器
make check                                                  # 一键运行后端单测 + 前端 typecheck/test/build + ruff 检查
uv run ruff check . && uv run ruff format --check .         # Python 代码静态检查与格式校验
uv run pytest tests/unit -v                                 # 纯离线单元测试（无需 MySQL/Redis/Docker）
uv run pytest tests/integration -m "integration and not docker" -v  # MySQL + Redis 真实集成测试
uv run pytest tests/integration -m docker -v                # Harbor Docker 端到端集成测试
uv run alembic revision --autogenerate -m "<message>"       # 生成数据库迁移脚本
uv run alembic upgrade head                                 # 执行数据库迁移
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
| **L6 分析与入口** | `analytics`, `api`, `cli` | 按需调用下层公开接口 | 绕过下层抽象直接操作底层存储或执行细节 |

### 4.2 Harbor 隔离边界

1. **导入隔离**：全仓**只有** `src/prismeval/runner/harbor_runner.py` 和 `src/prismeval/runner/treejcode_agent.py` 允许 `import harbor`，其余模块不得出现 Harbor 导入或专属类型。
2. **不 fork、不改上游源码**：Harbor 通过 `uv` 锁定版本引入；上游限制与接入契约记录在 `docs/harbor-audit.md`。
3. **单 Trial 调度权归属**：并发与重试完全由 PrismEval `scheduler` 控制，`harbor_runner.py` 每次仅驱动**单个 Trial**，禁止启用 Harbor Job 级批量调度。
4. **复用优先**：轨迹优先转换 ATIF / Headless JSONL，结果优先读取 verifier reward，不重复解析容器裸日志。

### 4.3 TreeJCode 真实评测与凭据边界

- 真实实验必须使用 `harbor` Runner 与真实容器题集（`coding-bench:v1`、`safety-bench:v1`、`swebench-verified-12:v1`、`coding-regression:v1`）；`mock` 与 `tests/fixtures/treejcode_stub.py` 严禁混入真实实验脚本。
- 容器内通过离线 wheelhouse/runtime 包（`--no-index --find-links`）安装 `treejcode`，不直接跨仓 `import treejcode`。
- **凭据零落盘**：配置快照仅记录 `env_from_host` 与 `optional_env_from_host` 的环境变量名；Worker 运行时解析宿主变量并对异常、日志、ATIF 与冷存储产物执行脱敏。
- Badcase 沉淀按目标 Dataset 与 `external_id` 保证并发幂等；Pairwise Judge 在 L6 配对、L5 交换 A/B 顺序双向独立评判，经 `ArtifactStore` 读取并脱敏证据。

### 4.4 禁止重中间件蔓延

禁止引入 `Celery`、`Temporal`、`Taskiq`、`MinIO`、`OpenTelemetry Collector`、`Kafka` 等重型外部中间件。

---

## 5. 核心工程不变量（Invariants）

1. **Trial FSM 单口流转**：所有 `Trial` 状态变更必须经 `scheduler/fsm.py` 校验；抢占时仅对 `trials` 单表执行 `FOR UPDATE SKIP LOCKED`（禁止 JOIN 锁父表），严禁在业务代码直接赋 `trial.status = ...`。
2. **租约与数据库时钟 Fencing 防僵尸写**：Worker 续租、推进状态或写回结果时，SQL `WHERE` 条件必须校验 `lease_owner = :worker_id`、预期状态/attempt 及数据库时钟租约未过期；影响行数为 0 立即抛 `LeaseLostError` 中止写入。
3. **幂等断点续跑**：已达 `SUCCEEDED` 的 Trial 在重试或恢复执行时**绝不重跑**；Reaper 回收超时 Trial 时幂等清理残留容器与资源。
4. **冷热存储严格分离**：大段 Prompt、Tool 输出、Git Patch、ATIF 原文必须经 `ArtifactStore` 写入冷存储，MySQL 仅存可聚合热指标与引用指针；`storage/local.py` 之外严禁硬编码本地产物路径或裸 `open()` 读写 `artifacts/`。
5. **全链路异步 I/O**：DB（`SQLAlchemy 2.0 async` + `aiomysql`）、Redis（`redis.asyncio`）、HTTP（`httpx.AsyncClient`）全异步；同步阻塞调用必须经 `asyncio.to_thread` 隔离。
6. **统一 UTC 与事务隔离**：Python 统一 `datetime.now(timezone.utc)`，MySQL 8.4 字段统一 `DATETIME(6)`，连接固定 `READ COMMITTED`、`+00:00` 与 `utf8mb4_0900_as_cs`。
7. **Alembic 唯一迁移源**：所有表结构变更必须通过 Alembic 迁移脚本，应用代码严禁调用 `Base.metadata.create_all()`。

---

## 6. 编码、测试分级与交付清单

- **编码规范**：Python 模块顶部统一 `from __future__ import annotations` 并补全类型标注；DTO 用 Pydantic v2，跨层接口优先 `typing.Protocol`；核心调度日志携带 `run_id`、`trial_id`、`worker_id`、`attempt`；外部调用显式设置超时并区分可重试/不可重试异常。
- **测试真实性要求**：
  - `tests/unit/`：零外部依赖（无需 MySQL、Redis、Docker、外网或 API Key）。
  - `tests/integration/`：连接真实 MySQL 8.4 与 Redis，**严禁 Mock 核心后端并发机制**（`FOR UPDATE SKIP LOCKED`、租约过期回收与 Fencing 冲突、Redis Lua 原子限流必须在真实服务上实测）。
- **交付前自检**：
  - [ ] 无越层导入，`import harbor` 隔离边界未被破坏
  - [ ] 若改动数据模型，已生成并通过 `uv run alembic upgrade head`
  - [ ] `uv run ruff check .` 与 `uv run ruff format --check .` 全绿
  - [ ] 相关 `pytest` 单测/集成测试与前端 `web` 校验（若涉及前端）全部通过
