# CutFlow-Agent 架构设计说明

> 2026-12-11 核验补充：默认媒体是分镜卡/节奏测试音/无声预览，Planner是规则后端；旧说明中的 TTS 和“永不崩溃”不表示真实模型效果或绝对保证。最新边界、局部改稿设计与副作用恢复限制见 [eval_comparison.md](eval_comparison.md)。MCP实现为核心子集，未做全协议认证。

## 1. 为什么采用 Cyclic StateGraph 而非线性 Chain？

线性 Chain（Prompt -> Tool -> Output）在多模态创作场景下有三个致命缺陷：
1. **时长与音画漂移**：文案由 LLM 生成，但真实配音时长只有调用 TTS 后才能获知，导致时间线总时长经常偏离用户目标（如要求 12s 实际 18s）。
2. **硬约束漏网**：如“禁用感叹号”“禁止出现促销词”等负向约束，LLM 在长输出中容易违背。
3. **无持久化与人工介入**：长流程中任何一步失败都会丢失前面已花费成本生成的素材。

`CutFlow-Agent` 通过显式有环状态图（`StateGraph`）解决上述问题：
- 每个节点仅返回状态增量（state patch），便于追踪和回滚。
- 每完成一个节点，通过 `SQLiteCheckpointer`（WAL 模式）写入持久化快照，支持进程崩溃恢复和 `interrupt_before={"render_export"}` 的人工审片确认（HITL）。
- `max_steps` 与 `max_replans` 双重守卫防止 Critic 无限打回引发死循环与 Token 爆炸。

## 2. 类剪映时间线 DSL 与冲突修复算法

`TimelineDraft` 将作品抽象为 `video`、`audio`、`subtitle`、`effect` 多条轨道（`Track`），每条轨道包含按 `[start_ms, end_ms)` 排列的 `Clip`：
- **校验器（`TimelineCompiler.validate`）**：对每条轨道按起始时间排序后执行单趟区间扫描（$O(N \log N)$），检测非法区间、同轨重叠、主视频轨黑屏空洞（dead-air gap），以及音轨/字幕轨相对主视频轨的溢出（容忍阈值 250ms）。
- **磁吸修复器（`TimelineCompiler.repair_overlaps_and_gaps`）**：模拟剪映主轨磁吸（Magnetic Timeline），自动消除主视频轨空隙与重叠，并对音轨/字幕轨做波纹右移与尾端裁剪，确保渲染器永不崩溃。

## 3. 原生 MCP 协议与工具容错

`mcp_protocol.py` 直接实现 JSON-RPC 2.0 规范（`initialize` / `tools/list` / `tools/call` / `resources/list` / `resources/read`）：
- **Schema 校验 + 安全类型修复**：大模型经常把整型参数 `top_k: 3` 错传成字符串 `"3"`，中间件在不改变语义的前提下自动强转并记录 `repairs` 审计日志；若缺失必填参数则严格返回 `-32602` 错误。
- **瞬态重试与混沌注入**：`MCPServer.inject_transient_faults` 可按工具注入瞬态上游超时，`MCPClient` 自动执行重试并记录 `attempts`，在基准测试中验证工具链路稳定性。

## 4. 评测设计（为什么必须测 `pass^k`？）

参考 Sierra Research 的 **τ-bench** 思路：用户对创作产品的信任取决于“每次用都稳”，而不是“抽卡 5 次成功 1 次”。
- `pass@1`：首次运行通过率。
- `pass^k`（本仓库默认 $k=3$）：同一场景连续独立运行 3 次**全部通过**的场景比例。若单次成功率 80%，三次全过仅 $0.8^3 = 51.2\%$，能迅速暴露 Agent 的脆弱性。
