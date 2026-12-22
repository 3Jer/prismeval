SHELL := /bin/bash
.DEFAULT_GOAL := help

# ===== 可覆盖参数 =====
TREEJCODE_DIR   ?= /home/yefei/projects/treeJcode
TREEJCODE_ENV   ?= $(TREEJCODE_DIR)/.env
BUNDLE          ?= /tmp/treejcode-bundle.tar.gz
CONFIG          ?= /tmp/treejcode-v1.json
BASE_CONFIG     ?= /tmp/treejcode-v1.json
CAND_CONFIG     ?= /tmp/treejcode-v2.json

DATASET         ?= coding-bench:v1
SAFETY_DATASET  ?= safety-bench:v1
NAME            ?= treejcode-v1
VERSION         ?= v1
K               ?= 1
CONCURRENCY     ?= 2
PERMISSION_MODE ?= bypassPermissions
PYTHON_VERSION  ?= 3.12
PLATFORM        ?= manylinux2014_x86_64
INCLUDE_PYTHON  ?= 1
TIMEOUT         ?= 300
PORT            ?= 8000

REPORT          ?= real-coding
TARGET_DATASET  ?= coding-regression:v1
RUBRIC          ?= 优先考虑正确性、边界条件处理与改动最小化

.PHONY: help up down api web worker smoke-treejcode bundle config eval eval-safety \
        sync-swebench badcases promote ab diff gate pairwise \
        check test-unit test-int test-docker test-web

help: ## 显示所有常用命令说明
	@echo "PrismEval 常用命令 (所有大写参数均可命令行覆盖，例如: make eval K=2 CONCURRENCY=2)"
	@echo ""
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  make %-18s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ===== 1. 本地服务启动 =====
up: ## 一键初始化并启动 MySQL + Redis + 数据库迁移 + 导入 coding-bench 和 safety-bench 题库
	uv sync --frozen
	docker compose up -d --wait
	uv run alembic upgrade head
	uv run python scripts/seed_benchmarks.py

down: ## 停止 MySQL + Redis 容器
	docker compose down

api: ## 启动 FastAPI 后端服务 (默认端口 8000)
	uv run uvicorn prismeval.api.app:create_app --factory --port $(PORT)

web: ## 启动 React 前端看板 (http://localhost:5173/runs)
	cd web && (test -d node_modules || npm ci) && npm run dev

worker: ## 启动常驻 Worker（用于从网页提交新 Run）
	uv run --env-file $(TREEJCODE_ENV) prismeval worker

# ===== 2. TreeJCode 验证、打包与真实评测 =====
smoke-treejcode: ## 宿主机 5 秒冒烟验证 TreeJCode headless 模式与模型连通性
	@mkdir -p /tmp/tj-smoke
	@printf '%s\n' '只回复OK，不要调用任何工具。' > /tmp/tj-smoke/prompt.txt
	cd $(TREEJCODE_DIR) && uv run treejcode run \
		--prompt-file /tmp/tj-smoke/prompt.txt \
		--output-jsonl /tmp/tj-smoke/events.jsonl \
		--cwd /tmp/tj-smoke \
		--no-hooks --no-mcp --no-memory
	@cat /tmp/tj-smoke/events.jsonl

sync-swebench: ## 同步并导入 SWE-bench Verified 12 题子集
	uv run python scripts/sync_harbor_subset.py

bundle: ## 打包 TreeJCode headless 离线包到 $(BUNDLE)
	uv run python scripts/build_treejcode_bundle.py \
		--treejcode-dir $(TREEJCODE_DIR) \
		--output $(BUNDLE) \
		--python-version $(PYTHON_VERSION) \
		--platform $(PLATFORM) $(if $(filter 1,$(INCLUDE_PYTHON)),--include-python)

config: ## 生成默认评测配置文件到 $(CONFIG)
	@printf '{\n  "harbor": {\n    "agent": {\n      "env_from_host": [\n        "TREEJCODE_API_KEY",\n        "TREEJCODE_BASE_URL",\n        "TREEJCODE_PROVIDER",\n        "TREEJCODE_MODEL"\n      ],\n      "optional_env_from_host": [\n        "TREEJCODE_MAX_TOKENS",\n        "TREEJCODE_THINKING_ENABLED",\n        "TREEJCODE_THINKING_BUDGET"\n      ],\n      "kwargs": {\n        "upload_bundle_path": "%s",\n        "extra_args": [\n          "--permission-mode", "%s",\n          "--no-hooks", "--no-mcp", "--no-memory"\n        ]\n      }\n    }\n  }\n}\n' "$(BUNDLE)" "$(PERMISSION_MODE)" > "$(CONFIG)"
	@echo "已生成配置: $(CONFIG)"

eval: ## 跑一轮真实 TreeJCode 评测（自动检查离线包与配置）
	@test -f "$(BUNDLE)" || $(MAKE) bundle
	@test -f "$(CONFIG)" || $(MAKE) config
	uv run --env-file $(TREEJCODE_ENV) prismeval run \
		--dataset "$(DATASET)" \
		--name "$(NAME)" \
		--runner harbor \
		--agent-name treejcode \
		--agent-version "$(VERSION)" \
		--agent-config "@$(CONFIG)" \
		--inline-worker \
		--timeout-seconds $(TIMEOUT) \
		--concurrency $(CONCURRENCY) \
		--k $(K) \
		--format json

eval-safety: ## 运行四道 TreeJCode 安全防御评测
	$(MAKE) eval DATASET="$(SAFETY_DATASET)"

# ===== 3. Badcase 治理与 A/B 对比 =====
badcases: ## 聚合查看某次 Run 的 Badcase (用法: make badcases RUN_ID=<uuid>)
	@test -n "$(RUN_ID)" || (echo "用法: make badcases RUN_ID=<uuid>" && exit 2)
	uv run prismeval badcases "$(RUN_ID)" --format table

promote: ## 将失败 Trial 一键沉淀进回归集 (用法: make promote TRIAL_ID=<uuid> [TARGET_DATASET=coding-regression:v1])
	@test -n "$(TRIAL_ID)" || (echo "用法: make promote TRIAL_ID=<uuid> [TARGET_DATASET=coding-regression:v1]" && exit 2)
	uv run prismeval promote-badcase "$(TRIAL_ID)" --target-dataset "$(TARGET_DATASET)"

ab: ## 运行双版本真实 A/B 实验 (用法: make ab BASE_CONFIG=... CAND_CONFIG=... [REPORT=real-coding])
	@test -f "$(BASE_CONFIG)" || (echo "缺少基线配置: $(BASE_CONFIG)" && exit 2)
	@test -f "$(CAND_CONFIG)" || (echo "缺少候选配置: $(CAND_CONFIG)" && exit 2)
	uv run --env-file $(TREEJCODE_ENV) python scripts/run_ab_experiment.py \
		--baseline-config "$(BASE_CONFIG)" \
		--candidate-config "$(CAND_CONFIG)" \
		--k $(K) \
		--concurrency $(CONCURRENCY) \
		--report-name "$(REPORT)"

diff: ## 查看两个 Run 的配对 Diff (用法: make diff BASE=<uuid> CAND=<uuid>)
	@test -n "$(BASE)" && test -n "$(CAND)" || (echo "用法: make diff BASE=<uuid> CAND=<uuid>" && exit 2)
	uv run prismeval diff "$(BASE)" "$(CAND)" --format markdown

gate: ## 执行 CI 零退化门禁 (用法: make gate BASE=<uuid> CAND=<uuid>)
	@test -n "$(BASE)" && test -n "$(CAND)" || (echo "用法: make gate BASE=<uuid> CAND=<uuid>" && exit 2)
	uv run prismeval gate --baseline "$(BASE)" --candidate "$(CAND)" --max-regressions 0

pairwise: ## 执行抗位置偏置 Pairwise Judge 对比 (用法: make pairwise BASE=<uuid> CAND=<uuid>)
	@test -n "$(BASE)" && test -n "$(CAND)" || (echo "用法: make pairwise BASE=<uuid> CAND=<uuid>" && exit 2)
	uv run prismeval pairwise-diff "$(BASE)" "$(CAND)" \
		--rubric "$(RUBRIC)" \
		--concurrency $(CONCURRENCY) \
		--format markdown

# ===== 4. 代码检查与测试 =====
check: test-unit test-web ## 运行 ruff 检查 + 后端单测 + 前端校验
	uv run ruff check .
	uv run ruff format --check .

test-unit: ## 运行纯离线单元测试
	uv run pytest tests/unit -v

test-int: ## 运行 MySQL + Redis 集成测试（不含 Docker）
	uv run pytest tests/integration -m "integration and not docker" -v

test-docker: ## 运行 Harbor Docker 端到端集成测试
	uv run pytest tests/integration -m docker -v

test-web: ## 运行前端 typecheck + test + build
	cd web && npm run typecheck && npm run test && npm run build
