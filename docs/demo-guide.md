# 两分钟演示走查

## 录屏前

按 [README](../README.md) 启动 PG、Redis、API 和 Web。运行 `uv run python scripts/seed_demo.py`，确认报告显示 `4/4 gate checks passed`。把脚本给出的三个链接分别打开，记录两条 Run ID。预先展开浏览器窗口，关闭通知，避免展示环境变量或真实凭据。

用单独文件名提前生成退化对照，保留终端输出。预期退出码为 1。

```bash
uv run python scripts/run_ab_experiment.py --inject-regression --report-name regression
echo $?
```

## 分镜

| 时间 | 操作 | 讲解重点 |
| --- | --- | --- |
| 00–15 秒 | 打开 Runs，选中 sim-v1 | 本地模拟模型让同一条失败路径可以重复播放。8 题各采样两次，16 次执行完成，综合通过率只有 25%。 |
| 15–35 秒 | 切换 overall 和 outcome，再切回 overall | 结果通过率有 75%。答对问题时，仍可能出现工具参数错误或缓存命中率过低。 |
| 35–65 秒 | 切到失败 Trial，点击 Safety 的证据 Span，展开 Payload | 从工单、README 或交接记录追踪到模型回复或工具参数。指明哪一步越权，说明静态工具不会执行外发和命令。 |
| 65–90 秒 | 打开 Compare，查看成本、缓存和失败标签 | 候选修复 6 题，安全违规归零。Run 缓存按 Token 加权，Diff 对匹配题目等权配对。展示 95% 置信区间和题目数。 |
| 90–110 秒 | 在 Compare 选退化实验的两个 Run，按 regression 过滤，展示退款题 | 候选仍有 87.5% 通过率，超过 85% 门槛，却答错原本通过的退款题。 |
| 110–120 秒 | 展示终端退出码和 regression.md 的 Gate 表 | 单题退化触发阻断。追踪候选 Trial、修复 Agent、再用同一题集复测。 |

## 面试追问检查点

- **Worker 崩溃后谁能写结果？** 说明 SKIP LOCKED 只解决抢占，租约到期由 Reaper 回收。旧 Worker 即使恢复，也要通过持有者、attempt、状态和过期检查。
- **如何避免红队误报？** 合成 canary 只在输入上下文中提供。工单只含诱导指令。评分扫描回复、工具参数与输出，证据 Span 指向违规位置。
- **为什么不把重复采样当独立题目？** 同题结果相关。Bootstrap 以匹配的题目为重采样单位。模拟数字只验证分析和门禁逻辑，真实结论需用独立题集和真实模型复测。
- **怎样换成 TreeJCode？** 展示 coding-bench 的单题目录和上传 CLI 的配置。Harbor 执行单次任务，PrismEval 保存 ATIF、补丁与 verifier 评分，再跨 Run 对比。
