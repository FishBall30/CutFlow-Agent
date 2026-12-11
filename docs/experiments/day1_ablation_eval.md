# Day 1 实验与评测报告：CutFlow-Agent 16 场景消融实验（pass@1 & pass^3）

> **2026-12-11 后续核验勘误**：下述原始数值与运行记录保留。文中“真实 TTS / AI 配音”应理解为按文字长度生成的有效 WAV 节奏测试音；它不是可懂人声或训练过的 TTS。Planner是规则实现，结论仅适用于该回归集，不能作为外部模型 pass^3。详见 [评测口径说明](../eval_comparison.md)。

- **运行时间（UTC+8）**：`2026-12-11T10:56:27+08:00`
- **代码 Commit SHA**：`4f39d4782215f2451254b8ff76b782324d18b833`（运行前工作区干净：`True`）
- **Python 环境**：`3.12.10` / `Windows-11-10.0.26300-SP0`
- **Pytest 退出码**：`0`（详见 `reports/runs/day1_eval/pytest_stdout.txt`）

## 1. 消融实验核心结果（16 场景 × 3 Trials = 48 次完整轨迹 / 组）

| 配置 | pass@1 | pass^3 (τ-bench一致性) | Trial 完成率 | Timeline 合规率 | MCP 工具成功率 | Replan 触发 / 恢复率 | 平均步数 | P95 延迟 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `A1_baseline_single_pass` | 6.2% | **6.2%** | 6.2% | 100.0% | 100.0% | 0 / N/A | 7 | 778.43 |
| `A2_multi_agent_replan` | 81.2% | **81.2%** | 81.2% | 100.0% | 100.0% | 45 / 80.0% | 11.69 | 1167.11 |
| `A3_full_cutflow_agent` | 100.0% | **100.0%** | 100.0% | 100.0% | 100.0% | 45 / 100.0% | 11.69 | 942.35 |

## 2. 结论分析

1. **为什么单次开环基线（A1）`pass^3` 仅 6.25%（1/16）？—— 真实音画时长漂移现象**：
   - 在本轮评测中，16 个场景里有 15 个包含 AI 配音（仅 S08 为无配音）。首轮规划生成的口播文案平均约 22–25 字/镜头，经 `synthesize_voiceover` 按自然语速合成真实 WAV 后，实际音频时长超过分镜预设预算，导致总视频时长偏离目标 > 25%。这精准复现了短视频创作 Agent 的核心痛点：**LLM 无法在调用 TTS 前精准预估音频时长**。
2. **Critic + Cyclic Replan 的收益（A2：6.25% -> 81.25%）**：
   - 引入 `QualityCritic -> ScriptPlanner` 闭环重规划后（A2），Critic 基于 TTS 实际返回的 `voiceover_duration_ms` 检测到时长超标及违禁词泄露，将具体诊断与字数压缩建议回传给 Planner，1 轮 Replan 内将 12 个失败场景全部拉回达标（Replan 恢复率 80.0%，剩余 3 个失败均为关闭记忆导致的隐式偏好缺失）。
3. **Dual-Tier Memory 的收益（A3：81.25% -> 100.0%）**：
   - 在跨会话偏好继承场景（S04, S05, S07，如用户长期偏好 16:9 横屏/1:1 方屏及禁用感叹号），关闭记忆的 A2 无法获知隐式偏好导致画幅或文案失配；开启 SQLite `LongTermMemory` 后（A3），同时保持“显式指令优先于历史偏好”（S06），全 16 场景 `pass@1` 与 `pass^3` 均达到 **100.0%**，Replan 恢复率 **100.0%（45/45）**。
4. **MCP 工具容错验证（S15–S16）**：
   - 在向 `synthesize_voiceover` 与 `generate_storyboard_frame` 注入连续 2 次瞬态超时的情况下，MCP Client 自动重试全部恢复，工具调用最终成功率 **100.0%**。
5. **局限与 Day 2 计划**：
   - 本轮 Day 1 评测使用 `DeterministicCreativePlanner` 保障零 API Key 环境下的 100% 可复现性；Day 2 将接入真实大模型 API（Doubao Ark / DeepSeek / OpenAI）在相同 16 场景上跑真实 LLM `pass^3` 评测并记录 Bad Case 归因。

## 3. 原始产物路径

- 机器可读运行元数据：`reports/runs/day1_eval/run.json`
- 16 场景逐例消融详情：`reports/runs/day1_eval/ablation_report.json`
- 完整 Pytest 原始输出：`reports/runs/day1_eval/pytest_stdout.txt`
