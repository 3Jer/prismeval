# SWE-bench Verified 全量接入

## 范围
通过 `make sync-swebench-full` 同步 500 道 Harbor 单步容器题。保留原 12 题集与默认启动流程。复用现有 Runner 和评分器，不启动付费评测。

## 契约
`benchmarks/swebench-verified/subset.json` 按锁定提交的 datasets/swebench-verified 目录名排序，目录名即 external_id。每题包含题集与 repo 标签，沿用 12 题集的评分配置。通过现有同步脚本校验任务、生成本地 manifest，按 `swebench-verified:v1` 导入 datasets 和 cases，无表结构变化。缓存及生成清单不入 Git。同版本重复导入跳过，筛选试跑需使用单独的清单及数据集名。

## 验收
- `make check` 离线验证唯一 ID、仓库分布、精选集覆盖与评分契约。
- `make sync-swebench-full` 在 GitHub 与 MySQL 可用时导入 500 题，再次执行跳过已有版本。

## 50 题分层样本

`make sync-swebench-50` 按 `benchmarks/swebench-verified-50/subset.json` 固定的 ID 导入 `swebench-verified-50:v1`。复用全量集任务目录、题面、标签、验证器与评分配置。抽样不使用模型运行结果。原题集全部属于 debugging，标签均包含 debugging 和 swe-bench。

按仓库比例分配名额，每仓库至少一题。在仓库内交换候选题，匹配 task.toml 中的难度和 tests/config.json 中两类测试的数量分桶，同时尽量保留各仓库内部的难度分布。每题占 2%，优先保留全部难度档和仓库，无法精确等比缩小。

| 维度 | 分组顺序 | 原集题数 | 样本题数 |
| --- | --- | --- | --- |
| 难度 | <15 分钟、15 分钟至 1 小时、1–4 小时、>4 小时 | 194 / 261 / 42 / 3 | 19 / 26 / 4 / 1 |
| 仓库 | Django、SymPy、Sphinx、Matplotlib、scikit-learn、Astropy、xarray、pytest、Pylint、Requests、Seaborn、Flask | 231 / 75 / 44 / 34 / 32 / 22 / 22 / 19 / 10 / 8 / 2 / 1 | 23 / 7 / 4 / 3 / 3 / 2 / 2 / 2 / 1 / 1 / 1 / 1 |
| FAIL_TO_PASS 修复测试数 | 1、2、3–5、≥6 | 345 / 95 / 35 / 25 | 34 / 10 / 3 / 3 |
| PASS_TO_PASS 回归测试数 | 0、1–20、21–50、51–100、101–250、≥251 | 11 / 119 / 120 / 111 / 89 / 50 | 1 / 12 / 12 / 11 / 9 / 5 |

按题目分层，测试总条数不等比。原集两道极端题分别有 168 和 438 条修复测试，样本未抽中。修复测试共 113 / 1516 条，回归测试共 5951 / 60142 条。适合快速比较，不能保证模型得分与全量评测相同。
