# Task Spec: Day 6b - [M10] 3 页轻量前端看板（React + Vite + Tailwind）

> 执行前请先阅读仓库根目录 [AGENTS.md](../../AGENTS.md)、[ARCHITECTURE.md](../../ARCHITECTURE.md) 与已完成的前置后端任务单 [day6a-m09-analytics-and-cli.md](./day6a-m09-analytics-and-cli.md)。  
> 本阶段**全部代码位于 `web/` 目录**，严格复用 Day 1–Day 6a 已落地的 FastAPI 契约（含 CORS 与零 N+1 聚合接口），不改动任何后端 Python 文件与数据库结构。

---

## 1. 目标与边界

### 本次做什么
- [ ] **初始化 `web/` 前端工程骨架（React 18 + TypeScript + Vite + Tailwind CSS + Vitest）**：
  - 完整配置 `package.json`、`tsconfig.json`（开启 `strict: true`）、`vite.config.ts`（内置 `/api` 与 `/health` 代理至 `http://127.0.0.1:8000`，支持 SSE 流式透传）、`tailwind.config.js`、`postcss.config.js` 与 `index.html`。
  - 统一类型定义（`src/types/api.ts`），精确对齐后端 Pydantic v2 JSON 响应（特别注意所有 `Decimal` 字段在 JSON 中可能为字符串 `"0.012500"` 或数字，统一使用 `DecimalValue = string | number` 并经工具函数安全转换）。
  - 轻量原生 `fetch` API 客户端（`src/lib/api.ts`）与 SSE 订阅 Hook（`src/hooks/useRunEvents.ts`），内置错误解析、请求取消（`AbortController`）与 `EventSource` 卸载清理。
- [ ] **Page 1 — 任务控制台（`/runs` 与 `/runs/:runId`）**：
  - 左侧/顶部 Run 列表（按 `created_at` 倒序展示最新实验），支持按状态筛选、名称/Agent 搜索、`PassMode`（`overall` / `outcome`）切换及快捷勾选进入 A/B Compare。
  - **发起评测弹窗（`CreateRunModal`）**：拉取数据集列表，支持填写 Run 名称、选择 Dataset、选择 Runner（`mock` / `harbor` / `protocol`）、Agent 名称与版本、`k`、`max_attempts`、`timeout_seconds` 及可选 `agent_config` JSON（实时校验语法）；提交后自动选中新 Run 并建立实时 SSE 连接。
  - **Run 详情与实时进度面板**：
    - 非终态 Run 自动连接 `GET /api/v1/runs/{run_id}/events`（监听 `snapshot` / `trial_updated` / `run_updated` / `done`），实时渲染多状态进度条与 `Cancel Run` 按钮；收到更新（防抖）与 `done` 时自动刷新 `GET /api/v1/runs/{run_id}/summary`。
    - KPI 汇总卡片（`Pass@1`、`Pass@k`、`Pass^k`、`Outcome Pass Rate`、Cost、Cache 命中率、Latency Avg/P95、Safety Violations）。
    - 四维评分条（`outcome / trajectory / safety / efficiency`）与失败根因 `failure_tag_counts` 分布。
    - Case & Trial 列表（直接消费 `summary.cases`，零 N+1 请求），每条 Trial 徽章标注状态/通过/失败根因，点击直达 Trace 时间轴。
- [ ] **Page 2 — Trace 时间轴与归因（`/trials/:trialId`）**：
  - 并行加载 `GET /api/v1/trials/{trial_id}`、`GET /api/v1/trials/{trial_id}/trace?view=tree` 与 `GET /api/v1/trials/{trial_id}/grades`。
  - **嵌套 OTel GenAI Span 瀑布时间轴（`SpanWaterfall`）**：
    - 按根 Span 时间范围计算每个 Span 的相对起始偏移与耗时条宽度；按 `SpanType`（`trial / turn / llm_call / tool_call / compact_event / subagent / verifier`）着色，显示 `latency_ms`、Token、Cache 命中率与 `ERROR` 标记；支持折叠/展开子树、按 `SpanType` 筛选与「仅看错误」过滤。
  - **按需懒加载冷 Payload 抽屉（`SpanPayloadPanel`）**：
    - 严守冷热分离不变量：**绝不在页面加载时预拉所有 Span Payload**；仅在用户点击某个 `has_payload === true` 的 Span 时调用 `GET /api/v1/trials/{trial_id}/spans/{span_id}/payload`，并在组件内存 `Map` 缓存。
    - 友好渲染 `messages` / `message` / `reasoning` / `tool_calls` / `arguments` / `output` / `patch_diff`（带 `+` / `-` 差异着色） / `stdout` / `stderr` 与一键复制。
  - **四维评分、根因归因与证据 Span 联动（`GradeAttributionPanel`）**：
    - 展示 `overall_passed`、`primary_failure_tag`、`attribution_reason`、四维均分与各 Grader 明细。
    - `evidence_span_ids` 渲染为可点击标签：点击后自动展开其全部祖先 Span、在时间轴高亮并滚动定位该 Span、同时选中并懒加载其 Payload。
    - 提供 `Regrade` 按钮（仅 `trial.status === "succeeded"` 可用，支持可选 `grader_config` JSON 覆盖）调用 `POST /api/v1/trials/{trial_id}/regrade` 并即时刷新评分。
- [ ] **Page 3 — A/B Diff 报告（`/compare`）**：
  - URL 查询参数同步（`/compare?baseline=<uuid>&candidate=<uuid>&pass_mode=overall`），支持刷新与链接分享；顶部提供 Baseline / Candidate 下拉选择器、互换按钮与 `PassMode` 切换。
  - 调用 `GET /api/v1/analytics/diff`，展示小样本警告（`low_sample_warning`）或未完成警告。
  - **6 张核心指标对比卡**：`Pass@1`、`Pass@k`、`Pass^k`、`Avg Cost`、`Avg Latency`、`Cache Hit Rate`，展示 Baseline vs Candidate、带正负号差值、**95% Bootstrap CI `[ci_low, ci_high]`** 与 **Significant** 显著性徽章（正确区分正向/负向指标极性：Pass 率与 Cache 命中率上升为绿，Cost 与 Latency 下降为绿）。
  - **失败根因 Tag 变化对比**与 **Case 级对比表**：支持按 `all / regression / improvement / unchanged_fail / unchanged_pass` 过滤；退化题行标红高亮并置顶，新增安全违规额外标 `NEW SAFETY` 红标；每行提供直达 `Baseline Trace` 与 `Candidate Trace` 的跳转按钮。
  - **内联 CI 门禁试跑折叠栏**：支持在 Compare 页一键填写常用阈值并调用 `POST /api/v1/analytics/gate`，直观呈现逐条 Gate Check 通过/拦截结果。
- [ ] **前端核心纯逻辑单元测试（Vitest）与构建验收**：
  - `tsc --noEmit`、`vitest run`、`vite build` 全部通过。

### 明确不做什么（严禁越界）
- **不修改任何后端 Python 代码或数据库迁移**：`src/prismeval/`、`alembic/`、`pyproject.toml` 保持零改动（若确需联调发现后端缺陷，立即停止并汇报）。
- **不引入重型 UI 或图表框架**：严禁安装 `antd`、`@mui/*`、`@chakra-ui/*`、`echarts`、`recharts`、`@tanstack/react-query`、`redux`、`axios`；使用 Tailwind CSS + 轻量 `lucide-react` 图标 + 原生 `fetch` / `EventSource`。
- **不做第 4 个无关页面或复杂后台管理**：不做登录鉴权、不做 Dataset 在线增删改编辑器、不做前端 Playwright E2E 框架。
- **不在前端预拉全部冷 Payload 或产生 Trial 级 N+1 请求**。

---

## 2. 目录与文件清单

全部新增文件均位于 `/home/yefei/projects/prismeval/web/`（移除既有占位文件 `web/.gitkeep` 或保留均可）：

```text
web/
├── package.json
├── package-lock.json
├── tsconfig.json
├── tsconfig.node.json
├── vite.config.ts
├── tailwind.config.js
├── postcss.config.js
├── index.html
└── src/
    ├── main.tsx
    ├── App.tsx
    ├── index.css
    ├── types/
    │   └── api.ts                       # 严格对齐后端 Pydantic v2 Schema 的 TS 类型
    ├── lib/
    │   ├── api.ts                       # 轻量 fetch 封装 + ApiError + 全量端点函数
    │   ├── format.ts                    # Decimal/百分比/耗时/Token/CI 格式化与指标极性工具
    │   ├── traceLayout.ts               # Span 树拍平、折叠、过滤、瀑布条计算与祖先展开
    │   └── __tests__/
    │       ├── format.test.ts           # Vitest 单测：格式化、Decimal 字符串解析、指标极性
    │       └── traceLayout.test.ts      # Vitest 单测：树拍平、过滤、时间轴比例、证据 Span 展开
    ├── hooks/
    │   └── useRunEvents.ts              # SSE EventSource 封装（带清理与重连保护）
    ├── components/
    │   ├── Layout.tsx                   # 顶部导航（Runs / Compare）+ 后端 /health 状态灯
    │   ├── StatusBadge.tsx              # Run / Trial / CaseDiff / SpanType 统一语义徽章
    │   ├── CreateRunModal.tsx           # 发起新评测 Run 弹窗
    │   ├── RunProgressBar.tsx           # SSE 实时堆叠进度条与状态计数
    │   ├── SpanWaterfall.tsx            # OTel Span 嵌套瀑布时间轴
    │   ├── SpanPayloadPanel.tsx         # 选中 Span 详情 + 按需懒加载冷 Payload（含 Diff 着色）
    │   ├── GradeAttributionPanel.tsx    # 四维评分 + 根因归因 + 证据 Span 点击联动 + Regrade
    │   └── GateCheckPanel.tsx           # Compare 页内联 CI Gate 折叠校验面板
    └── pages/
        ├── RunsConsolePage.tsx          # Page 1: 任务控制台（/runs, /runs/:runId）
        ├── TraceExplorerPage.tsx        # Page 2: Trace 时间轴（/trials/:trialId）
        └── CompareDiffPage.tsx          # Page 3: A/B Diff 报告（/compare）
```

---

## 3. 接口与技术契约

### 3.1 `package.json` 依赖与脚本约定

- 依赖（最小集合）：
  - `dependencies`: `react` (`^18.3.1`), `react-dom` (`^18.3.1`), `react-router-dom` (`^6.28.0`), `lucide-react` (`^0.469.0`)
  - `devDependencies`: `vite` (`^6.0.0`), `@vitejs/plugin-react` (`^4.3.4`), `typescript` (`^5.7.2`), `@types/react` (`^18.3.12`), `@types/react-dom` (`^18.3.1`), `tailwindcss` (`^3.4.17`), `postcss` (`^8.4.49`), `autoprefixer` (`^10.4.20`), `vitest` (`^2.1.8`)
- `scripts`：
  ```json
  {
    "dev": "vite --host 0.0.0.0 --port 5173",
    "build": "tsc --noEmit && vite build",
    "preview": "vite preview --host 0.0.0.0 --port 4173",
    "typecheck": "tsc --noEmit",
    "test": "vitest run"
  }
  ```

### 3.2 Vite 代理与 API 基址（`web/vite.config.ts` & `web/src/lib/api.ts`）

- `vite.config.ts` 配置：
  ```ts
  const proxyTarget = process.env.VITE_API_PROXY_TARGET ?? "http://127.0.0.1:8000";
  // server.proxy:
  //   "/api": { target: proxyTarget, changeOrigin: true }
  //   "/health": { target: proxyTarget, changeOrigin: true }
  ```
- `src/lib/api.ts`：
  - `const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");`
  - 统一 `request<T>(path, init)`：解析 JSON 错误体 `{ detail: string | Array<...> }` 构造 `ApiError(status, message)`，便于表单与操作按钮展示后端精确校验报错（404 / 409 / 422 / 502）。
  - 完整消费以下后端既有端点（严禁猜测不存在的字段或路径）：
    1. `GET /health` → `HealthResponse`
    2. `GET /api/v1/datasets?limit=100` → `PaginatedResponse<DatasetResponse>`
    3. `GET /api/v1/runs?limit=100` → `PaginatedResponse<EvalRunResponse>`（前端按 `created_at` 倒序展示）
    4. `POST /api/v1/runs` → `EvalRunResponse`
    5. `GET /api/v1/runs/{runId}/summary?pass_mode=overall|outcome` → `RunSummary`
    6. `POST /api/v1/runs/{runId}/cancel` → `EvalRunCancelResponse`
    7. `GET /api/v1/runs/{runId}/events` → SSE (`EventSource`)，事件名：`snapshot`、`trial_updated`、`run_updated`、`done`
    8. `GET /api/v1/trials/{trialId}` → `TrialResponse`
    9. `GET /api/v1/trials/{trialId}/trace?view=tree` → `TrialTraceResponse`
    10. `GET /api/v1/trials/{trialId}/spans/{spanId}/payload` → `SpanPayloadResponse`
    11. `GET /api/v1/trials/{trialId}/grades` → `TrialGradesResponse`
    12. `POST /api/v1/trials/{trialId}/regrade` → `TrialGradesResponse`
    13. `GET /api/v1/analytics/diff?baseline_run_id=...&candidate_run_id=...&pass_mode=...` → `RunDiffReport`
    14. `POST /api/v1/analytics/gate` → `GateResult`

### 3.3 路由契约（`web/src/App.tsx`）

| 路由 | 页面组件 | 说明 |
| :--- | :--- | :--- |
| `/` | 重定向至 `/runs` | 默认入口 |
| `/runs` | `RunsConsolePage` | Run 列表 + 默认选中最新 Run 详情 |
| `/runs/:runId` | `RunsConsolePage` | 选中指定 Run，自动挂载实时 SSE（若非终态）与 Summary |
| `/trials/:trialId` | `TraceExplorerPage` | Trial 嵌套 OTel Trace 瀑布时间轴 + 懒加载 Payload + 四维评分/归因/Regrade |
| `/compare` | `CompareDiffPage` | A/B Diff 报告（读/写 `?baseline=...&candidate=...&pass_mode=...`） |

### 3.4 关键纯函数契约（可单测、与 React 解耦）

1. **`web/src/lib/format.ts`**：
   - `toNumber(value: string | number | null | undefined): number | null`：安全解析后端 `Decimal` 字符串或数字，屏蔽 `NaN / Infinity`。
   - `formatPercent(rate: number | null | undefined, digits = 1): string`（如 `0.8333` → `"83.3%"`，`null` → `"—"`）。
   - `formatCostUsd(value: string | number | null | undefined): string`（如 `"0.012500"` → `"$0.0125"`）。
   - `formatDurationMs(ms: number | null | undefined): string`（`< 1000` 显示 `"420 ms"`，`>= 1000` 显示 `"1.42 s"`）。
   - `formatTokens(n: number): string`（如 `12500` → `"12.5k"`）。
   - `formatSignedDelta(delta: number | null | undefined, kind: "percent" | "cost" | "duration" | "number"): string`。
   - `classifyDeltaPolarity(delta: number | null | undefined, higherIsBetter: boolean): "good" | "bad" | "neutral"`：用于 A/B Diff 卡片着色（Pass 率 / Cache 命中率 `higherIsBetter=true`，Cost / Latency `higherIsBetter=false`）。

2. **`web/src/lib/traceLayout.ts`**：
   ```ts
   export interface FlattenedSpanRow {
     span: TraceSpanNode;
     depth: number;
     hasChildren: boolean;
     isCollapsed: boolean;
     offsetPct: number; // [0, 100]
     widthPct: number;  // [0.8, 100] 保证极短 Span 仍可见
   }

   export function computeTraceTimeBounds(spans: TraceSpanNode[]): {
     startMs: number;
     endMs: number;
     totalMs: number;
   };

   export function flattenTraceSpans(
     spans: TraceSpanNode[],
     options: {
       collapsedIds: ReadonlySet<string>;
       spanTypeFilter: SpanType | "all";
       errorsOnly: boolean;
     },
   ): FlattenedSpanRow[];

   export function findAncestorSpanIds(
     spans: TraceSpanNode[],
     targetSpanId: string,
   ): string[];
   ```
   - `flattenTraceSpans` 过滤语义：当开启 `spanTypeFilter !== "all"` 或 `errorsOnly === true` 时，保留匹配的节点及其必要祖先路径（防止过滤后树断链），并确保 `offsetPct + widthPct <= 100` 且对 `0ms` Span 兜底最小可见宽度 `0.8%`。
   - `findAncestorSpanIds`：当用户点击 `evidence_span_ids` 中的某个 Span 时，从 `collapsedIds` 中移除全部返回祖先，使目标 Span 必定展开可见并可高亮滚动定位。

### 3.5 SSE Hook 契约（`web/src/hooks/useRunEvents.ts`）

- 仅当 `runId` 存在且 `enabled === true`（即 Run 为 `pending` 或 `running`）时建立 `new EventSource(...)`。
- 明确绑定 4 个具名事件监听器（后端 `format_sse` 输出 `event: <type>\ndata: <json>\n\n`，**注意不能只听 `onmessage`**，必须用 `addEventListener("snapshot" | "trial_updated" | "run_updated" | "done", ...)`！）。
- 收到 `done` 事件后主动调用 `es.close()`，避免浏览器自动重连死循环。
- 组件卸载或 `runId` / `enabled` 变更时在 `useEffect` cleanup 中立即关闭 `EventSource`。

---

## 4. 关键边界条件与不变量

1. **后端 SSE 具名事件匹配**：后端 [events.py](../../src/prismeval/scheduler/events.py#L108-L109) 发送具名 SSE 事件（`snapshot / trial_updated / run_updated / done`），前端必须使用 `addEventListener` 监听对应事件名并在 `done` 后关闭连接。
2. **冷热存储分离（前端侧严守）**：进入 `/trials/:trialId` 页面时仅请求 `/trace?view=tree`（热索引），**绝对禁止**批量并发请求所有 Span 的 `/payload`；只有在用户点击具体 Span（或点击 `evidence_span_ids` 跳转）且 `span.has_payload === true` 时才按需请求一次并缓存。
3. **Decimal JSON 类型安全**：所有来自后端的 `Decimal` 字段（`cost_usd`、`total_cost_usd`、`avg_cost_usd`、`baseline_avg_cost_usd` 等）均通过 `toNumber(...)` 转换，严禁直接对原始字段调用 `.toFixed()`。
4. **空态 / 加载态 / 错误态完备**：
   - 空数据库（无 Dataset / 无 Run）、未评分 Trial（`graded: false`）、空 Trace、无重合 Case（`422`）均须展示清晰的中文/英文引导提示，不白屏、不抛未捕获异常。
5. **清晰视觉层次与等宽数字**：所有指标数值、耗时、Token、成本、置信区间统一使用 `font-mono tabular-nums`，确保表格列对齐、录屏演示观感专业。
6. **严禁越界修改后端**：`git diff` 除 `web/` 之外不应包含任何 `src/`、`tests/`、`alembic/`、`pyproject.toml` 改动。

---

## 5. 验收标准（必须可自动验证）

交付前必须按顺序执行并通过以下全部命令：

```bash
# 1. 安装前端依赖（WSL Node 22 + npm）
cd /home/yefei/projects/prismeval/web
npm install

# 2. TypeScript 严格类型检查
npm run typecheck

# 3. Vitest 纯逻辑单元测试
npm run test

# 4. 生产包构建（tsc --noEmit && vite build）
npm run build

# 5. 确认后端 Python 零回归、零越界修改
cd /home/yefei/projects/prismeval
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit -v
```

核心测试与端到端联调验收点：
- **Vitest 单测覆盖**：
  - `web/src/lib/__tests__/format.test.ts`：覆盖 `Decimal` 字符串/数字/null 转换、百分比/美元/耗时/Token 格式化、`higherIsBetter` 正反向极性判断（含成本下降为 `"good"`、通过率下降为 `"bad"`）。
  - `web/src/lib/__tests__/traceLayout.test.ts`：覆盖嵌套 Span 树拍平深度、折叠隐藏子节点、`SpanType` 与 `errorsOnly` 过滤保留祖先链、时间轴 `offsetPct` / `widthPct` 边界（含 `0ms` Span 最小可见宽度）、以及 `findAncestorSpanIds` 定位深层证据 Span。
- **端到端联调验证步骤（可选在交付前实测记录）**：
  1. 启动基础设施与后端：`docker compose up -d`、`uv run uvicorn prismeval.api.app:create_app --factory --port 8000`、`uv run prismeval worker`；
  2. 启动前端：`cd web && npm run dev`；
  3. 浏览器打开 `http://localhost:5173`，完整走通闭环：
     - 在 **Runs Console** 点击 `+ New Eval Run` 用 `mock` Runner 发起 `k=2` 评测 → 观察 **SSE 实时进度条**推进至 `completed` → 自动刷新 KPI、`Pass@k / Pass^k` 与 Case/Trial 表；
     - 点击任一 Trial 进入 **Trace Explorer** → 查看 OTel Span 瀑布时间轴 → 点击 `evidence_span_ids` 高亮定位并懒加载冷 Payload → 点击 `Regrade` 触发重评；
     - 进入 **Compare** 页选择 Baseline 与 Candidate Run → 查看带 95% Bootstrap CI 的指标对比卡、标红 Regression 退化题与失败 Tag 变化 → 点击退化题 `Candidate Trace` 直达对应 Trace 时间轴。
