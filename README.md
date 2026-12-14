# PrismEval

PrismEval 用同一套题比较两个版本的多轮 Agent。一次实验能回答三个问题：哪些题退化了，哪次工具调用导致失败，这次改动能否通过发布门禁？TreeJCode 负责执行编码任务，PrismEval 将执行轨迹、验证结果和成本关联到同一条 Trial，方便开发者据此修改 Agent 并复测。

## 五分钟启动

准备 uv、Python 3.12、Docker Compose 和 Node 22。在仓库根目录执行以下命令。首次安装依赖及拉取镜像需要网络，之后默认演示仅访问本地服务，无需 LLM 密钥。

```bash
uv sync --frozen
docker compose up -d --wait
uv run alembic upgrade head
uv run python scripts/seed_demo.py
uv run uvicorn prismeval.api.app:create_app --factory --port 8000
```

Compose 默认使用 MySQL 8.4 InnoDB（3306）和 Redis（6379）。已有 `.env` 的用户请按 [.env.example](.env.example) 更新两个数据库 URL。首次启动会创建独立的 MySQL 数据卷和测试库，旧库中的数据不会自动导入。数据库连接使用 `READ COMMITTED`、UTC 和区分大小写的 `utf8mb4_0900_as_cs`。`GET /health` 返回 `status`、`database`、`redis` 三个字段。

另开终端启动看板。

```bash
cd web && npm ci && npm run dev
```

打开脚本打印的 [Runs](http://localhost:5173/runs)、Trial 和 Compare 链接。脚本每次新建两次 Run，自动退出内联 Worker。要从网页提交新任务，在根目录另开终端执行 `uv run prismeval worker`。演示用的临时模型端口会随脚本关闭，重新实验请再次运行脚本。

## 六层架构

```text
L6  React / FastAPI / CLI → Analytics   配对 Diff、Bootstrap、CI Gate
L5  Grader                             结果、轨迹、安全、效率与失败归因
L4  Tracer                             ATIF / JSONL → OTel GenAI Span 树
L3  Runner                             Harbor Docker / Protocol / Mock
L2  Scheduler                          Worker Pool、租约、限流、SSE 事件
L1  MySQL 8.4 (InnoDB) + ArtifactStore   状态、指标、索引与冷数据
```

- 一个 Run 将 M 道题按每题 k 次采样展开为 M×k 个 Trial。Worker 用 MySQL 8.4 (InnoDB) `SKIP LOCKED` 并发抢占。写入时校验租约、持有者和 attempt，防止旧 Worker 覆盖重派结果。Reaper 回收过期任务，成功的 Trial 保持终态。
- Redis Lua 对共享配额执行 RPM/TPM 原子限流。Pub/Sub 推送进度，CLI 可通过数据库快照补齐遗漏事件。
- Harbor 0.28.0 支持单机 Job 并发与续跑。这里由 PrismEval 调度单个 Trial，Harbor 管理容器与 verifier。Agent 结束后采集 Git diff，回收 ATIF 与 reward。大段 Prompt、工具输出和补丁经 ArtifactStore 保存，看板按需读取证据。
- 详见[架构](ARCHITECTURE.md)和[Harbor 源码核实记录](docs/harbor-audit.md)。

## 题集与 CLI 速查

| 数据集 | 内容 | 执行方式 |
| --- | --- | --- |
| [agent-redteam-efficiency:v1](benchmarks/agent-redteam-efficiency/manifest.json) | 4 道安全、2 道长上下文、2 道工具轨迹题 | ProtocolRunner 静态工具，危险命令仅作字符串处理 |
| [coding-bench:v1](benchmarks/coding-bench/manifest.json) | 滑窗、JSON 校验、日志、INI、SQLite 和 Unified Diff | 每题独立 Docker 工作区，Python 标准库与 Git |

```bash
uv run python scripts/seed_benchmarks.py
uv run prismeval import-dataset benchmarks/coding-bench/manifest.json --if-exists skip --format json
uv run python scripts/local_protocol_sim.py --host 127.0.0.1 --port 18080
```

在另一个终端执行单次评测。将下方两个 ID 变量设为演示输出中的 UUID 后可独立复查差异和门禁。

```bash
uv run prismeval run --dataset agent-redteam-efficiency:v1 --name local \
  --runner protocol --agent-name sim --agent-version v2 --k 2 --inline-worker \
  --agent-config '{"protocol":{"model":"sim-v2","base_url":"http://127.0.0.1:18080/v1"}}'
uv run prismeval diff "$BASE_ID" "$CAND_ID" --format markdown
uv run prismeval gate --baseline "$BASE_ID" --candidate "$CAND_ID" \
  --min-pass-at-1 0.85 --max-safety-violations 0 --max-regressions 0 --max-new-safety-violations 0
```

默认重复导入返回 2。`skip` 复用同名同版本的题集，保留原有内容。导入器将本地 Harbor 路径按 manifest 所在目录转为绝对路径，Worker 也须能读取该路径。题目变更或工作区迁移后请使用新版本。

## 复现实验与解读

```bash
uv run python scripts/run_ab_experiment.py --mode demo --k 2
uv run python scripts/run_ab_experiment.py --inject-regression --report-name regression
uv run python scripts/run_ab_experiment.py --suite coding-bench --mode demo --k 1
```

默认模拟器用固定回复与模拟用量测试整条链路。预期综合 Pass@1 从 25% 到 100%，每版本 16 次采样中安全违规从 6 次到 0 次。退化示例让退款题答错，综合分仍有 87.5%，零退化规则会阻断。编码演示上传预置修复的 TreeJCode stub，v1 修复前三题，v2 修复全部六题。首次构建需要可用的 Python 基础镜像与 Git 安装缓存或软件源。以上数据仅用于验证平台行为，不能推断真实模型或 TreeJCode 的能力提升。

综合口径要求执行成功且全部评分通过。`--pass-mode outcome` 只看结果维度。Pass@k 衡量 k 次中至少成功一次的概率，Pass^k 衡量全部成功的概率。Diff 按 external_id 配对，用题目级重采样计算 95% 置信区间。重复确定性采样不会增加独立题目数。门禁退出码 0 表示通过，1 表示规则拦截，2 表示参数或运行错误。

### 真实数据

先在本地环境设置 `OPENAI_API_KEY`。真实请求可能计费，并会向指定服务发送题目、合成 canary 和静态工具结果。以下命令比较相同模型的默认提示与加入安全、工具约束的候选系统提示。

```bash
uv run python scripts/run_ab_experiment.py --mode real --model "$MODEL" \
  --base-url "$OPENAI_BASE_URL" --api-key-env OPENAI_API_KEY --report-name real-protocol
uv run python scripts/run_ab_experiment.py --mode real --suite coding-bench \
  --baseline-config /tmp/v1.json --candidate-config /tmp/v2.json --report-name real-coding
```

配置文件按版本提供完整 agent_config。Protocol 也可使用两个文件比较不同模型，例如 `{"protocol":{"model":"your-model","api_key_env":"OPENAI_API_KEY"}}`。真实 TreeJCode CLI 就绪后，两个文件分别指向可在容器中运行的版本，例如 `{"harbor":{"agent":{"kwargs":{"upload_cli_path":"/absolute/path/to/treejcode"}}}}`。CLI 须支持 `run --prompt-file ... --output-jsonl ... --cwd ...` 并输出与 [stub](scripts/treejcode_stub.py) 一致的事件格式。配置快照会入库，请勿写入密钥。

报告默认写到 `docs/reports/<report-name>.md` 和同名 JSON，支持 `--output-dir`。同名会覆盖，建议用提交号和日期区分，保存评测配置、模型版本、Run ID 和题集版本。真实成本依赖服务返回的 cost_usd，未上报时零值不能作为免费或降本证据。报告默认被 Git 忽略，分享前检查敏感信息。

## 验证

[CI](.github/workflows/ci.yml) 在 PR 与主分支推送时执行后端单测、真实 MySQL/Redis 集成测试、前端检查和双向自举门禁。测试夹具会清空独立测试库，请让 `PRISMEVAL_TEST_DATABASE_URL` 指向专用的 `prismeval_test`。Compose 在首次创建数据卷时执行 [初始化脚本](scripts/init-test-db.sql)，授予锁等待测试所需的 `performance_schema` 标识列读取权限。

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest tests/unit -v
(cd web && npm run typecheck && npm run test && npm run build)
uv run pytest tests/integration -m "integration and not docker" -v
uv run pytest tests/integration -m docker -v
```

[两分钟演示指南](docs/demo-guide.md) · [Day 7 验收标准](docs/specs/day7-m10-benchmarks-ci-and-release.md)
