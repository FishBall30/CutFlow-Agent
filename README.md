# CutFlow-Agent

**12月12日新增证据**：[批准后出片失败与跨进程恢复](docs/experiments/review_recovery_2026-12-12.md)。干净实现`047963b`上76项测试通过；损坏v2素材后批准持久化、导出明确失败，恢复相同字节后新进程只重跑导出，审批数保持2、版本仍为v2，12个v1文件哈希不变。审批目前绑定版本而非文件内容摘要，该限制与预期失败日志一并保存。

**复现与交付入口**：[Windows独立环境](docs/reproduce_windows.md) · [Day2逐步命令与原理](docs/day2_walkthrough.md) · [此前45项验证](docs/experiments/final_verification_2026-12-11.md) · [实测与边界对照](docs/eval_comparison.md)。已完成局部改稿、跨进程HITL及本地网关联调；外部LLM未测。

**Day3与最终验收**：[质量门禁、显式审片和评测原理](docs/day3_walkthrough.md)。质量不合格且重规划预算耗尽时返回 `quality_rejected`，保留失败草稿及原因，禁止导出。人工审片的批准/拒绝绑定当前版本，修改后再次等待批准。`scripts/run_day3_acceptance.py` 保存全套测试、八步独立进程审片、媒体解码、历史资产哈希和144条离线消融轨迹；源码SHA及摘要在运行前后比对。

[最终正式报告](docs/experiments/day3_final_acceptance_2026-12-11.md)：2026-12-11在干净实现 `e8eae5d` 上 **76项测试通过（63.79秒）**；八步跨进程审片通过，最终AVI真实解码96帧/8fps，主WAV为12秒，20个历史资产摘要保持不变。144条规则消融的pass^3分别为6.25%／81.25%／100%，失败轨迹完整保留；它们不是外部模型或官方基准成绩。

Day2补充验收：公开CLI新增`refine --workspace ... --thread-id ... --instruction ... --expected-version N`；局部组合指令有明确作用范围，支持不同工作目录下的独立进程继续编辑。`scripts/run_day2_acceptance.py`在干净提交上执行全量测试及六次CLI场景，保存版本、素材SHA-256与预期失败日志。详见上述逐步教程。

[Day2正式报告](docs/experiments/day2_acceptance_2026-12-11.md)：**63项测试通过**，6次独立CLI验证v1→v4；指定第2镜头的组合修改重建1图/1音、复用3图/3音，32个版本资产哈希保留。运行日期为12月11日。

> 面向短视频与多模态内容创作场景（如剪映 / CapCut / 即梦 / 醒图）的**多智能体创作编排、原生 MCP 媒体工具引擎与 τ-bench 风格评测系统**。

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Protocol: MCP JSON-RPC 2.0](https://img.shields.io/badge/MCP-JSON--RPC%202.0-green.svg)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> **展示边界（2026-12-11 审计）**：这是本地创作编排与媒体工程学习项目。默认 Planner 是规则实现；检索向量是 N-gram TF-IDF，并非训练过的 dense embedding；图片是 Pillow 分镜卡；WAV 是按文字长度生成的节奏测试音，不是可懂人声；AVI 是无音轨预览，WAV/SRT 单独输出。草稿是自定义 DSL，不承诺可直接导入剪映。真实外部 LLM 尚未实测，HTTP fixture 联调也不会计为真实 LLM 效果评测。

**已增加**：`refine(thread_id, instruction)` 局部改稿、版本化不可覆盖素材、HITL 跨进程恢复演示、严格 HTTP Planner 和输入边界测试。规划中的 Day 2/3 功能提前在 **12 月 11 日**实现；提交和日志使用实际日期，不预造未来活动。对比与限制见 [docs/eval_comparison.md](docs/eval_comparison.md)。

## 1. 解决什么问题

真实创作场景中，用户给出的往往是一句模糊需求（例如 *"帮我把海边旅行素材剪成 12 秒治愈 Vlog，不要感叹号"*），但落地为可播放的多轨作品需要跨越五个核心工程挑战：
1. **长程规划与闭环自纠（Cyclic Planning）**：一次性开环生成的分镜极易出现时长超标、违禁文案泄露、音画不同步，必须引入 `QualityCritic -> ScriptPlanner` 有界重规划环路。
2. **断点续跑与人工介入（Durable Checkpointing & HITL）**：创作流程耗时长且常需用户确认分镜草稿，必须支持 SQLite WAL 状态快照与 `interrupt_before` 恢复。
3. **标准化工具协议（Native MCP Server / Client）**：实现 **MCP 2024-11-05 (JSON-RPC 2.0) 核心子集**的工具与资源、初始化通知、参数校验/修复与有限重试。未实现完整 JSON Schema、Streamable HTTP、认证或全部协议能力，内部 `structuredContent` 是扩展，不能称为完整合规认证。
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
    QC -- "通过" --> REVIEW{"启用人工审片？"}
    QC -- "不通过且预算耗尽" --> REJECT["quality_rejected<br/>保留失败草稿 / 禁止导出"]
    REVIEW -- "自动流程 / 当前版本明确批准" --> RE["RenderExport<br/>调用 MCP: compose_timeline_video + 写回 Episodic Memory"]
    REVIEW -- "等待 / 拒绝 / 修改后重新确认" --> HOLD["持久化审批状态与版本"]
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
│   ├── media_engine.py    # 本地测试媒体（Pillow 分镜卡 + Wave 节奏音 + OpenCV 无声预览）
│   ├── refinement.py      # 白名单局部编辑、媒体依赖失效、版本化草稿
│   ├── mcp_protocol.py    # 原生 MCP JSON-RPC 2.0 Server/Client（stdio/进程内）、Schema 修复、故障注入
│   ├── memory.py          # WorkingMemory（Token 预算压缩）+ LongTermMemory（SQLite 偏好衰减/覆盖）
│   ├── llm_client.py      # OpenAI 兼容 API（Doubao Ark / DeepSeek / OpenAI）与确定性 CI 规划器
│   ├── workflow.py        # Multi-Agent 创作编排主流程
│   ├── evaluator.py       # 16 场景 × k-trials 消融评测套件（pass@1 / pass^3 / Replan 恢复率）
│   └── cli.py             # CLI：run / refine / eval / mcp-server
├── tests/                 # 单元、MCP 协议、状态恢复、端到端多模态渲染与消融回归测试
├── scripts/               # 可复现实验脚本（绑定 Git SHA 与原始 stdout 留档）
├── docs/                  # 架构设计、实验报告与每日开发日志
└── reports/runs/          # 机器可读 JSON 指标与原始运行日志
```

## 4. 快速开始

```bash
# 0) Python 3.11+；本机验证使用 3.12.10
python -m pip install -e ".[media,dev]"
# 1) 运行完整单元与端到端测试（零 API Key 可直接复现）
PYTHONPATH=src pytest -v

# 2) 运行一次端到端多模态创作（输出 draft_content.json + subtitles.srt + master_audio.wav + preview.avi）
PYTHONPATH=src python -m cutflow_agent.cli run --prompt "帮我把海边日落旅行素材剪成12秒治愈Vlog，不要感叹号"

# 3) 接入真实大模型（豆包 Ark / DeepSeek / OpenAI 兼容协议）
# export OPENAI_API_KEY="your-key"
# export OPENAI_BASE_URL="https://ark.cn-beijing.volces.com/api/v3"
# export OPENAI_MODEL="your-provider-model-id"
PYTHONPATH=src python -m cutflow_agent.cli run --use-live-llm --prompt "15秒咖啡探店胶片风Vlog"

# 4) 启动原生 MCP JSON-RPC 2.0 stdio Server
PYTHONPATH=src python -m cutflow_agent.cli mcp-server

# 5) 复现 16 场景 × 3 Trials 消融评测（pass@1 & pass^3）
PYTHONPATH=src python -m cutflow_agent.cli eval --k-trials 3

# 6) 暂停审片；后续用输出的 thread_id、version 显式批准或拒绝
python scripts/demo_hitl_cli.py --pause-only
python scripts/demo_hitl_cli.py --thread-id <ID> --instruction "把第1个镜头文案改为「海风轻轻吹过」" --expected-version 1 --pause-only
python scripts/demo_hitl_cli.py --thread-id <ID> --decision approve --expected-version 2

# 7) 清洁代码提交上记录完整测试、改稿、跨进程恢复及离线 pass^3
python scripts/run_refinement_eval.py
```

Windows PowerShell 可用 `python -m pip install -e ".[media,dev]"` 后省去 `PYTHONPATH=src` 前缀。本机包版本快照见 `requirements-repro.txt`；该文件记录已验证环境，不表示跨系统逐位复现。

`--use-live-llm` 现在默认严格失败：缺 Key、HTTP/JSON/分镜字段错误均报错，不再静默回落到规则 Planner。Python API 可显式指定 `allow_fallback=True`，此时 `planner.calls` 会记录 `source=fallback`；`source=http` 仅证明走过 HTTP，不证明上游是商业模型。意图解析仍使用规则 `parse_brief`，在线模型只参与分镜规划。

```python
from cutflow_agent.workflow import CutFlowOrchestrator
agent = CutFlowOrchestrator("artifacts/my_demo")
first = agent.run("12秒海边旅行，不要感叹号")
second = agent.refine(first.thread_id, "把第2个镜头改短到2秒", expected_version=1)
print(second.state["last_refinement"])
agent.long_term_memory.close()
agent.checkpointer.close()
```

支持的完整指令：单镜头时长、带引号的单镜头文案、`改用16:9横屏`、`去掉所有感叹号`、`语气更活泼`；未知或混杂指令拒绝。时长修改波纹移动后续片段，必要时缩短目标镜头文案并记录 `trimmed_narrations`。字幕、测试音与画面统一重新编译；最终 AVI/WAV 仍整片重合成，只复用未变化的上游素材，不能据此宣称固定节省 70% 成本。

跨进程人工审片：先运行 `python scripts/demo_hitl_cli.py --pause-only`，保存输出的 `thread_id`；修改时使用 `--instruction TEXT --expected-version N --pause-only`，检查新版本后单独传 `--decision approve` 或 `--decision reject` 与新版本号。只输入修改指令不会隐式批准；交互输入结束时草稿继续待审。不同工作目录下运行时始终传相同的绝对 `--workspace`。SQLite 只恢复状态，不提供外部副作用 exactly-once；同一 thread 的执行仍应串行化，CAS 防止并发编辑静默覆盖但不替代分布式租约。

出片前重新检查每张分镜图和每段WAV；缺失、损坏、PCM格式不符均失败，修复文件后可从失败checkpoint继续。中文卡片在Windows使用系统微软雅黑/黑体，不复制字体入库；Linux可安装Noto CJK，或设置`CUTFLOW_FONT_PATH`为已授权的CJK字体文件。无CJK字体时卡片显示明确提示，原文保存在PNG的`visual_prompt`/`narration`元数据，绝不默删中文。

在线Planner仅允许HTTPS远端或HTTP回环测试端点，拒绝重定向及URL内凭据，防止Bearer令牌随重定向转发。MCP只允许无损整数字符串转换，数组/对象类型错误拒绝；进程内客户端采用有限次数立即重试，没有远端指数退避或分布式幂等承诺。

## 5. 实验记录与迭代路线

- **Day 1（2026-12-11）**：完成核心 StateGraph 运行时、Timeline DSL、原生 MCP Server/Client、混合检索 RAG、双层记忆、多模态合成渲染与 16 场景离线消融评测（实测数据见 `docs/experiments/day1_ablation_eval.md` 与 `reports/runs/day1_eval/`）。
- **Day 2/3工程工作包（12月11日提前完成）**：局部改稿、HITL、严格HTTP Planner、三进程网关联调和对比报告。代码与证据按实际日期分别提交。
- **12月12/13日**：继续真实复验、缺陷闭环和代码内化，不预造未来提交。外部LLM评测按用户选择保留未执行，需另行配置并授权。

### 可追溯的实测摘要

每组16场景×3次，三组共144条轨迹；两个版本均使用确定性规则Planner、分镜卡和测试音。

| 配置 | Day1 `4f39d47` pass^3 | 改稿版本 `ea0a155` pass^3 |
| --- | ---: | ---: |
| A1 单次规划 | 6.25%（1/16） | 6.25%（1/16） |
| A2 Critic重规划 | 81.25%（13/16） | 81.25%（13/16） |
| A3 加长期记忆 | 100%（16/16） | 100%（16/16） |

这是历史回归稳定性与消融结果，不是外部模型效果提升。完整逐例输出见[对比与证据](docs/eval_comparison.md)。早期提交`95493dc`全量45项测试通过，包括素材损坏、中文、严格参数与凭据边界修复；Day2已扩展至63项，Day3最新结果见文首正式验收入口。

局部时长实验将第二镜头改为2秒，已有测试音短于2秒，因此实际复用4张帧/4段音频、生成调用为0，整片仍重新合成；HITL文案编辑则只重建1帧/1段音频并复用另外3组。不同指令的依赖不同，不将调用数比例当作费用或端到端提速比例。严格HTTP来源的[本地联调报告](https://github.com/FishBall30/AIGC-Gateway-Runtime/blob/67d22da217a3cc93474707dab58f0a738395b4ef/docs/experiments/day2_gateway_bridge.md)另行保存。
