# Task Spec: Day X - [MXX] 模块名称

> 执行前请先阅读仓库根目录 `AGENTS.md` 与 `ARCHITECTURE.md`。

## 1. 目标与边界

### 本次做什么
- [ ] ...

### 明确不做什么（严禁越界）
- 不实现 ...
- 不修改 ...

## 2. 目录与文件清单

新增 / 修改以下文件（均位于 `/home/yefei/projects/prismeval`）：
- `src/prismeval/...`
- `tests/...`

## 3. 数据模型 / 接口契约

### 3.1 表结构 / Enum / 状态机（如适用）
- 字段名、类型、约束、索引、默认行为

### 3.2 Python 接口 / Protocol / API Schema（如适用）
- 精确方法签名、HTTP Method + Path、请求/响应字段、错误码

## 4. 关键边界条件与不变量
- 并发、幂等、超时、错误处理等必须满足的语义

## 5. 验收标准（必须可自动验证）

交付前必须运行并通过以下全部命令：

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest ...
```

附加验证步骤（如 `curl` / CLI 命令）：
- ...
