# 最终本机验证 — 2026-12-11

在干净代码提交 `95493dc407868d5739771871f8234947c5d7db66` 上，使用本仓库新建的独立 `.venv`、CPython 3.12.10 / Windows 11 执行 `python -m pytest -q`：**45 passed in 64.82s**，退出码0。

原始证据：[run.json](../../reports/runs/20261211T123855887211+0800-final-verification/run.json)、[pytest输出](../../reports/runs/20261211T123855887211+0800-final-verification/pytest_stdout.txt)、[环境快照](../../reports/runs/20261211T123855887211+0800-final-verification/environment.txt)。固定依赖见 `requirements-repro.txt`；editable安装及 `pip check` 均成功。

## 本轮实现及复核

- `ea0a155`：带版本检查及CAS的局部改稿、资产失效/复用、旧版本保留、HITL新进程恢复、严格HTTP Planner来源。
- `78c7c44`：保存上述干净代码上的30项测试、144条离线轨迹、局部改稿与跨进程HITL证据，见[对比说明](../eval_comparison.md)。A1/A2/A3 `pass^3`仍为6.25%/81.25%/100%，限定为规则基准。
- `9ddf114`：独立审查发现并修复缺失/损坏媒体静默出片、中文被ASCII过滤、HTTP重定向携带凭据、远端明文HTTP、MCP小数截断及错误集合类型等边界。
- `95493dc`：固定独立环境、安装说明与Windows CI；本报告45项测试覆盖当前代码，而非只沿用旧版本测试结论。

## 跨仓库联调

同一CutFlow提交与Gateway `f32c359`在两份干净工作区上完成三进程HTTP联调。fixture返回的三个镜头ID均保留，Planner记录`source=http`，Critic通过，实际媒体生成并哈希校验，SSE第一帧早于末帧。

详细请求与指标证据见[Gateway正式联调报告](https://github.com/FishBall30/AIGC-Gateway-Runtime/blob/67d22da217a3cc93474707dab58f0a738395b4ef/docs/experiments/day2_gateway_bridge.md)。上游是明确标识的确定性fixture，不是商业LLM。用户本轮选择先完成本地联调。

## 可现场展示的产物

本机持久HITL输出位于 `artifacts/chinese_review/renders/draft_55472612fe/v2/`：12秒、96帧的无声AVI，单独WAV与SRT，以及版本化JSON；中文分镜图已实际打开检查。文件不纳入Git，使用[Windows复现命令](../reproduce_windows.md)可重建，并以CLI打印的新路径为准。

素材为Pillow卡片与正弦波节奏测试音，不能称作扩散生图、可懂人声TTS或真实文生视频。当前架构为具名职责节点组成的角色化工作流；本地默认没有多个自治LLM互相对话，HTTP可替换的是storyboard规划，意图解析仍是规则实现。真实模型质量、云端计费、生产可靠性、剪映导入兼容及个人掌握程度均不由这些测试证明。
