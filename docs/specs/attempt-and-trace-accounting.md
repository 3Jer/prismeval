# TreeJCode 轨迹计量与评分隔离

## 边界

修复归档轮数、工具结果、压缩计量与重试评分。保留原始 ATIF 步骤、最终文本、已有工具信号与 FSM。两仓仅通过 JSONL 对接。历史产物可重新解析，不批量重写冷存储或已完成实验。

## 接口与存储契约

- L1 storage 提供纯字典 ATIF 轮次判定，供 runner 和 tracer 复用。agent 步骤中仅零次模型调用且无工具、结果和指标的记录不算轮次。工具按调用 ID 匹配，缺失结果交给 unfinished，空输出仍是已完成。
- TreeJCode 的 compact_event.usage 只含本次已记入会话的摘要调用之和，包括重试。与 llm_response 共用 input_tokens、output_tokens、cache_read_tokens、cache_write_tokens。上下文压缩前后长度不表示账单。ATIF 用 extra.events 透传。
- final.usage 与 ATIF final_metrics 表示会话累计值。按字段对主调用、压缩和子代理独立计量，根 Span 仅补累计值高出的部分，差额保存到 prismeval.unattributed_usage，不推断属于哪次压缩。缓存是输入子集。效率预算只加输入和输出。
- Alembic 0003 为 grade_results 新增非负 attempt。唯一键为 (trial_id, attempt, grader_name, dimension)。旧评分早于当前领取时间时标为 0（未知历史尝试），其余回填当前 attempt。重评仅替换同次评分。保留租约双重校验，评分详情、运行统计与 badcase 仅使用当前尝试。降级仅保留当前评分。

## 验收

在两仓分别运行 `make check`。在 PrismEval 的独立测试库运行 `uv run alembic upgrade head` 及 `uv run pytest tests/integration -m "integration and not docker"`。覆盖 1/2 轮与超限、空与部分返回、压缩 270 + 310 = 580 超过 400，以及写分后过期重领、执行失败无历史标签。
