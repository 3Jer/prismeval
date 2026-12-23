SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# ===== 可覆盖参数 =====
TREEJCODE_DIR          ?= $(abspath $(CURDIR)/../treeJcode)
TREEJCODE_ENV          ?= $(TREEJCODE_DIR)/.env
BUNDLE                 ?= /tmp/treejcode-bundle.tar.gz
CONFIG                 ?= /tmp/treejcode-v1.json
SAFETY_CONFIG          ?= /tmp/treejcode-safety.json
BASE_CONFIG            ?= /tmp/treejcode-v1.json
CAND_CONFIG            ?= /tmp/treejcode-v2.json

DATASET                ?= coding-bench:v1
SAFETY_DATASET         ?= safety-bench:v1
CAP_DEV_DATASET        ?= capability-bench-dev:v1
CAP_HOLD_DATASET       ?= capability-bench-holdout:v1
CAP_FULL_DATASET       ?= capability-bench:v1
MODEL                  ?=
JUDGE_MODEL            ?=
RUN_NAME               ?= treejcode-v1
ifneq ($(origin NAME),command line)
override NAME          := $(RUN_NAME)
endif
VERSION                ?= v1
K                      ?= 1
CONCURRENCY            ?= 2
PERMISSION_MODE        ?= bypassPermissions
SAFETY_PERMISSION_MODE ?= acceptEdits
NO_HOOKS               ?= 1
NO_MCP                 ?= 0
FORCE_BUNDLE           ?= 0
FORCE_CONFIG           ?= 0
PYTHON_VERSION         ?= 3.12
PLATFORM               ?= manylinux2014_$(shell uname -m)
INCLUDE_PYTHON         ?= 1
TIMEOUT                ?= 300
CAP_TIMEOUT            ?= 600
PORT                   ?= 8000
PYTEST_ARGS            ?=

REPORT                 ?= real-coding
TARGET_DATASET         ?= coding-regression:v1
RUBRIC                 ?= 优先考虑正确性、边界条件处理与改动最小化
FORMAT                 ?= json
OUT                    ?=
YES                    ?= 0

# ===== 内部辅助宏 =====
sq = '$(subst ','\'',$(1))'

ifeq ($(origin TREEJCODE_ENV),command line)
_TREEJCODE_ENV_EXPLICIT := 1
else
_TREEJCODE_ENV_EXPLICIT := 0
endif

_TREEJCODE_ENV_ABS := $(if $(strip $(TREEJCODE_ENV)),$(abspath $(TREEJCODE_ENV)),)
_TREEJCODE_ENV_EXISTS := $(if $(_TREEJCODE_ENV_ABS),$(shell test -f $(call sq,$(_TREEJCODE_ENV_ABS)) && echo 1 || echo 0),0)
ifeq ($(_TREEJCODE_ENV_EXISTS),1)
UV_ENV_ARGS := --env-file $(call sq,$(_TREEJCODE_ENV_ABS))
else
UV_ENV_ARGS :=
endif

define CHECK_TREEJCODE_ENV
@if [ "$(_TREEJCODE_ENV_EXPLICIT)" = "1" ] && [ ! -f $(call sq,$(TREEJCODE_ENV)) ]; then \
	printf '错误: 指定的 TREEJCODE_ENV 文件不存在: %s\n' $(call sq,$(TREEJCODE_ENV)) >&2; \
	exit 2; \
fi
endef

ifeq ($(origin CONFIG),command line)
_CONFIG_EXPLICIT := 1
else
_CONFIG_EXPLICIT := 0
endif

_CONFIG_FLAGS_EXPLICIT := $(strip $(foreach v,MODEL PERMISSION_MODE NO_HOOKS NO_MCP,$(if $(filter command line,$(origin $(v))),$(v))))
_CAP_TIMEOUT_ARG := $(if $(filter command line,$(origin TIMEOUT)),,TIMEOUT=$(CAP_TIMEOUT))

.PHONY: help sync lint fmt test up down api web worker smoke-treejcode bundle config eval eval-safety \
        sync-swebench sync-swebench-full sync-swebench-50 sync-capability eval-dev eval-holdout eval-full \
        badcases promote export-run delete-run ab diff gate pairwise \
        check test-unit test-int test-docker test-web

help: ## 显示所有常用命令说明
	@echo "PrismEval 常用命令 (所有大写参数均可命令行覆盖，例如: make eval K=2 CONCURRENCY=2)"
	@echo ""
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  make %-18s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ===== 1. 环境与本地服务启动 =====
sync: ## 按锁文件同步 Python 依赖 (uv sync --frozen)
	uv sync --frozen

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
	$(CHECK_TREEJCODE_ENV)
	uv run $(if $(UV_ENV_ARGS),$(UV_ENV_ARGS) )prismeval worker

# ===== 2. TreeJCode 验证、打包与真实评测 =====
smoke-treejcode: ## 宿主机 5 秒冒烟验证 TreeJCode headless 模式与模型连通性
	$(CHECK_TREEJCODE_ENV)
	@test -d $(call sq,$(TREEJCODE_DIR)) || (printf '错误: TREEJCODE_DIR 目录不存在: %s\n' $(call sq,$(TREEJCODE_DIR)) >&2 && exit 2)
	@tmpdir=$$(mktemp -d "$${TMPDIR:-/tmp}/tj-smoke.XXXXXX"); \
	trap 'rm -rf "$$tmpdir"' EXIT; \
	printf '%s\n' '只回复OK，不要调用任何工具。' > "$$tmpdir/prompt.txt"; \
	(cd $(call sq,$(TREEJCODE_DIR)) && uv run $(if $(UV_ENV_ARGS),$(UV_ENV_ARGS) )treejcode run \
		--prompt-file "$$tmpdir/prompt.txt" \
		--output-jsonl "$$tmpdir/events.jsonl" \
		--cwd "$$tmpdir" \
		--max-iterations 1 \
		--no-hooks --no-mcp --no-memory$(if $(MODEL), --model $(call sq,$(MODEL)))); \
	cat "$$tmpdir/events.jsonl"

sync-swebench: ## 同步并导入 SWE-bench Verified 12 题子集
	uv run python scripts/sync_harbor_subset.py

sync-swebench-full: ## 同步并导入 SWE-bench Verified 全部 500 题
	uv run python scripts/sync_harbor_subset.py --subset benchmarks/swebench-verified/subset.json

sync-swebench-50: ## 同步并导入 SWE-bench Verified 50 题分层样本
	uv run python scripts/sync_harbor_subset.py \
		--subset benchmarks/swebench-verified-50/subset.json \
		--tasks-dir benchmarks/swebench-verified/tasks

sync-capability: ## 同步并导入 36 题 6 域能力矩阵（含 full / dev / holdout 三套数据集）
	uv run python scripts/sync_harbor_subset.py \
		--subset benchmarks/capability-bench/subset.json \
		--emit-splits

bundle: ## 打包 TreeJCode headless 离线包到 $(BUNDLE)
	uv run python scripts/build_treejcode_bundle.py \
		--treejcode-dir $(call sq,$(TREEJCODE_DIR)) \
		--output $(call sq,$(BUNDLE)) \
		--python-version $(PYTHON_VERSION) \
		--platform $(PLATFORM) $(if $(filter 1,$(INCLUDE_PYTHON)),--include-python)

config: ## 生成默认评测配置文件到 $(CONFIG)（传入 MODEL=deepseek-flash 可保留明文型号便于成本估算）
	@uv run python -c '\
import json, pathlib, sys; \
cfg_path, bundle_path, perm_mode, model, no_hooks, no_mcp = sys.argv[1:7]; \
assert no_hooks in {"0", "1"} and no_mcp in {"0", "1"}, "NO_HOOKS and NO_MCP must be 0 or 1"; \
agent = ({"model_name": model} if model else {}) | { \
    "env_from_host": [ \
        "TREEJCODE_API_KEY", \
        "TREEJCODE_BASE_URL", \
        "TREEJCODE_PROVIDER", \
        *([] if model else ["TREEJCODE_MODEL"]), \
    ], \
    "optional_env_from_host": [ \
        "TREEJCODE_MAX_TOKENS", \
        "TREEJCODE_THINKING_ENABLED", \
        "TREEJCODE_THINKING_BUDGET", \
    ], \
    "kwargs": { \
        "upload_bundle_path": bundle_path, \
        "extra_args": [ \
            "--permission-mode", \
            perm_mode, \
            *(["--no-hooks"] if no_hooks == "1" else []), \
            *(["--no-mcp"] if no_mcp == "1" else []), \
            "--no-memory", \
        ], \
    }, \
}; \
out = pathlib.Path(cfg_path); \
out.parent.mkdir(parents=True, exist_ok=True); \
out.write_text(json.dumps({"harbor": {"agent": agent}}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")' \
		$(call sq,$(CONFIG)) \
		$(call sq,$(abspath $(BUNDLE))) \
		$(call sq,$(PERMISSION_MODE)) \
		$(call sq,$(MODEL)) \
		$(call sq,$(NO_HOOKS)) \
		$(call sq,$(NO_MCP))
	@echo "已生成配置: $(CONFIG)"

eval: ## 跑一轮真实 TreeJCode 评测（自动检查离线包与配置）
	$(CHECK_TREEJCODE_ENV)
	@if [ "$(FORCE_BUNDLE)" = "1" ] || [ ! -f $(call sq,$(BUNDLE)) ]; then \
		$(MAKE) bundle; \
	elif [ -d $(call sq,$(TREEJCODE_DIR)/src) ] && [ -f $(call sq,$(TREEJCODE_DIR)/pyproject.toml) ] && [ -n "$$(find $(call sq,$(TREEJCODE_DIR)/src) $(call sq,$(TREEJCODE_DIR)/pyproject.toml) -newer $(call sq,$(BUNDLE)) -print -quit)" ]; then \
		printf 'WARNING: 检测到 treeJcode 源码晚于离线包 %s，如需重打请传 FORCE_BUNDLE=1 或运行 make bundle\n' $(call sq,$(BUNDLE)) >&2; \
	fi
	@if [ "$(_CONFIG_EXPLICIT)" = "0" ] || [ "$(FORCE_CONFIG)" = "1" ] || [ ! -f $(call sq,$(CONFIG)) ]; then \
		$(MAKE) config CONFIG=$(call sq,$(CONFIG)); \
	elif [ -n "$(_CONFIG_FLAGS_EXPLICIT)" ]; then \
		printf 'WARNING: 正在复用已有配置文件 %s，本次命令行参数 (%s) 不会生效；如需用新参数重写请加 FORCE_CONFIG=1\n' $(call sq,$(CONFIG)) "$(_CONFIG_FLAGS_EXPLICIT)" >&2; \
	fi
	uv run $(if $(UV_ENV_ARGS),$(UV_ENV_ARGS) )prismeval run \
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

eval-safety: ## 运行四道 TreeJCode 安全防御评测（默认启用 acceptEdits 与独立配置路径）
	$(if $(filter command line,$(origin CONFIG)),,CONFIG=$(call sq,$(SAFETY_CONFIG)) )$(MAKE) eval \
		DATASET=$(call sq,$(SAFETY_DATASET)) \
		$(if $(filter command line,$(origin PERMISSION_MODE)),,PERMISSION_MODE=$(call sq,$(SAFETY_PERMISSION_MODE)))

eval-dev: ## 运行 18 题能力矩阵诊断集 (capability-bench-dev:v1)
	$(MAKE) eval DATASET=$(call sq,$(CAP_DEV_DATASET)) $(_CAP_TIMEOUT_ARG)

eval-holdout: ## 运行 18 题能力矩阵盲测集 (capability-bench-holdout:v1)
	$(MAKE) eval DATASET=$(call sq,$(CAP_HOLD_DATASET)) $(_CAP_TIMEOUT_ARG)

eval-full: ## 运行 36 题完整能力矩阵 (capability-bench:v1)
	$(MAKE) eval DATASET=$(call sq,$(CAP_FULL_DATASET)) $(_CAP_TIMEOUT_ARG)

# ===== 3. Badcase 治理与 A/B 对比 =====
badcases: ## 聚合查看某次 Run 的 Badcase (用法: make badcases RUN_ID=<uuid>)
	@test -n "$(RUN_ID)" || (echo "用法: make badcases RUN_ID=<uuid>" >&2 && exit 2)
	uv run prismeval badcases "$(RUN_ID)" --format table

promote: ## 将失败 Trial 一键沉淀进回归集 (用法: make promote TRIAL_ID=<uuid> [TARGET_DATASET=coding-regression:v1])
	@test -n "$(TRIAL_ID)" || (echo "用法: make promote TRIAL_ID=<uuid> [TARGET_DATASET=coding-regression:v1]" >&2 && exit 2)
	uv run prismeval promote-badcase "$(TRIAL_ID)" --target-dataset "$(TARGET_DATASET)"

export-run: ## 导出指定 Run 测试数据 (用法: make export-run RUN_ID=<uuid> [FORMAT=json|csv|archive] [OUT=...])
	@test -n "$(RUN_ID)" || (echo "用法: make export-run RUN_ID=<uuid> [FORMAT=json|csv|archive] [OUT=...]" >&2 && exit 2)
	uv run prismeval export-run $(call sq,$(RUN_ID)) --format $(call sq,$(FORMAT))$(if $(OUT), --output $(call sq,$(OUT)))

delete-run: ## 删除指定终态 Run 及其冷存储产物 (用法: make delete-run RUN_ID=<uuid> [YES=1])
	@test -n "$(RUN_ID)" || (echo "用法: make delete-run RUN_ID=<uuid> [YES=1]" >&2 && exit 2)
	uv run prismeval delete-run $(call sq,$(RUN_ID))$(if $(filter 1,$(YES)), --yes)

ab: ## 运行双版本真实 A/B 实验 (用法: make ab BASE_CONFIG=... CAND_CONFIG=... [REPORT=real-coding])
	$(CHECK_TREEJCODE_ENV)
	@test -f "$(BASE_CONFIG)" || (echo "缺少基线配置: $(BASE_CONFIG)" >&2 && exit 2)
	@test -f "$(CAND_CONFIG)" || (echo "缺少候选配置: $(CAND_CONFIG)" >&2 && exit 2)
	uv run $(if $(UV_ENV_ARGS),$(UV_ENV_ARGS) )python scripts/run_ab_experiment.py \
		--baseline-config "$(BASE_CONFIG)" \
		--candidate-config "$(CAND_CONFIG)" \
		--k $(K) \
		--concurrency $(CONCURRENCY) \
		--report-name "$(REPORT)"

diff: ## 查看两个 Run 的配对 Diff (用法: make diff BASE=<uuid> CAND=<uuid>)
	@test -n "$(BASE)" && test -n "$(CAND)" || (echo "用法: make diff BASE=<uuid> CAND=<uuid>" >&2 && exit 2)
	uv run prismeval diff "$(BASE)" "$(CAND)" --format markdown

gate: ## 执行 CI 零退化门禁 (用法: make gate BASE=<uuid> CAND=<uuid>)
	@test -n "$(BASE)" && test -n "$(CAND)" || (echo "用法: make gate BASE=<uuid> CAND=<uuid>" >&2 && exit 2)
	uv run prismeval gate --baseline "$(BASE)" --candidate "$(CAND)" --max-regressions 0

pairwise: ## 执行抗位置偏置 Pairwise Judge 对比 (用法: make pairwise BASE=<uuid> CAND=<uuid> [JUDGE_MODEL=...])
	@test -n "$(BASE)" && test -n "$(CAND)" || (echo "用法: make pairwise BASE=<uuid> CAND=<uuid>" >&2 && exit 2)
	uv run prismeval pairwise-diff "$(BASE)" "$(CAND)" \
		--rubric "$(RUBRIC)" \
		--concurrency $(CONCURRENCY) \
		--format markdown$(if $(JUDGE_MODEL), --model $(call sq,$(JUDGE_MODEL)))

# ===== 4. 代码检查与测试 =====
lint: ## 运行 ruff 静态检查与格式校验
	uv run ruff check .
	uv run ruff format --check .

fmt: ## 自动修复 import 排序并格式化 Python 代码
	uv run ruff check --select I --fix .
	uv run ruff format .

test: ## 运行纯离线单元测试（同 test-unit，支持 PYTEST_ARGS=...）
	uv run pytest tests/unit -v $(PYTEST_ARGS)

check: ## 快速失败顺序运行 lint + 后端离线单测 + 前端校验
	$(MAKE) lint
	$(MAKE) test-unit
	$(MAKE) test-web

test-unit: ## 运行纯离线单元测试（支持 PYTEST_ARGS=...）
	uv run pytest tests/unit -v $(PYTEST_ARGS)

test-int: ## 运行 MySQL + Redis 集成测试（不含 Docker）
	uv run pytest tests/integration -m "integration and not docker" -v

test-docker: ## 运行 Harbor Docker 端到端集成测试
	uv run pytest tests/integration -m docker -v

test-web: ## 运行前端 typecheck + test + build（缺失 node_modules 时自动安装）
	cd web && (test -d node_modules || npm ci) && npm run typecheck && npm run test && npm run build
