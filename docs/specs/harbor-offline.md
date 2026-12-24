# Harbor 评测网络隔离

## 目标与范围

所有通过 HarborRunner 执行的单步 Linux Docker 任务使用 Harbor 原生出站控制。环境、共享验证和独立验证默认断网。TreeJCode 在执行阶段只允许访问运行时 TREEJCODE_BASE_URL 指定的推理主机。其他 Harbor 内置安装型 Agent 沿用 Harbor 的推理端点识别。宿主机下载题目、构建镜像、独立 Judge 和推理服务内部行为不在容器策略范围内。

## 契约

仅修改 L3 适配器及测试，无表结构或 API 变更。将任务复制到 attempt 工作目录，覆盖任务声明的公开网络及额外主机，保留来源和原题。缺省端点时 TreeJCode 完全断网，非法端点、Windows 或不支持隔离的 Docker 环境拒绝执行。主机级放行覆盖该主机上的所有端口。允许 Harbor 在工作线程执行 Docker 内核探测，取代 Day 3 对探测的统一拒绝。仅运行时解析推理地址，不向任务文件写入 URL。

## 验收

- `uv run pytest tests/unit/test_harbor_runner.py` 验证本地、远程、主机限制、非法配置及原题不变。
- `uv run pytest tests/integration/test_coding_bench_docker.py -m docker` 验证真实 Docker 执行。
- `make check` 检查全仓。
