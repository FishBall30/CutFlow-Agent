# CutFlow-Agent

> 面向短视频与多模态内容创作场景（如剪映 / CapCut / 即梦 / 醒图）的**多智能体创作编排、原生 MCP 媒体工具引擎与 τ-bench 风格评测系统**。

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Protocol: MCP JSON-RPC 2.0](https://img.shields.io/badge/MCP-JSON--RPC%202.0-green.svg)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

## 1. 解决什么问题

真实创作场景中，用户给出的往往是一句模糊需求（例如 *"帮我把海边旅行素材剪成 12 秒治愈 Vlog，不要感叹号"*），但落地为可播放的多轨作品需要跨越五个核心工程挑战：
1. **长程规划与闭环自纠（Cyclic Planning）**：一次性开环生成的分镜极易出现时长超标、违禁文案泄露、音画不同步，必须引入 `QualityCritic -> ScriptPlanner` 有界重规划环路。
2. **断点续跑与人工介入（Durable Checkpointing & HITL）**：创作流程耗时长且常需用户确认分镜草稿，必须支持 SQLite WAL 状态快照与 `interrupt_before` 恢复。
3. **标准化工具协议（Native MCP Server / Client）**：将云相册检索、分镜生图、AI 配音、文案改写、时间线合成解耦为符合 **MCP 2024-11-05 (JSON-RPC 2.0)** 协议的工具与资源，并内置参数 Schema 校验/自动修复与瞬态故障重试。
4. **双层记忆与多模态混合检索（Dual-Tier Memory + Hybrid RAG）**：短期上下文按 Token 预算滚动摘要压缩，长期记忆持久化用户画幅/节奏/禁忌偏好（带时间衰减与显式覆盖），云相册检索融合 BM25 + 向量余弦 + RRF。
5. **可量化评测体系（τ-bench 风格 `pass^k`）**：不只看单次 `pass@1`，通过 16 场景 × 3 轮消融实验衡量多轮一致性 `pass^3`、时间线 Schema 合规率、Replan 恢复率与故障注入鲁棒性。

## 2. 系统架构

```mermaid
flowchart TD
    U["用户模糊创作需求"] --> IC["IntentClarifier<br/>融合长期偏好记忆与显式约束"]
    LTM[("SQLite LongTermMemory<br/>偏好衰减 + 历史草稿")] <--> IC
    IC --> SP["ScriptPlanner<br/>长程分镜规划 (OpenAI兼容 / 本地确定性引擎)"]
    SP --> AS["AssetScout<br/>调用 MCP: search_cloud_album (BM25+Vector+RRF)"]
    AS --> CE["CreativeExecutor<br/>调用 MCP: rewrite_caption / generate_storyboard_frame / synthesize_voiceover"]
    CE --> TC["TimelineCompiler<br/>类剪映多轨 Draft DSL + 区间冲突检测/磁吸修复"]
    TC --> QC{"QualityCritic<br/>Schema/时长/合规/多模态覆盖打分"}
    QC -- "不达标且未超重试上限 (Replan)" --> SP
    QC -- "通过 / 达上限" --> RE["RenderExport<br/>调用 MCP: compose_timeline_video + 写回 Episodic Memory"]
    RE --> OUT["输出: draft_content.json / subtitles.srt / master_audio.wav / preview.avi"]
    CKPT[("SQLite WAL Checkpointer<br/>每步快照 / HITL 暂停恢复")] -.-> SP
    CKPT -.-> QC
```

## 3. 目录结构

```text
CutFlow-Agent/
├── src/cutflow_agent/
│   ├── models.py          # CreativeBrief / StoryboardShot / AssetItem / TimelineDraft 领域模型
│   ├── timeline.py        # 多轨时间线编译、区间重叠/音画溢出校验、磁吸修复与 SRT 导出
│   ├── state_graph.py     # 类 LangGraph 循环状态图运行时、防死循环守卫、SQLite Checkpointer、HITL
│   ├── rag.py             # 云相册多语言混合检索（BM25 + N-gram TF-IDF 余弦 + RRF）
│   ├── media_engine.py    # 真实多模态合成（Pillow 分镜图 + Wave 音节节奏配音 + OpenCV 转场视频）
│   ├── mcp_protocol.py    # 原生 MCP JSON-RPC 2.0 Server/Client（stdio/进程内）、Schema 修复、故障注入
│   ├── memory.py          # WorkingMemory（Token 预算压缩）+ LongTermMemory（SQLite 偏好衰减/覆盖）
│   ├── llm_client.py      # OpenAI 兼容 API（Doubao Ark / DeepSeek / OpenAI）与确定性 CI 规划器
│   ├── workflow.py        # Multi-Agent 创作编排主流程
│   ├── evaluator.py       # 16 场景 × k-trials 消融评测套件（pass@1 / pass^3 / Replan 恢复率）
│   └── cli.py             # CLI：run / eval / mcp-server
├── tests/                 # 单元、MCP 协议、状态恢复、端到端多模态渲染与消融回归测试
├── scripts/               # 可复现实验脚本（绑定 Git SHA 与原始 stdout 留档）
├── docs/                  # 架构设计、实验报告与每日开发日志
└── reports/runs/          # 机器可读 JSON 指标与原始运行日志
```

## 4. 快速开始

```bash
# 1) 运行完整单元与端到端测试（零 API Key 可直接复现）
PYTHONPATH=src pytest -v

# 2) 运行一次端到端多模态创作（输出 draft_content.json + subtitles.srt + master_audio.wav + preview.avi）
PYTHONPATH=src python -m cutflow_agent.cli run --prompt "帮我把海边日落旅行素材剪成12秒治愈Vlog，不要感叹号"

# 3) 接入真实大模型（豆包 Ark / DeepSeek / OpenAI 兼容协议）
# export OPENAI_API_KEY="your-key"
# export OPENAI_BASE_URL="https://ark.cn-beijing.volces.com/api/v3"
# export OPENAI_MODEL="doubao-seed-1-6"
PYTHONPATH=src python -m cutflow_agent.cli run --use-live-llm --prompt "15秒咖啡探店胶片风Vlog"

# 4) 启动原生 MCP JSON-RPC 2.0 stdio Server
PYTHONPATH=src python -m cutflow_agent.cli mcp-server

# 5) 复现 16 场景 × 3 Trials 消融评测（pass@1 & pass^3）
PYTHONPATH=src python -m cutflow_agent.cli eval --k-trials 3
```

## 5. 实验记录与迭代路线

- **Day 1（2026-12-11）**：完成核心 StateGraph 运行时、Timeline DSL、原生 MCP Server/Client、混合检索 RAG、双层记忆、多模态合成渲染与 16 场景离线消融评测（实测数据见 `docs/experiments/day1_ablation_eval.md` 与 `reports/runs/day1_eval/`）。
- **Day 2（计划）**：接入真实大模型 API（Doubao Ark / DeepSeek）与 `AIGC-Gateway-Runtime` 推理网关，执行 Live LLM `pass^3` 评测与 Bad Case 归因优化。
- **Day 3（计划）**：补充多轮交互改稿（HITL 命令行交互演示）与最终 Prompt/路由优化前后对比报告。
